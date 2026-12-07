"""Integration with the Freedom site and app blocker for macOS (a commercial product).

Everything app-specific lives here: the preferences domain it writes, the process names that mean
a blocking session is running, and how to open it. No other module names the app.
"""
import datetime as dt
import plistlib
import re
import time

from common import now_utc, process_running, run

APP_NAME = "Freedom"
PREFS_DOMAIN = "com.80pct.FreedomPlatform"
SESSION_PROCESS = "FreedomProxy"   # runs only while a blocking session is active
HEARTBEAT_FRESH = dt.timedelta(minutes=10)
NO_DATE = "__year0_none__"
_YEAR0_DATE = re.compile(rb"<date>0000-[^<]*</date>")


def parse_prefs(raw):
    """Parse the XML plist from `defaults export`.

    The app writes year-0 dates (for example LastSessionEndTime 0000-12-30) as a "none" placeholder.
    plistlib cannot represent year 0, so those become the NO_DATE string before parsing."""
    return plistlib.loads(_YEAR0_DATE.sub(b"<string>" + NO_DATE.encode() + b"</string>", raw))


def utc(d):
    """A plist date (naive UTC) as an aware datetime; None for a missing or placeholder date."""
    if d is None or d == NO_DATE:
        return None
    if not isinstance(d, dt.datetime):
        raise TypeError(f"expected datetime in {APP_NAME} prefs, got {d!r}")
    return d.replace(tzinfo=dt.timezone.utc)


def state_from_prefs(prefs, session_running, now=None):
    if "LastActiveSessionTime" not in prefs:
        raise RuntimeError(f"{PREFS_DOMAIN} has no LastActiveSessionTime; did {APP_NAME} change its "
                           "prefs format?")
    now = now or now_utc()
    last_active = utc(prefs["LastActiveSessionTime"])
    return {
        "last_active": last_active,
        "session_end": utc(prefs.get("LastSessionEndTime")),
        "proxy_running": session_running,
        # The heartbeat updates irregularly (seen stale 7+ min mid-session), so the session process
        # is the signal; heartbeat_fresh is kept for comparison.
        "active": session_running,
        "heartbeat_fresh": None if last_active is None else now - last_active < HEARTBEAT_FRESH,
    }


def focus_state():
    raw = run(["defaults", "export", PREFS_DOMAIN, "-"])
    return state_from_prefs(parse_prefs(raw), process_running(SESSION_PROCESS))


def open_app():
    run(["open", "-a", APP_NAME])
    time.sleep(3)
    if not process_running(APP_NAME):
        raise RuntimeError(f"asked macOS to open {APP_NAME} but no {APP_NAME} process is running")
