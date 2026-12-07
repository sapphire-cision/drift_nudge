"""Focus-app preference parsing and date handling, using synthetic plists."""
import datetime as dt

import pytest

from focus_app import NO_DATE, parse_prefs, state_from_prefs, utc

PLIST = b"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
<key>LastActiveSessionTime</key><date>%s</date>
<key>LastSessionEndTime</key><date>%s</date>
</dict></plist>"""
NOW = dt.datetime(2026, 3, 2, 12, 0, tzinfo=dt.timezone.utc)


def test_year0_placeholder_parses_as_missing():
    prefs = parse_prefs(PLIST % (b"2026-03-01T10:00:00Z", b"0000-12-30T00:00:00Z"))
    assert prefs["LastSessionEndTime"] == NO_DATE
    assert utc(prefs["LastSessionEndTime"]) is None
    assert utc(prefs["LastActiveSessionTime"]) == dt.datetime(2026, 3, 1, 10, 0, tzinfo=dt.timezone.utc)


def test_utc_rejects_non_dates():
    with pytest.raises(TypeError):
        utc("2026-03-01")


def test_state_from_prefs():
    prefs = parse_prefs(PLIST % (b"2026-03-02T11:55:00Z", b"0000-12-30T00:00:00Z"))
    s = state_from_prefs(prefs, session_running=True, now=NOW)
    assert s["active"] is True and s["proxy_running"] is True
    assert s["session_end"] is None
    assert s["heartbeat_fresh"] is True
    stale = state_from_prefs(prefs, session_running=False, now=NOW + dt.timedelta(hours=1))
    assert stale["active"] is False and stale["heartbeat_fresh"] is False


def test_state_with_year0_last_active_has_unknown_freshness():
    prefs = parse_prefs(PLIST % (b"0000-12-30T00:00:00Z", b"0000-12-30T00:00:00Z"))
    s = state_from_prefs(prefs, session_running=False, now=NOW)
    assert s["last_active"] is None and s["heartbeat_fresh"] is None


def test_state_requires_last_active_key():
    with pytest.raises(RuntimeError, match="LastActiveSessionTime"):
        state_from_prefs({}, session_running=False, now=NOW)
