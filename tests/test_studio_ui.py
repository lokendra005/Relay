"""Agent Studio in a real browser against real servers: the console/API and the MCP server on free localhost ports,
the company run over MCP, verification, investigation, simulation, recovery, replay, then recorded playback.
Skipped when Playwright is not installed."""
import socket
import threading
import time

import pytest
import uvicorn

pw = pytest.importorskip("playwright.sync_api")


def _port():
    s = socket.socket(); s.bind(("127.0.0.1", 0)); p = s.getsockname()[1]; s.close(); return p


@pytest.fixture
def servers(env, monkeypatch):
    relay, oracle = env
    import api
    import company
    import mcp_server
    mp, ap = _port(), _port()
    monkeypatch.setattr(company, "MCP_URL", f"http://127.0.0.1:{mp}/mcp")
    srvs = [uvicorn.Server(uvicorn.Config(mcp_server.build_app(relay), host="127.0.0.1", port=mp, log_level="error")),
            uvicorn.Server(uvicorn.Config(api.create_app(relay=relay), host="127.0.0.1", port=ap, log_level="error"))]
    ths = [threading.Thread(target=s.run, daemon=True) for s in srvs]
    for t in ths:
        t.start()
    for _ in range(100):
        if all(s.started for s in srvs):
            break
        time.sleep(0.05)
    yield relay, oracle, f"http://127.0.0.1:{ap}"
    for s in srvs:
        s.should_exit = True


def test_studio_full_flow_and_playback(servers):
    relay, oracle, base = servers
    errors = []
    with pw.sync_playwright() as p:
        try:
            b = p.chromium.launch()
        except Exception as e:      # browser binaries not installed
            pytest.skip(f"chromium unavailable: {e}")
        pg = b.new_page(viewport={"width": 1920, "height": 1080})
        pg.on("pageerror", lambda e: errors.append(str(e)))
        pg.on("console", lambda m: m.type == "error" and errors.append(m.text))
        phase = lambda ph, t=90000: pg.wait_for_function(f"() => document.body.dataset.phase === '{ph}'", timeout=t)
        pg.goto(f"{base}/studio?speed=5")
        pg.wait_for_selector("#mcpChip.up")
        pg.click("[data-testid=run-company]")
        phase("finished")
        assert pg.inner_text("[data-testid=failed-calls]") == "0"
        cid = pg.inner_text("[data-testid=case-chip]")
        rows = oracle.rows(cid)
        assert pg.inner_text("#balance") == "₹55,000" and rows["available"] == 5_500_000
        pg.click("[data-testid=verify]")
        phase("discrepancy")
        assert "Business outcome incomplete" in pg.inner_text("[data-testid=discrepancy]")
        assert pg.locator("[data-testid=ghost-supplier]").count() == 1
        pg.click("[data-testid=find-cause]")
        pg.wait_for_selector("#trace b")
        assert "alias:Services v1" in pg.inner_text("#receiptBox")
        pg.click("[data-testid=to-travel]")
        pg.click("[data-testid=simulate]")
        phase("simulated")
        assert oracle.rows(cid) == rows                     # simulation wrote nothing
        assert "Register V02" in pg.inner_text("#lanes") and "Purchase approval required" in pg.inner_text("#lanes")
        pg.click("[data-testid=confirm]"); phase("confirmed")
        pg.click("[data-testid=approve]"); phase("approved")
        pg.click("[data-testid=execute]"); phase("recovered", 60000)
        after = oracle.rows(cid)
        assert after["available"] == 10_000_000 and pg.inner_text("#balance") == "₹1,00,000"
        assert "2 of 2 onboarding obligations verified" in pg.inner_text("[data-testid=obligations]")
        pg.click("[data-testid=replay]"); phase("replayed")
        assert pg.inner_text("[data-testid=extra-writes]") == "0"
        # recorded playback from persisted events reaches the same end state
        pg.goto(f"{base}/studio?speed=5&case={cid}")
        phase("replayed", 120000)
        assert pg.inner_text("#balance") == "₹1,00,000"
        b.close()
    assert errors == []
