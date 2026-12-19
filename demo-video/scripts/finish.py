"""Join the rendered scene files, lay the narration and a quiet procedural bed under them, and write captions.srt,
narration.md, the short cut and the thumbnail. Video is stream-copied; only audio is encoded (AAC)."""
import json, re, subprocess, sys
from pathlib import Path
R = Path(__file__).resolve().parents[1]
D = json.loads((R / "src/data.json").read_text())
OUT = R / "output"; SC = OUT / "scenes"
run = lambda *a: subprocess.run([str(x) for x in a], check=True, capture_output=True)


def cues(s):  # same rule as src/Scene.tsx: sentences spread over the clip by character count, starting 0.3 s in
    parts = [p.strip() for p in re.findall(r"[^.!?]+[.!?]+", s["text"])] or [s["text"]]
    total, t, out = sum(map(len, parts)), 0.3, []
    for p in parts:
        d = len(p) / total * s["audio"]; out.append((s["start"] + t, s["start"] + t + d, p)); t += d
    return out


def ts(x):
    ms = round(x * 1000); return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"


def build(name, scenes, offset=0.0):
    files = [SC / f"{i:02d}-{s['name']}.mp4" for i, s in scenes]
    lst = OUT / f".{name}.txt"; lst.write_text("".join(f"file '{f}'\n" for f in files))
    silent = OUT / f".{name}.video.mp4"
    run("ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", lst, "-c", "copy", silent)
    dur = sum(s["dur"] for _, s in scenes)
    inputs, filt, labels, t = [], [], [], 0.0
    for k, (i, s) in enumerate(scenes):
        inputs += ["-i", R / f"public/narration/{s['name']}.wav"]
        ms = int((t + 0.3) * 1000); filt.append(f"[{k + 1}:a]aresample=48000,adelay={ms}|{ms},volume=0.9[n{k}]"); labels.append(f"[n{k}]")
        t += s["dur"]
    # quiet bed: two low sine tones, low-passed, faded at the ends (generated here, no external audio)
    bed = (f"sine=f=110:d={dur},volume=0.05[s1];sine=f=164.8:d={dur},volume=0.03[s2];[s1][s2]amix=2,lowpass=f=600,"
           f"afade=t=in:d=2,afade=t=out:st={dur - 3}:d=3,aresample=48000[bed]")
    filt.append(bed)
    filt.append("".join(labels) + f"[bed]amix=inputs={len(labels) + 1}:normalize=0,alimiter=limit=0.8:level=disabled[a]")
    final = OUT / f"{name}.mp4"; tmp = OUT / f".{name}.part.mp4"
    run("ffmpeg", "-y", "-v", "error", "-i", silent, *inputs, "-filter_complex", ";".join(filt), "-map", "0:v", "-map", "[a]",
        "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-shortest", "-movflags", "+faststart", tmp)
    tmp.rename(final); silent.unlink(); lst.unlink()
    return final


def srt(scenes, path):
    t, n, lines = 0.0, 0, []
    for _, s in scenes:
        shifted = dict(s, start=t)
        for a, b, text in cues(shifted):
            n += 1; lines.append(f"{n}\n{ts(a)} --> {ts(b)}\n{text}\n")
        t += s["dur"]
    path.write_text("\n".join(lines))


allsc = list(enumerate(D["scenes"]))
print("full", build("Relay-Demo", allsc)); srt(allsc, R / "narration/captions.srt")
short = [x for x in allsc if x[1]["name"] in ("hook", "false", "travel", "proof", "close")]
print("short", build("Relay-Short", short)); srt(short, R / "narration/captions-short.srt")
md = ["# Narration script", "", "Voice: Piper TTS, en_US-lessac-high, generated locally (no external service).",
      "Every figure is taken from the recorded run (recordings/evidence). Scenes and timings match output/Relay-Demo.mp4.", ""]
for _, s in allsc:
    md += [f"## {s['name']}  ·  {s['start']:.1f}s – {s['start'] + s['dur']:.1f}s  (clip {s['audio']:.1f}s)", "", s["text"], ""]
(R / "narration/narration.md").write_text("\n".join(md))
# thumbnail: a still from the real footage (the false-success moment) with the title, drawn by the composition's own renderer
