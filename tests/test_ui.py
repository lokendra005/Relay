"""Browser path through all four tabs. Skipped when Playwright or its Chromium is not installed."""
import socket
import threading
import time

import pytest

pw = pytest.importorskip("playwright.sync_api")


@pytest.fixture
def server(tmp_path):
    import uvicorn
    from api import create_app
    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
    srv = uvicorn.Server(uvicorn.Config(create_app(str(tmp_path)), host="127.0.0.1", port=port, log_level="error"))
    th = threading.Thread(target=srv.run, daemon=True); th.start()
    for _ in range(100):
        if srv.started:
            break
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}"
    srv.should_exit = True
    th.join(5)


def test_browser_full_path(server):
    with pw.sync_playwright() as p:
        try:
            b = p.chromium.launch()
        except Exception as e:  # pragma: no cover
            pytest.skip(f"chromium unavailable: {e}")
        pg = b.new_page(viewport={"width": 1440, "height": 900})
        errors = []
        pg.on("pageerror", lambda e: errors.append(str(e)))
        pg.goto(server)
        pg.click("#runBtn")
        pg.wait_for_selector("#findingsBody >> text=Missing")
        assert "1" in pg.inner_text("#batchTiles")
        pg.click("#findingsBody tr.finding:has-text('G2')")
        pg.wait_for_selector("#detailEvidence >> text=Worker mapping")
        assert "V02" in pg.inner_text("#detailTiles") and "V01" in pg.inner_text("#detailTiles")
        pg.click("#correctBtn")
        pg.wait_for_selector("text=Stale now")
        pg.click("#toPreview")
        pg.wait_for_selector("#impactTiles >> text=4 decisions")
        assert "D1 and D6" in pg.inner_text("#impactTiles")
        pg.click("#approveBtn")
        pg.wait_for_selector("#planState >> text=APPROVED")
        pg.click("#applyBtn")
        pg.wait_for_selector("#verifyTiles >> text=2 of 2")
        assert "3 of 3" in pg.inner_text("#verifyTiles") and "₹1,00,000" in pg.inner_text("#verifyTiles")
        pg.click("#replayBtn")
        pg.wait_for_selector("#replayLog >> text=keys +0")
        assert "N7 is still SENT" in pg.inner_text("#noticeCallout")
        assert errors == []
        b.close()
