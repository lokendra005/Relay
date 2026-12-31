"""Optional Tryton rehearsal, running in its own dependency environment."""
import json
import os
import subprocess
from pathlib import Path

from .settings import home


def runtime():
    return Path(os.getenv("RELAY_TRYTON_PYTHON", home() / "tryton/bin/python"))


def preview(brief, winner):
    if not runtime().is_file():
        raise ValueError("Tryton is not installed. Configure the separate rehearsal environment.")
    cmd = [str(runtime()), "-I", str(Path(__file__).with_name("tryton_preview.py"))]
    expected = {k: winner[k] for k in ("name", "amount", "vendor")}
    data = json.dumps(expected | {"brief": brief})
    result = subprocess.run(cmd, input=data, text=True, capture_output=True, timeout=120, check=True,
                            env={"PATH": os.defpath, "HOME": str(Path.home())})
    seen = json.loads(result.stdout)
    if any(seen.get(k) != v for k, v in (expected | {"currency": "INR", "state": "draft"}).items()):
        raise ValueError("ERP readback differs from the selected quote.")
    return seen
