#!/usr/bin/python3
"""Focus-session check: notices when blocking sessions in the focus app have stopped.

Modes:
  sample  hourly (launchd): log whether a blocking session is active, which builds a session
          history (the app itself only keeps the latest one).
  check   daily at 21:00 (launchd): if there has been no session in `no_session_days` days, show a
          notification and, if enabled in config.json, text an accountability partner once per gap.
  status  print the current state; changes nothing.

Data lives next to this script: samples.csv, invocations.log, state.json.
"""
import csv
import json
import sys
from pathlib import Path

from common import HERE, SAMPLES, load_config, load_json, log, notify, now_utc, require_tools, run
from focus_app import APP_NAME, focus_state

CONFIG = HERE / "config.json"
STATE = HERE / "state.json"
PLACEHOLDER_PREFIX = "PARTNER_"


def fmt_local(d):
    return d.astimezone().strftime("%a %b %-d %-I:%M%p") if d else "?"


def send_imessage(handle, text):
    script = (
        'on run argv\n'
        '  tell application "Messages"\n'
        '    set svc to 1st account whose service type = iMessage\n'
        '    send (item 2 of argv) to participant (item 1 of argv) of svc\n'
        '  end tell\n'
        'end run'
    )
    run(["osascript", "-e", script, handle, text])
    # Verify: the message should now be the latest outgoing row for this handle in chat.db.
    chat_db = Path.home() / "Library/Messages/chat.db"
    quoted = handle.replace("'", "''")
    out = run(["sqlite3", str(chat_db),
               "select m.text from message m join handle h on m.handle_id=h.ROWID "
               f"where h.id='{quoted}' and m.is_from_me=1 order by m.date desc limit 1;"])
    if out.decode().strip() != text.strip():
        raise RuntimeError(f"sent to {handle} but could not confirm it in chat.db (got {out!r})")


def sample():
    s = focus_state()
    new = not SAMPLES.exists()
    with SAMPLES.open("a", newline="") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["time_utc", "active", "proxy_running", "last_active_utc", "session_end_utc"])
        w.writerow([now_utc().isoformat(timespec="seconds"), int(s["active"]), int(s["proxy_running"]),
                    s["last_active"].isoformat() if s["last_active"] else "",
                    s["session_end"].isoformat() if s["session_end"] else ""])
    return s


def validate_partner(partner):
    if not partner["enabled"]:
        return
    placeholders = [k for k in ("name", "handle") if str(partner.get(k, "")).startswith(PLACEHOLDER_PREFIX)]
    if placeholders:
        raise SystemExit(f"partner texting is enabled but {placeholders} still hold example "
                         f"placeholders in {CONFIG}")


def check():
    cfg = load_config(CONFIG)
    partner = cfg["partner"]
    validate_partner(partner)
    state = load_json(STATE, {"partner_notified_for": None})
    s = sample()
    if s["last_active"] is None:
        raise RuntimeError(f"{APP_NAME} reports no last session time yet; run one session first")
    days = (now_utc() - s["last_active"]).total_seconds() / 86400
    last_local = fmt_local(s["last_active"])
    if days < cfg["no_session_days"]:
        if state["partner_notified_for"]:
            log("gap over: session resumed")
        state["partner_notified_for"] = None
        STATE.write_text(json.dumps(state))
        return f"ok: last session {days:.1f} days ago ({last_local})"

    notify("Focus check-in", f"No {APP_NAME} session in {days:.0f} days (last: {last_local}). Start one?")
    gap_id = s["last_active"].isoformat()
    if not partner["enabled"]:
        result = f"gap: {days:.1f} days; notified; partner text disabled"
    elif state["partner_notified_for"] == gap_id:
        result = f"gap: {days:.1f} days; partner already texted for this gap"
    else:
        send_imessage(partner["handle"], partner["message"].format(name=partner["name"], days=round(days)))
        state["partner_notified_for"] = gap_id
        result = f"gap: {days:.1f} days; notified and texted {partner['name']} (confirmed in chat.db)"
    STATE.write_text(json.dumps(state))
    return result


def status():
    s = focus_state()
    return (f"active now: {s['active']}  (session process running: {s['proxy_running']})\n"
            f"last heartbeat: {fmt_local(s['last_active'])}\nlisted end: {fmt_local(s['session_end'])}")


def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else ""
    log(f"start mode={mode!r} user={Path.home().name}")
    try:
        require_tools("defaults", "pgrep", "osascript", "sqlite3")
        fn = {"sample": sample, "check": check, "status": status}.get(mode)
        if fn is None:
            raise SystemExit(f"usage: {sys.argv[0]} sample|check|status")
        out = fn()
        if mode != "sample":
            print(out)
            log(f"done mode={mode}: {str(out).splitlines()[0]}")
    except BaseException as e:
        log(f"FAILED mode={mode}: {e!r}")
        raise


if __name__ == "__main__":
    main()
