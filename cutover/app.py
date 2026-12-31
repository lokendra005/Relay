"""Authenticated workspaces and the invoice review journal."""
import csv
import io
import json
import os
import re
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from html import escape
from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, HttpUrl
from starlette.middleware.trustedhost import TrustedHostMiddleware

from contracts import Conflict, Invalid, NotFound, RelayError, canonical, digest
from journal import new_id
from .checks import LEDGER, LIMIT, MAP, MAX_BYTES, compare, parse, read_header
from .summary import printable

WEB = Path(__file__).parent / "web"
EXAMPLES = ("import.csv", "retry.csv", "corrected.csv")
PUBLIC_PAGES = {
    "/": ("welcome.html", "KaryaTrail", "agents"),
    "/workflows": ("workflows.html", "AI agent workflows by team", "workflows"),
    "/cutover": ("index.html", "Invoice checks for ERP migrations", "invoices"),
}


def discovery_tags(origin, path):
    _, name, image = PUBLIC_PAGES[path]
    url = origin + path
    card = f"{origin}/share-{image}.jpg"
    site = {"@context": "https://schema.org", "@type": "WebSite" if path == "/" else "WebPage",
            "name": name, "url": url, "image": card}
    return f"""<link rel="canonical" href="{url}">
  <meta property="og:url" content="{url}">
  <meta property="og:site_name" content="KaryaTrail">
  <meta property="og:type" content="website">
  <meta property="og:image" content="{card}">
  <meta property="og:image:width" content="1200">
  <meta property="og:image:height" content="630">
  <meta property="og:image:alt" content="{name}">
  <meta name="twitter:card" content="summary_large_image">
  <meta name="twitter:image" content="{card}">
  <script type="application/ld+json">{json.dumps(site)}</script>
</head>"""


def pilot_destination():
    url = os.getenv("RELAY_PILOT_URL")
    if not url:
        return ""
    try:
        form = HttpUrl(url)
        if form.scheme != "https" or form.username or form.password:
            raise ValueError
    except ValueError:
        raise ValueError("RELAY_PILOT_URL must be an HTTPS link without credentials.") from None
    return f'href="{escape(str(form))}" rel="noreferrer"'


class Export(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    text: str = Field(max_length=MAX_BYTES)
    columns: dict[str, str] = Field(default_factory=dict, max_length=5)

    def read(self, fields):
        if not self.name.isprintable():
            raise Invalid("Rename the file using printable characters.")
        return parse(self.name, self.text, fields, self.columns)


class Review(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    expected_count: int | None = Field(default=None, ge=1, le=LIMIT, strict=True)
    company: str = Field(min_length=1, max_length=90)
    source: Export
    approved: Export
    target: Export


class Recheck(BaseModel):
    revision: int
    target: Export


class Approval(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    revision: int
    reviewer: str = Field(min_length=1, max_length=254)


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def sample(revision):
    if not 1 <= revision <= len(EXAMPLES):
        raise NotFound("Unknown rehearsal.")

    def read(name, fields):
        return parse(name, (WEB / "examples" / name).read_text(), fields, {})

    source, approved = read("source.csv", LEDGER), read("approved.csv", MAP)
    result = None
    for name in EXAMPLES[:revision]:
        result = compare(source, approved, read(name, LEDGER), result)
    return dict(result, id="sample", company="Aster Industries", revision=revision,
                latest=len(EXAMPLES), created="Fictional rehearsal", reviewer=None)


def packet(report):
    def cell(value):
        value = str(value)
        return "'" + value if value.lstrip().startswith(("=", "+", "-", "@")) else value

    sheet = io.StringIO(newline="")
    writer = csv.writer(sheet)
    writer.writerow(["invoice_id", "issues", "change", "related_invoice", "source_lines",
                     "approval_lines", "expected_supplier", "ERP_lines", "ERP_supplier",
                     "source_amount", "ERP_amount", "source_currency", "ERP_currency",
                     "source_due", "ERP_due"])
    for row in report["items"]:
        if not row["reasons"]:
            continue
        def values(side, key):
            return " | ".join(str(r[key]) for r in row[side])
        writer.writerow(map(cell, [row["id"], " / ".join(row["reasons"]), row["change"],
                                   row.get("pair", ""), values("source", "line"),
                                   values("mapping", "line"), row["expected"] or "",
                                   values("target", "line"), values("target", "supplier_id"),
                                   *(values(side, field) for field in LEDGER[2:]
                                     for side in ("source", "target"))]))
    data = io.BytesIO()
    with ZipFile(data, "w", ZIP_DEFLATED) as z:
        z.writestr("review.html", printable(report))
        z.writestr("exceptions.csv", sheet.getvalue().encode("utf-8-sig"))
        z.writestr("evidence.json", json.dumps(report, ensure_ascii=False, indent=2))
    return Response(data.getvalue(), media_type="application/zip", headers={
        "Content-Disposition": f'attachment; filename="KaryaTrail-{report["id"]}-run-{report["revision"]}.zip"'})


def create_app(directory=None):
    from fastapi import HTTPException
    from starlette.concurrency import run_in_threadpool
    from workroom.identity import Identity
    from workroom.settings import workspace_scope

    root = Path(directory or os.getenv("RELAY_CUTOVER_DIR") or Path.home() / ".relay-cutover")
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    public_host = os.getenv("RELAY_PUBLIC_HOST")
    pilot = pilot_destination()
    # A private team's HTTPS hostname alone is not permission to advertise it.
    index_site = os.getenv("RELAY_INDEX_PUBLIC_SITE") == "1"
    if index_site and not re.fullmatch(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}", public_host or ""):
        raise ValueError("Set RELAY_PUBLIC_HOST to the public DNS hostname before enabling indexing.")

    def public_origin(request):
        if (index_site and request.url.scheme == "https"
                and request.headers["host"] in (public_host, f"{public_host}:443")):
            return "https://" + public_host

    identity = Identity(root)
    static = StaticFiles(directory=WEB, html=True)
    spaces = {"personal": _workspace_app(root)}
    # Redirect document aliases before the static mount. Auth uses the canonical path.
    aliases = {"/index.html": "/", "/welcome.html": "/", "/site-footer.html": "/#footer",
               "/share.jpg": "/share-agents.jpg"}
    for route in ("/work", "/review", "/signin", "/cutover", "/workflows"):
        aliases[route + ".html"] = aliases[route + "/"] = route

    @app.middleware("http")
    async def guard(request: Request, call_next):
        host = request.headers["host"]
        scheme = request.url.scheme
        origin = request.headers.get("origin")
        write = request.method not in {"GET", "HEAD", "OPTIONS"}
        if public_host and host.split(":")[0] == public_host and scheme != "https":
            return JSONResponse({"error": "HTTPS required."}, 403)
        if origin and origin != f"{scheme}://{host}":
            return JSONResponse({"error": "Unexpected request origin."}, 403)
        if write and request.headers.get("sec-fetch-site", "same-origin") != "same-origin":
            return Response(status_code=403)
        if request.method == "POST":
            if request.headers.get("content-type", "").split(";")[0] != "application/json":
                return Response(status_code=415)
            size = request.headers.get("content-length", "")
            if not size.isdecimal() or len(size) > 8 or int(size) > 16_000_000:
                return JSONResponse({"error": "Invalid or oversized request."}, 413)
            if request.url.path.startswith("/api/account/") and int(size) > 8192:
                return Response(status_code=413)
        path = request.scope["path"]
        if path.startswith("/api/") and path not in ("/api/account/login", "/api/account/join") and not (
                request.method == "GET" and path.startswith("/api/reviews/sample/")):
            try:
                actor = await run_in_threadpool(identity.current, request)
            except HTTPException as exc:
                return JSONResponse({"detail": exc.detail}, exc.status_code)
            if write and request.headers.get("x-workspace") != actor.workspace:
                return JSONResponse({"detail": "Refresh your workspace before continuing."}, 409)
            request.state.principal = actor
        if path in aliases and request.method in {"GET", "HEAD"}:
            target = aliases[path]
            if request.url.query and "#" not in target:
                target += "?" + request.url.query
            response = RedirectResponse(target, status_code=308)
        else:
            response = await call_next(request)
        if not public_origin(request) or path in ("/work", "/signin", "/review") or path.startswith("/api/"):
            response.headers["X-Robots-Tag"] = "noindex, nofollow"
        response.headers.update({"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
                                 "Referrer-Policy": "same-origin",
                                 "Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'; object-src 'none'; base-uri 'none'; form-action 'self'"})
        return response

    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"] + ([public_host] if public_host else []))
    app.include_router(identity.router)

    @app.get("/api/reviews/sample/{revision}")
    def rehearsal(revision: int):
        if not 1 <= revision <= len(EXAMPLES):
            raise HTTPException(404, "Unknown rehearsal.")
        return sample(revision)

    @app.get("/api/reviews/sample/{revision}/packet")
    def sample_packet(revision: int):
        return packet(rehearsal(revision))

    @app.get("/robots.txt")
    def robots(request: Request):
        origin = public_origin(request)
        rules = f"Disallow: /api/\nSitemap: {origin}/sitemap.xml" if origin else "Disallow: /"
        return Response(f"User-agent: *\n{rules}\n", media_type="text/plain")

    @app.get("/sitemap.xml")
    def sitemap(request: Request):
        origin = public_origin(request)
        if not origin:
            raise HTTPException(404)
        urls = "".join(f"<url><loc>{origin}{path}</loc></url>" for path in PUBLIC_PAGES)
        return Response(f'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{urls}</urlset>',
                        media_type="application/xml")

    def site_page(request: Request):
        path = request.scope["path"]
        name = PUBLIC_PAGES[path][0]
        page = (WEB / name).read_text(encoding="utf-8")
        if origin := public_origin(request):
            page = page.replace("</head>", discovery_tags(origin, path))
        footer = (WEB / "site-footer.html").read_text(encoding="utf-8")
        if pilot:
            page = page.replace('href="/work">Open workspace', f'{pilot}>Request a pilot', 1)
            footer = footer.replace("<!-- pilot-link -->", f'<a {pilot}>Request a pilot <span aria-hidden="true">↗</span></a>')
        return HTMLResponse(page.replace("<!-- site-footer -->", footer))

    for path in PUBLIC_PAGES:
        app.add_api_route(path, site_page, methods=["GET", "HEAD"])

    @app.get("/signin")
    def signin():
        return FileResponse(WEB / "signin.html")

    @app.get("/review")
    def review():
        return FileResponse(WEB / "review.html")

    @app.get("/work")
    def work():
        return FileResponse(WEB / "work.html")

    async def dispatch(scope, receive, send):
        actor = scope.get("state", {}).get("principal")
        if not actor:
            return await static(scope, receive, send)
        personal = actor.workspace == "personal"
        folder = root if personal else root / "spaces" / actor.workspace
        if actor.workspace not in spaces:
            folder.mkdir(mode=0o700, parents=True, exist_ok=True)
            spaces[actor.workspace] = _workspace_app(folder)
        with workspace_scope(folder, personal):
            await spaces[actor.workspace](scope, receive, send)

    app.mount("/", dispatch)
    return app


def _workspace_app(root):
    def connect():
        db = sqlite3.connect(root / "reviews.db", timeout=10)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA secure_delete=ON")
        return db

    with closing(connect()) as db:
        db.executescript("""
        CREATE TABLE IF NOT EXISTS reviews (
          id TEXT PRIMARY KEY, company TEXT, source TEXT, approved TEXT);
        CREATE TABLE IF NOT EXISTS runs (
          id TEXT, revision INTEGER, created TEXT, fingerprint TEXT, result TEXT,
          reviewer TEXT, signed TEXT, PRIMARY KEY(id, revision));
        """)

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    @app.exception_handler(RelayError)
    async def report_error(request, exc):
        return JSONResponse({"error": str(exc)}, exc.status)

    @app.exception_handler(RequestValidationError)
    async def bad_input(request, exc):
        if request.url.path.startswith("/api/work/"):
            problem = exc.errors()[0]
            field = ".".join(map(str, problem["loc"][1:])) or "request"
            reason = problem["msg"] if problem["type"] != "extra_forbidden" else "Unexpected field"
            return JSONResponse({"error": f"Check {field}. {reason}"}, 422)
        return JSONResponse({"error": "Check required fields, lengths and the 4 MB file limit."}, 422)

    def head(db, key):
        row = db.execute("SELECT * FROM runs WHERE id=? ORDER BY revision DESC LIMIT 1", (key,)).fetchone()
        if not row:
            raise NotFound("Review no longer exists. Refresh the workspace.")
        return row

    def get_report(key, revision):
        if key == "sample":
            return sample(revision)
        with closing(connect()) as db:
            row = db.execute("""SELECT runs.*,company,(SELECT max(revision) FROM runs WHERE id=?) latest
                FROM runs JOIN reviews USING(id) WHERE id=? AND revision=?""", (key, key, revision)).fetchone()
            if not row:
                raise NotFound("Run not found.")
            fields = dict(row)
            return json.loads(fields.pop("result")) | fields

    @app.post("/api/columns")
    def columns(body: Export):
        try:
            return read_header(body.name, csv.reader([body.text.removeprefix("\ufeff")], strict=True))
        except csv.Error:
            raise Invalid("Use a single line of comma-separated column headings.")

    @app.get("/api/reviews")
    def reviews():
        with closing(connect()) as db:
            return [dict(r) for r in db.execute("""SELECT id,company,max(revision) revision
                FROM reviews JOIN runs USING(id) GROUP BY id ORDER BY max(runs.rowid) DESC""")]

    @app.get("/api/reviews/{key}/{revision}")
    def read(key: str, revision: int):
        return get_report(key, revision)

    @app.get("/api/reviews/{key}/{revision}/packet")
    def download(key: str, revision: int):
        return packet(get_report(key, revision))

    def save(db, key, revision, result):
        db.execute("INSERT INTO runs VALUES(?,?,?,?,?,NULL,NULL)",
                   (key, revision, now(), digest(result["files"]), canonical(result)))
        return dict(id=key, revision=revision)

    @app.post("/api/reviews")
    def start(body: Review):
        source, approved = body.source.read(LEDGER), body.approved.read(MAP)
        if body.expected_count is not None:
            count = len({r["invoice_id"] for r in source["rows"]})
            if count != body.expected_count:
                raise Invalid(f"Finance expects {body.expected_count:,} invoices, but the source has "
                              f"{count:,} distinct IDs. Check the cutoff and export filters.")
            source["expected_count"] = body.expected_count
        result = compare(source, approved, body.target.read(LEDGER))
        key = new_id("ap")
        with closing(connect()) as db, db:
            db.execute("INSERT INTO reviews VALUES(?,?,?,?)",
                       (key, body.company, canonical(source), canonical(approved)))
            return save(db, key, 1, result)

    @app.post("/api/reviews/{key}/recheck")
    def recheck(key: str, body: Recheck):
        target = body.target.read(LEDGER)
        with closing(connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            last = head(db, key)
            prior = json.loads(last["result"])
            prev = prior["files"][2]
            if all(prev[k] == target[k] for k in ("sha256", "columns")):
                return dict(id=key, revision=last["revision"], unchanged=True)
            if last["revision"] != body.revision:
                raise Conflict("A newer run exists. Reload before rechecking.")
            entry = db.execute("SELECT * FROM reviews WHERE id=?", (key,)).fetchone()
            result = compare(json.loads(entry["source"]), json.loads(entry["approved"]), target, prior)
            return save(db, key, body.revision + 1, result)

    @app.post("/api/reviews/{key}/approve")
    def approve(key: str, body: Approval, request: Request):
        actor = owner(request)
        with closing(connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            last = head(db, key)
            if last["revision"] != body.revision or last["reviewer"]:
                raise Conflict("This review changed. Reload before recording a decision.")
            if json.loads(last["result"])["issues"]:
                raise Conflict("Resolve every exception in a fresh export before approval.")
            db.execute("UPDATE runs SET reviewer=?,signed=? WHERE id=? AND revision=?",
                       (actor.email, now(), key, body.revision))
            return dict(id=key, revision=body.revision)

    @app.delete("/api/reviews/{key}/{revision}")
    def remove(key: str, revision: int, request: Request):
        owner(request)
        with closing(connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if head(db, key)["revision"] != revision:
                raise Conflict("A newer run exists. Reload before removing.")
            db.execute("DELETE FROM runs WHERE id=?", (key,))
            db.execute("DELETE FROM reviews WHERE id=?", (key,))
            return {}

    from workroom.journal import AtCapacity
    from workroom.routes import routes, owner, principal, preflight
    from workroom import actions, sources

    @app.exception_handler(AtCapacity)
    async def full_queue(request, exc):
        return JSONResponse({"error": str(exc)}, 429)

    app.include_router(routes(root))
    app.include_router(actions.routes(root, principal, preflight))
    app.include_router(sources.routes(root, principal))
    return app
