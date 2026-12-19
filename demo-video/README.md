# Relay demo video

A demo of a real, local Relay Agent Studio run, cut together in Remotion. Nothing on screen is mocked. The footage is a Playwright recording of `/studio`, and every MCP call, decision and destination effect in it happened on the local server. Every figure in the captions comes from that run's evidence files. The workers ran in **Reproducible scenario** mode: deterministic workers making real MCP calls. They are not live LLM decisions, and the video says so.

## Outputs

| File | What it is |
|---|---|
| `output/Relay-Demo.mp4` | Main cut: 1920×1080, 30 fps, H.264 + AAC, about 116 s, narrated and captioned |
| `output/Relay-Short.mp4` | Short cut: same format, about 60 s |
| `output/thumbnail.png` | Thumbnail made from a real still of the run |
| `narration/narration.md` | Narration script with scene timings |
| `narration/captions.srt`, `narration/captions-short.srt` | Captions (they are also burned into the video) |
| `recordings/studio.mp4` | Raw screen recording, sanitized (see below) |
| `recordings/markers.json` | Milestone times and click positions from the recording |
| `recordings/stills/*.png` | Key frames from the recording |
| `recordings/evidence/*.json` | Events, MCP calls, sessions and outcome from the recorded case |

## Pipeline

```
capture/record.py        Playwright drives /studio?record=1 at 1920×1080 and saves video, markers, stills, evidence
scripts/narrate.py       Piper TTS (local, offline) speaks narration/script.json into public/narration/*.wav
scripts/build_data.py    Maps recording milestones onto the edit and collects every on-screen figure → src/data.json
src/*.tsx                The Remotion composition: one composition per scene, plus "full" and "thumbnail"
scripts/render.mjs       Renders each scene to output/scenes/*.mp4, then the thumbnail
scripts/finish.py        Joins the scenes (stream copy), mixes the narration with a quiet generated tone bed,
                         and writes the SRT captions and narration.md
```

## Reproduce

Run these from `relay/`. Requirements: Python with `requirements.txt` and `playwright` installed, Node 20 or later, ffmpeg, and the `piper` binary with the `en_US-lessac-high` voice.

```bash
# 1. start the API (:8000) and the MCP server (:8400) on a fresh data dir
RELAY_DATA_DIR=$PWD/demo-video/recordings/demo-data python serve.py &

# 2. record the studio run (about 80 s)
python demo-video/capture/record.py --speed 4.5

# 3. narration, edit data, render, finish
cd demo-video
npm install
PIPER_VOICE=/path/to/en_US-lessac-high.onnx python scripts/narrate.py
python scripts/build_data.py
REMOTION_BROWSER=/path/to/chrome-headless-shell node scripts/render.mjs
node scripts/render.mjs --thumbnail
python scripts/finish.py

# check the result
ffprobe -v error -show_entries format=duration:stream=codec_name,width,height,r_frame_rate output/Relay-Demo.mp4
```

`scripts/narrate.py` reads the voice path from `PIPER_VOICE`. `render.mjs` reads the Chromium path from `REMOTION_BROWSER`. If you leave it unset, the script uses the Playwright headless shell path from the build machine. To preview the edit, run `npx remotion studio src/index.ts`.

## What is safe to share

- The recording uses `?record=1`, which hides the control dock and clock.
- The run uses no API key. Live mode shows "ANTHROPIC_API_KEY is not set". That is a status message, not a key.
- Agent tokens are never shown in the studio. `recordings/evidence/sessions.json` stores sessions without token hashes.
- Every company in the run is fictional and labelled so, and the company-intelligence lookups are labelled SIMULATED.
- The voice is a stock Piper voice. It does not imitate a real person.
