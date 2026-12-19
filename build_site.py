"""Build the hosted demo (site/): the same console and the same Python engine, run in the browser by Pyodide.

    python build_site.py      # writes site/ ; publish its files as a static page
"""
from __future__ import annotations

import base64
import os
import shutil
import urllib.request
from pathlib import Path

ROOT = Path(__file__).parent
OUT = ROOT / "site"
PYODIDE_CDN = "https://cdn.jsdelivr.net/pyodide/v0.27.7/full/"
PYODIDE = "pyodide/"   # served from the page's own files: hosted frames only allow same-origin fetches
PYODIDE_FILES = ["pyodide.js", "pyodide.asm.js", "pyodide.asm.wasm", "python_stdlib.zip", "pyodide-lock.json",
                 "pydantic-2.10.5-py3-none-any.whl", "pydantic_core-2.27.2-cp312-cp312-pyodide_2024_0_wasm32.whl",
                 "annotated_types-0.6.0-py3-none-any.whl", "typing_extensions-4.11.0-py3-none-any.whl",
                 "sqlite3-1.0.0-cp312-cp312-pyodide_2024_0_wasm32.whl"]
WHEELS = [f for f in PYODIDE_FILES if f.endswith(".whl")]
CACHE = Path(os.environ.get("PYODIDE_CACHE", "/tmp/pyodide-cache"))
MODULES = ["contracts", "journal", "sandbox", "rules", "tools", "workers", "register", "scan", "repair", "evidence",
           "views", "timetravel", "tt_routes", "browser_api"]
FIXTURES = ["register_r1.json", "worker_mappings.json", "tasks_w1.json"]

LOADER = f"""
<div id="boot" role="status" aria-live="polite">
  <b>Starting Relay in your browser</b> · <span id="bootStep">Loading the Python runtime…</span>
  <div class="boot-bar"><span id="bootBar"></span></div>
</div>
<style>
#boot{{position:fixed;left:50%;bottom:22px;transform:translateX(-50%);background:#17191c;color:#f3f1ec;padding:12px 18px;border-radius:10px;
  z-index:100;font:13px Inter,system-ui,sans-serif;box-shadow:0 8px 30px #0004;width:min(520px,92vw);transition:opacity .4s}}
#boot.done{{opacity:0}} #boot span{{color:#c9ccd1}}
.boot-bar{{height:3px;background:#2a2d33;border-radius:2px;margin-top:9px;overflow:hidden}} .boot-bar span{{display:block;height:100%;width:4%;background:#e0a43a;transition:width .35s}}
</style>
<script>
// Start the heavy Python boot only after the page has loaded and painted, so the viewer finishes its own start-up first.
const relayLoaded = new Promise((res) => (document.readyState === "complete" ? res() : addEventListener("load", () => res(), {{ once: true }})))
  .then(() => new Promise((res) => setTimeout(res, 600)))
  .then(() => new Promise((res, rej) => {{ const s = document.createElement("script"); s.src = "{PYODIDE}pyodide.js"; s.onload = res; s.onerror = rej; document.head.appendChild(s); }}));
window.relayReady = (async () => {{
  await relayLoaded;
  const step = (t, p) => {{ document.getElementById('bootStep').textContent = t; document.getElementById('bootBar').style.width = p + '%'; }};
  try {{
    const bytesOf = async (name) => {{
      const b64 = await (await fetch(`{PYODIDE}${{name}}.txt`)).text();
      const bin = atob(b64), out = new Uint8Array(bin.length);
      for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
      return out;
    }};
    const stdlib = URL.createObjectURL(new Blob([await bytesOf("python_stdlib.zip")]));
    step('Starting Python…', 25);
    const py = await loadPyodide({{ indexURL: new URL("{PYODIDE}", location.href).href, stdLibURL: stdlib }});
    step('Loading pydantic and sqlite3…', 45);
    for (const w of {WHEELS!r}) py.unpackArchive(await bytesOf(w), "wheel");
    step('Loading Relay modules…', 75);
    py.FS.mkdirTree('/relay/fixtures');
    const mods = {MODULES!r}, fx = {FIXTURES!r};
    for (const m of mods) py.FS.writeFile(`/relay/${{m}}.py`, await (await fetch(`py/${{m}}.py.txt`)).text());
    for (const f of fx) py.FS.writeFile(`/relay/fixtures/${{f}}`, await (await fetch(`py/fixtures/${{f}}`)).text());
    py.runPython("import sys; sys.path.insert(0, '/relay'); import browser_api");
    step('Ready', 100);
    const dispatch = py.globals.get('browser_api').dispatch;
    setTimeout(() => {{ const b = document.getElementById('boot'); b.classList.add('done'); setTimeout(() => b.remove(), 450); }}, 250);
    return (m, p, b) => dispatch(m, p, b);
  }} catch (e) {{
    step('Could not start the in-browser engine: ' + e.message + '. Run it locally instead (see README).', 100);
    throw e;
  }}
}})();
</script>
"""

SEARCH = ('<meta name="claude:search" content="Relay is a procurement audit console that checks whether an agent '
          'actually finished supplier onboarding. You run scripted workers, see an independent scan find a missing '
          'supplier, correct the worker mapping, preview and approve a repair, then verify and replay it. It looks '
          'like an operations dashboard with tabs, tables, a dependency graph and status badges.">')


def build() -> Path:
    if OUT.exists():
        shutil.rmtree(OUT)
    (OUT / "py" / "fixtures").mkdir(parents=True)
    html = (ROOT / "static" / "index.html").read_text()
    html = html.replace('href="/static/app.css"', 'href="app.css"').replace('src="/static/app.js"', 'src="app.js"')
    html = html.replace('href="/static/tt.css"', 'href="tt.css"').replace('src="/static/tt.js"', 'src="tt.js"')
    html = html.replace("</title>", "</title>\n" + SEARCH, 1)
    html = html.replace("<body>", "<body>\n" + LOADER, 1)
    html = html.replace("Nothing leaves this machine.", "This hosted copy runs entirely in your browser; nothing leaves this page.")
    (OUT / "index.html").write_text(html)
    shutil.copy(ROOT / "static" / "app.css", OUT / "app.css")
    shutil.copy(ROOT / "static" / "app.js", OUT / "app.js")
    shutil.copy(ROOT / "static" / "tt.css", OUT / "tt.css")
    shutil.copy(ROOT / "static" / "tt.js", OUT / "tt.js")
    for m in MODULES:
        shutil.copy(ROOT / f"{m}.py", OUT / "py" / f"{m}.py.txt")   # the host serves .txt, not .py
    for f in FIXTURES:
        shutil.copy(ROOT / "fixtures" / f, OUT / "py" / "fixtures" / f)
    (OUT / "pyodide").mkdir()
    CACHE.mkdir(parents=True, exist_ok=True)
    for f in PYODIDE_FILES:
        if not (CACHE / f).exists():
            urllib.request.urlretrieve(PYODIDE_CDN + f, CACHE / f)
        if f.endswith((".zip", ".whl")):
            # the artifact host serves only some file types: ship archives as base64 text, decoded in the page
            (OUT / "pyodide" / (f + ".txt")).write_text(base64.b64encode((CACHE / f).read_bytes()).decode())
        else:
            shutil.copy(CACHE / f, OUT / "pyodide" / f)
    return OUT


if __name__ == "__main__":
    print(build())
