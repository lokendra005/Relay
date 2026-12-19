"""Record the real Relay Agent Studio with Playwright (1920x1080), driving real interactions.

Needs serve.py running (fresh RELAY_DATA_DIR recommended). Writes:
  recordings/raw/*.webm         Playwright screen recording (finalized when the context closes)
  recordings/studio.mp4         H.264 copy for Remotion
  recordings/markers.json       real milestone times (seconds from recording start) + click targets
  recordings/stills/*.png       full-resolution screenshots
  recordings/evidence/*.json    sanitized execution evidence for the recorded case (events, MCP calls, outcome)

    python demo-video/capture/record.py [--base http://127.0.0.1:8000] [--speed 4.5]
"""
import argparse
import asyncio
import json
import shutil
import subprocess
import time
import urllib.request
from pathlib import Path

from playwright.async_api import async_playwright

ROOT = Path(__file__).resolve().parents[1]
REC = ROOT / "recordings"


def get(base, path):
    with urllib.request.urlopen(base + path, timeout=10) as r:
        return json.loads(r.read())


async def main(base: str, speed: float) -> None:
    raw = REC / "raw"
    shutil.rmtree(raw, ignore_errors=True)
    (REC / "stills").mkdir(parents=True, exist_ok=True)
    (REC / "evidence").mkdir(parents=True, exist_ok=True)
    markers: dict = {"speed": speed, "events": []}
    async with async_playwright() as pw:
        browser = await pw.chromium.launch()
        ctx = await browser.new_context(viewport={"width": 1920, "height": 1080}, device_scale_factor=1,
                                        record_video_dir=str(raw), record_video_size={"width": 1920, "height": 1080})
        page = await ctx.new_page()
        t0 = time.monotonic()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("console", lambda m: m.type == "error" and errors.append(m.text))

        def mark(name, **kw):
            markers["events"].append({"name": name, "t": round(time.monotonic() - t0, 3), **kw})
            print(f"{time.monotonic() - t0:7.2f}s  {name} {kw if kw else ''}")

        async def box(sel):
            b = await page.locator(sel).first.bounding_box()
            return {k: round(v) for k, v in b.items()} if b else None

        async def click(sel, name):
            mark(name, box=await box(sel))
            await page.click(sel)

        async def phase(p, t=120000):
            await page.wait_for_function(f"() => document.body.dataset.phase === '{p}'", timeout=t)
            mark(f"phase:{p}")

        async def still(name):
            await page.screenshot(path=str(REC / "stills" / f"{name}.png"))

        await page.goto(f"{base}/studio?record=1&speed={speed}")
        await page.wait_for_selector("#mcpChip.up")
        mark("ready")
        await page.wait_for_timeout(2500)
        await still("01_floor_idle")
        await click("[data-testid=run-company]", "run_click")
        cid = None
        for _ in range(100):
            cid = await page.inner_text("[data-testid=case-chip]")
            if cid.startswith("MERIDIAN"):
                break
            await page.wait_for_timeout(100)
        markers["case_id"] = cid
        await page.wait_for_timeout(int(9000 / speed * 2))
        await page.evaluate("document.querySelector('#inspectorBtn').click()")
        mark("inspector_open", box=await box("#inspector"))
        await page.wait_for_timeout(3200)
        await still("02_inspector")
        await page.evaluate("document.querySelector('#insClose').click()")
        mark("inspector_close")
        await page.wait_for_function("() => document.querySelector('#balance').textContent === '₹55,000'", timeout=120000)
        mark("balance_55000", box=await box("#sys-ledger"))
        await still("03_reserved")
        await phase("finished")
        await page.wait_for_timeout(300)
        await still("04_false_success")
        await phase("discrepancy")              # record mode verifies automatically after completion
        await page.wait_for_timeout(3500)
        await still("05_discrepancy")
        await click("[data-testid=find-cause]", "find_cause_click")
        await page.wait_for_selector("#trace b")
        mark("trace_ready", box=await box("#chainBad"))
        await page.wait_for_timeout(5500)
        await still("06_investigation")
        await click("[data-testid=to-travel]", "travel_click")
        await page.wait_for_selector("[data-testid=simulate]")
        await page.wait_for_timeout(3500)
        await still("07_what_if")
        await click("[data-testid=simulate]", "simulate_click")
        await phase("simulated")
        await page.wait_for_timeout(6500)
        await still("08_simulated")
        await click("[data-testid=confirm]", "confirm_click")
        await phase("confirmed")
        await page.wait_for_timeout(2500)
        await still("09_plan")
        await click("[data-testid=approve]", "approve_click")
        await phase("approved")
        await page.wait_for_timeout(2000)
        await click("[data-testid=execute]", "execute_click")
        await phase("recovered", 90000)
        await page.wait_for_timeout(3000)
        await still("10_recovered")
        await click("[data-testid=replay]", "replay_click")
        await phase("replayed")
        await page.wait_for_timeout(4500)
        await still("11_replayed")
        mark("end")
        video = page.video
        await ctx.close()
        await browser.close()
        src = await video.path()
    markers["errors"] = errors
    markers["video"] = str(Path(src).name)
    (REC / "markers.json").write_text(json.dumps(markers, indent=2))
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", src, "-c:v", "libx264", "-preset", "veryfast", "-crf", "14",
                    "-pix_fmt", "yuv420p", "-r", "30", str(REC / "studio.mp4")], check=True)
    # sanitized execution evidence for the recorded case (no credentials exist in these records)
    cid = markers["case_id"]
    ev = REC / "evidence"
    (ev / "events.json").write_text(json.dumps(get(base, f"/cases/{cid}/events?limit=5000"), indent=1))
    (ev / "mcp_calls.json").write_text(json.dumps(get(base, f"/cases/{cid}/mcp-calls"), indent=1))
    (ev / "sessions.json").write_text(json.dumps(get(base, f"/cases/{cid}/agent-sessions"), indent=1))
    st = get(base, f"/cases/{cid}/state")
    (ev / "outcome.json").write_text(json.dumps(get(base, f"/cases/{cid}/recovery/{st['plan']['plan_id']}/outcome"), indent=1))
    print("console errors:", errors)


if __name__ == "__main__":
    a = argparse.ArgumentParser()
    a.add_argument("--base", default="http://127.0.0.1:8000")
    a.add_argument("--speed", type=float, default=4.5)
    x = a.parse_args()
    asyncio.run(main(x.base, x.speed))
