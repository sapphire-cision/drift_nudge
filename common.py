"""Shared helpers: data paths, the invocation log, config loading, and small macOS wrappers."""
import datetime as dt
import json
import shutil
import subprocess
from pathlib import Path

HERE = Path(__file__).resolve().parent
INVOCATIONS = HERE / "invocations.log"
SAMPLES = HERE / "samples.csv"      # hourly focus-session samples, written by session_check.py
LAUNCHER = HERE / "drift_nudge_launcher"
FDA_HINT = (f"grant Full Disk Access to {LAUNCHER} (System Settings > Privacy & Security > "
            "Full Disk Access; drag it into the list)")


def now_utc():
    return dt.datetime.now(dt.timezone.utc)


def log(msg):
    with INVOCATIONS.open("a") as f:
        f.write(f"{now_utc().isoformat(timespec='seconds')} {msg}\n")


def require_tools(*tools):
    missing = [t for t in tools if shutil.which(t) is None]
    if missing:
        raise SystemExit(f"missing tools on PATH: {missing}")


def load_json(path, default):
    return json.loads(path.read_text()) if path.exists() else default


def load_config(path):
    """Read a JSON config that must exist; point at the matching example file when it does not."""
    path = Path(path)
    if not path.exists():
        example = path.with_name(path.stem + ".example.json")
        raise SystemExit(f"missing config {path}: copy {example.name} to {path.name}, edit it, "
                         "and run install.sh again")
    try:
        return json.loads(path.read_text())
    except json.JSONDecodeError as e:
        raise SystemExit(f"config {path} is not valid JSON: {e}")


def run(cmd):
    r = subprocess.run(cmd, capture_output=True)
    if r.returncode != 0:
        raise RuntimeError(f"{cmd[0]} failed ({r.returncode}): {r.stderr.decode().strip()}")
    return r.stdout


def osa(script, *args):
    return run(["osascript", "-e", script, *args]).decode().strip()


def notify(title, body):
    osa(f"display notification {json.dumps(body)} with title {json.dumps(title)}")


def process_running(name):
    return subprocess.run(["pgrep", "-x", name], capture_output=True).returncode == 0


def idle_minutes():
    out = run(["ioreg", "-c", "IOHIDSystem", "-d", "4"]).decode()
    for line in out.splitlines():
        if "HIDIdleTime" in line:
            return int(line.split("=")[-1]) / 1e9 / 60
    raise RuntimeError("HIDIdleTime not found in ioreg output")
