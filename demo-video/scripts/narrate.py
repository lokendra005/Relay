"""Generate narration with the local Piper TTS (offline; no external service) and report each clip's length."""
import json, subprocess, wave
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
import os
VOICE = os.environ.get("PIPER_VOICE", "/home/claude/video/voice/en_US-lessac-high.onnx")
lines = json.loads((ROOT / "narration/script.json").read_text())
out = ROOT / "public/narration"; out.mkdir(parents=True, exist_ok=True)
for l in lines:
    wav = out / f"{l['scene']}.wav"
    subprocess.run(["piper", "--model", VOICE, "--output_file", str(wav), "--length_scale", "0.97", "--sentence_silence", "0.18"],
                   input=l["text"].encode(), check=True, capture_output=True)
    with wave.open(str(wav)) as w:
        l["audio"] = round(w.getnframes() / w.getframerate(), 2)
    print(f"{l['scene']:8s} slot {l['dur']:5.1f}s  audio {l['audio']:5.2f}s  {'OK' if l['audio'] <= l['dur'] - 0.4 else 'TOO LONG'}")
(ROOT / "narration/timed.json").write_text(json.dumps(lines, indent=1))
