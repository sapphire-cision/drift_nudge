#!/usr/bin/python3
"""Drift Nudge: notices runs of time on sites and apps you have marked as distracting, and nudges.

Modes:
  tick           every 5 min (launchd): collect, sample the front tab, check drift, morning prompt
  collect        copy new rows from Safari / Chrome / Brave / Screen Time / synced devices into drift.db
  check          run drift detection and nudge if needed
  status         per-source status, focus-app state, current streak; changes nothing
  report [DAYS]  daily drift minutes, when drift starts, repeated searches, reasons given at nudges
  weekly         Sunday 8pm (launchd): save the 7-day report, compare with last week, notify, open it
  intend TEXT    set today's intention(s)

Escalation: a streak of drift activity past level1_min gets a notification; past level2_min a
dialog that asks what you are looking for and offers to open the focus app; it repeats every
repeat_min. Thresholds shrink late at night.

Data: drift.db next to this script holds raw events. Buckets are applied at read time from
drift_config.json, so editing the config re-classifies history.
"""
import datetime as dt
import json
import sqlite3
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

from collectors import COLLECTORS, sample_live
from common import HERE, LAUNCHER, SAMPLES, idle_minutes, load_config, log, notify, osa, require_tools, run
from drift_logic import (binge_hits, build_events, current_streak, day_minutes, ended_by_switch, host_of,
                         nudge_level, recent_queries, search_query, streaks, thresholds)
from focus_app import APP_NAME, focus_state, open_app

DB = HERE / "drift.db"
CONFIG = HERE / "drift_config.json"
SYNC_LOOKBACK_SEC = 3 * 86400  # rows synced from other devices arrive late with older timestamps
LIVE_LOOKBACK_SEC = 120
BACKFILL_SEC = 30 * 86400      # the first run reads 30 days of history
CHECK_WINDOW_SEC = 6 * 3600


# ---------- storage ----------

def db():
    con = sqlite3.connect(DB)
    con.executescript("""
    create table if not exists events(
        source text, device text, ts real, end_ts real, app text, url text, title text,
        unique(source, device, ts, app, url));
    create index if not exists events_ts on events(ts);
    create table if not exists cursors(source text primary key, last_ts real);
    create table if not exists nudges(
        ts real, kind text, streak_id real, level int, minutes real, message text,
        button text, reason text);
    create table if not exists intentions(day text, ts real, text text);
    create table if not exists source_status(source text primary key, ok_ts real, err_ts real, err text);
    """)
    return con


def cursor_get(con, source):
    r = con.execute("select last_ts from cursors where source=?", (source,)).fetchone()
    return r[0] if r else time.time() - BACKFILL_SEC


def save_events(con, source, rows):
    con.executemany("insert or ignore into events values (?,?,?,?,?,?,?)",
                    [(source,) + tuple(r) for r in rows])
    if rows:
        con.execute("insert or replace into cursors values (?,?)",
                    (source, max(r[1] for r in rows)))


def load_events(con, cfg, since, until=None):
    rows = con.execute("select source, device, ts, end_ts, app, url, title from events "
                       "where ts>=? and ts<? order by ts", (since, until or time.time()))
    return build_events(cfg, rows)


def collect(con, cfg):
    errors = {}
    sources = list(COLLECTORS.items()) + [("live", lambda since: sample_live(cfg["idle_skip_min"]))]
    for name, fn in sources:
        try:
            rows = fn(cursor_get(con, name) - (LIVE_LOOKBACK_SEC if name == "live" else SYNC_LOOKBACK_SEC))
            if rows is not None:
                save_events(con, name, rows)
                con.execute("insert into source_status(source, ok_ts) values(?,?) on conflict(source) "
                            "do update set ok_ts=excluded.ok_ts", (name, time.time()))
        except Exception as e:
            errors[name] = f"{type(e).__name__}: {e}"
            con.execute("insert into source_status(source, err_ts, err) values(?,?,?) on conflict(source) "
                        "do update set err_ts=excluded.err_ts, err=excluded.err", (name, time.time(), errors[name]))
            log(f"FAILED drift source={name}: {errors[name]}")
    con.commit()
    if errors:   # loud, but one combined notification per day
        key = f"source_error:{dt.date.today().isoformat()}"
        if not con.execute("select 1 from nudges where kind=?", (key,)).fetchone():
            perm = all(e.startswith("PermissionError") for e in errors.values())
            body = (f"can't read {', '.join(sorted(errors))}: " +
                    (f"needs Full Disk Access for {LAUNCHER}" if perm else next(iter(errors.values()))[:150]))
            notify("Drift Nudge problem", body)
            con.execute("insert into nudges(ts, kind, message) values(?,?,?)", (time.time(), key, json.dumps(errors)))
        con.commit()
    return errors


# ---------- nudging ----------

def fmt_t(ts):
    return dt.datetime.fromtimestamp(ts).strftime("%-I:%M%p").lower()


def intention_for(con, day):
    r = con.execute("select text from intentions where day=? order by ts desc limit 1", (day,)).fetchone()
    return r[0] if r else None


def intention_today(con):
    return intention_for(con, dt.date.today().isoformat())


def focus_label():
    try:
        return f"{APP_NAME} is ON" if focus_state()["active"] else f"{APP_NAME} is OFF"
    except Exception as e:
        log(f"drift: focus app state unknown: {e!r}")
        return f"{APP_NAME} state unknown"


def dialog(message, buttons, timeout, text=False):
    """Modal dialog. Without text=True it has no text field and no default button, so keystrokes
    typed elsewhere when it steals focus (including Return) do nothing. Returns (button, text)."""
    field = 'default answer "" ' if text else ''
    default = 'default button 1 ' if text else ''
    returned = ' & linefeed & (text returned of r)' if text else ''
    script = (
        'on run argv\n'
        # AppleEvents to System Events time out after 120 s by default, leaving an orphaned dialog
        # on screen; extend past the dialog's own give-up time.
        f'  with timeout of {int(timeout) + 60} seconds\n'
        '  tell application "System Events"\n'
        '    activate\n'
        f'    set r to display dialog (item 1 of argv) {field}'
        f'buttons {{{", ".join(json.dumps(b) for b in buttons)}}} {default}'
        f'with title "Drift check" giving up after {int(timeout)}\n'
        '  end tell\n'
        '  end timeout\n'
        f'  return (button returned of r) & linefeed & (gave up of r as text){returned}\n'
        'end run')
    button, gave_up, typed = (osa(script, message).split("\n", 2) + ["", ""])[:3]
    return ("(timed out)" if gave_up == "true" else button), typed.strip()


def ask_text(prompt, timeout):
    """Second step after a deliberate click, so the text field only gets intended typing."""
    button, typed = dialog(prompt, ["Save", "Skip"], timeout, text=True)
    return typed if button == "Save" else ""


def record_nudge(con, kind, streak_id, level, minutes, message, button=None, reason=None):
    con.execute("insert into nudges values (?,?,?,?,?,?,?,?)",
                (time.time(), kind, streak_id, level, minutes, message, button, reason))
    con.commit()


def check(con, cfg):
    now = time.time()
    desk = [e for e in load_events(con, cfg, now - CHECK_WINDOW_SEC) if not e["phone"]]
    l1, l2, late = thresholds(cfg, dt.datetime.now().hour)
    results = []

    cur = current_streak(desk, cfg["streak_gap_min"], now)
    if cur and ended_by_switch(cur, desk):
        live = [e for e in desk if e["source"] == "live"]
        results.append(f"streak {cur['label']} ended: front app now {live[-1]['app']}")
        cur = None
    if cur:
        sid, mins = round(cur["start"]), (min(now, cur["end"]) - cur["start"]) / 60
        # Match by time, not id: late-arriving history can move a streak's start earlier.
        last = con.execute("select ts, level from nudges where kind='streak' and ts>=? order by ts desc limit 1",
                           (cur["start"],)).fetchone()
        intent = intention_today(con)
        top = ", ".join(h for h, _ in cur["hosts"].most_common(3))
        head = f"{cur['label']} for {mins:.0f} min (since {fmt_t(cur['start'])}){' late at night' if late else ''}."
        tail = f" {focus_label()}." + (f" Today's intention: {intent}" if intent else "")
        level = nudge_level(mins, last, l1, l2, cfg["repeat_min"], now)
        if level == 2:
            msg = f"{head}\n{top}\n{tail.strip()}"
            button, _ = dialog(msg, [f"Stop & open {APP_NAME}", f"Keep going {cfg['repeat_min']} min"],
                               cfg["dialog_timeout_sec"])
            reason = "" if button == "(timed out)" else ask_text("What are you looking for right now?",
                                                                  cfg["dialog_timeout_sec"])
            record_nudge(con, "streak", sid, 2, mins, msg, button, reason)
            if button.startswith("Stop"):
                open_app()
            results.append(f"level 2 dialog at {mins:.0f} min -> {button!r} reason={reason!r}")
        elif level == 1:
            notify("Drift check", head + tail)
            record_nudge(con, "streak", sid, 1, mins, head + tail)
            results.append(f"level 1 notification at {mins:.0f} min")
        else:
            results.append(f"streak {cur['label']} {mins:.0f} min (l1 {l1:.0f}, l2 {l2:.0f}); no new nudge")

    for pat in cfg.get("binge_patterns", []):
        hits = binge_hits(desk, pat, now)
        kind = f"binge:{pat['name']}"
        if len(hits) >= pat["count"] and not con.execute(
                "select 1 from nudges where kind=? and ts>=?", (kind, now - 3600)).fetchone():
            msg = f"{len(hits)} {pat['name']} in {pat['window_min']} min. {focus_label()}."
            notify("Binge check", msg)
            record_nudge(con, kind, None, 1, None, msg)
            results.append(msg)

    win = cfg["search_spiral_window_min"] * 60
    queries = recent_queries(desk, now, win)
    if len(queries) >= cfg["search_spiral_queries"] and not con.execute(
            "select 1 from nudges where kind='search_spiral' and ts>=?", (now - win,)).fetchone():
        msg = f"{len(queries)} different searches in {cfg['search_spiral_window_min']} min: " + "; ".join(queries[-4:])
        notify("Search spiral?", msg)
        record_nudge(con, "search_spiral", None, 1, None, msg)
        results.append(msg)
    return "; ".join(results) or "no drift streak"


def morning_prompt(con, cfg):
    start, end = cfg["morning_prompt_hours"]
    today = dt.date.today().isoformat()
    if not (start <= dt.datetime.now().hour < end) or intention_today(con) or idle_minutes() > 5:
        return None
    if con.execute("select 1 from nudges where kind='morning' and date(ts,'unixepoch','localtime')=?",
                   (today,)).fetchone():
        return None
    button, _ = dialog("Good morning. Set 1-3 things that matter today?\n(They will show when you drift.)",
                       ["Set intention", "Skip"], cfg["dialog_timeout_sec"])
    text = ask_text("What 1-3 things matter today?", cfg["dialog_timeout_sec"]) if button == "Set intention" else ""
    record_nudge(con, "morning", None, 0, None, "morning intention prompt", button, text)
    if text:
        set_intention(con, text)
    return f"morning prompt -> {button!r}"


def set_intention(con, text):
    con.execute("insert into intentions values (?,?,?)", (dt.date.today().isoformat(), time.time(), text))
    con.commit()


# ---------- reporting ----------

def focus_on_by_day():
    """{local day: [samples with a session active, total samples]} from samples.csv."""
    out = defaultdict(lambda: [0, 0])
    if SAMPLES.exists():
        for line in SAMPLES.read_text().splitlines()[1:]:
            t, active = line.split(",")[:2]
            day = dt.datetime.fromisoformat(t).astimezone().date().isoformat()
            out[day][0] += int(active)
            out[day][1] += 1
    return out


def events_by_day(con, cfg, start_day, days):
    since = time.mktime(start_day.timetuple())
    until = time.mktime((start_day + dt.timedelta(days=days)).timetuple())
    events = load_events(con, cfg, since, until)
    by_day = defaultdict(list)
    for e in events:
        by_day[dt.datetime.fromtimestamp(e["ts"]).date().isoformat()].append(e)
    return events, by_day


def report(con, cfg, days):
    start_day = dt.date.today() - dt.timedelta(days=days - 1)
    since = time.mktime(start_day.timetuple())
    events, by_day = events_by_day(con, cfg, start_day, days)
    drift_names = [b["name"] for b in cfg["buckets"] if b["drift"]]
    focus = focus_on_by_day()
    lines = [f"Drift report, {start_day} to {dt.date.today()} (minutes are estimates)", ""]
    lines.append(f"{'day':<11}{'drift':>6}{'phone':>6}  " + "".join(f"{n[:9]:>10}" for n in drift_names)
                 + "  focus    intention")
    for i in range(days):
        day = (start_day + dt.timedelta(days=i)).isoformat()
        mb, desk, phone = day_minutes(cfg, by_day.get(day, []))
        cols = "".join(f"{mb.get((n, False), 0) + mb.get((n, True), 0):>10.0f}" for n in drift_names)
        on, n = focus.get(day, (0, 0))
        fr = f"{100 * on / n:>5.0f}%" if n else "    ? "
        lines.append(f"{day:<11}{desk:>6.0f}{phone:>6.0f}  {cols}  {fr}    {(intention_for(con, day) or '')[:40]}")

    ss = [s for s in streaks([e for e in events if not e["phone"]], cfg["streak_gap_min"]) if s["minutes"] >= 10]
    lines += ["", f"Drift streaks of 10+ min: {len(ss)}, total {sum(s['minutes'] for s in ss):.0f} min"]
    hours = Counter(dt.datetime.fromtimestamp(s["start"]).hour for s in ss)
    if hours:
        lines.append("When they start (hour: count): " +
                     "  ".join(f"{h}:{hours[h]}" for h in sorted(hours)))
        longest = sorted(ss, key=lambda s: -s["minutes"])[:5]
        lines.append("Longest: " + "; ".join(
            f"{dt.datetime.fromtimestamp(s['start']).strftime('%a %-I:%M%p').lower()} {s['minutes']:.0f}m {s['label']}"
            for s in longest))
    hosts = Counter(host_of(e["url"]) for e in events if e["drift"] and e["url"])
    if hosts:
        lines.append("Top drift sites (visits): " + ", ".join(f"{h} {n}" for h, n in hosts.most_common(8)))
    qs = Counter(q.lower() for e in events for q in [search_query(e["url"])] if q)
    if qs:
        lines.append("Most repeated searches: " + "; ".join(f"{q} ({n})" for q, n in qs.most_common(8)))
    nudges = con.execute("select ts, level, minutes, button, reason from nudges where kind='streak' and ts>=? "
                         "order by ts", (since,)).fetchall()
    if nudges:
        lines += ["", "Nudges:"]
        for ts, lvl, mins, button, reason in nudges:
            lines.append(f"  {dt.datetime.fromtimestamp(ts).strftime('%a %-I:%M%p').lower()} L{lvl} "
                         f"{mins:.0f}m {button or ''} {('“' + reason + '”') if reason else ''}")
    return "\n".join(lines)


def week_total(con, cfg, end_day):
    start = end_day - dt.timedelta(days=6)
    _, by_day = events_by_day(con, cfg, start, 7)
    return sum(sum(day_minutes(cfg, evs)[1:]) for evs in by_day.values())


def weekly(con, cfg):
    """Sunday-night summary: save the 7-day report, compare with last week, notify and open it."""
    today = dt.date.today()
    path = HERE / "weekly" / f"weekly_{today.isoformat()}.txt"
    this, last = week_total(con, cfg, today), week_total(con, cfg, today - dt.timedelta(days=7))
    delta = f"{this - last:+.0f} min vs last week ({last:.0f})" if last else "no data for last week"
    text = f"This week: {this:.0f} min of drift, {delta}\n\n" + report(con, cfg, 7)
    path.parent.mkdir(exist_ok=True)
    path.write_text(text)
    if not path.exists():
        raise RuntimeError(f"weekly report not written: {path}")
    notify("Weekly drift summary", f"{this:.0f} min drift this week, {delta}. Opening the full report.")
    run(["open", "-a", "TextEdit", str(path)])
    return f"weekly report saved to {path}: {this:.0f} min, {delta}"


def check_dry(con, cfg):
    now = time.time()
    desk = [e for e in load_events(con, cfg, now - CHECK_WINDOW_SEC) if not e["phone"]]
    cur = current_streak(desk, cfg["streak_gap_min"], now)
    return f"current streak {cur['label']} {cur['minutes']:.0f} min" if cur else "no current drift streak"


def status(con, cfg):
    lines = [f"python: {sys.executable}", f"db: {DB}"]
    for name in list(COLLECTORS) + ["live"]:
        r = con.execute("select ok_ts, err_ts, err from source_status where source=?", (name,)).fetchone()
        n = con.execute("select count(*), max(ts) from events where source=?", (name,)).fetchone()
        ok = fmt_t(r[0]) if r and r[0] else "never"
        err = f"  last error {fmt_t(r[1])}: {r[2]}" if r and r[1] and (not r[0] or r[1] > r[0]) else ""
        latest = dt.datetime.fromtimestamp(n[1]).strftime("%b %-d %-I:%M%p") if n[1] else "-"
        lines.append(f"  {name:<11} rows {n[0]:>7}  newest {latest:<16} last ok {ok}{err}")
    names = cfg.get("device_names", {})
    devices = con.execute("select device, count(*), max(ts) from events where source in ('screentime','safari','iphone') "
                          "group by device").fetchall()
    lines.append("devices seen:")
    for dev, n, newest in devices:
        lines.append(f"  {names.get(dev, dev + ' (unnamed: add to device_names)'):<16} rows {n:>7}  "
                     f"newest {dt.datetime.fromtimestamp(newest).strftime('%b %-d %-I:%M%p')}")
    lines.append(focus_label())
    lines.append(f"intention today: {intention_today(con)}")
    lines.append(f"check: {check_dry(con, cfg)}")
    return "\n".join(lines)


USAGE = "usage: drift_nudge.py tick|collect|check|status|report [DAYS]|weekly|intend TEXT"


def main():
    args = sys.argv[1:]
    mode = args[0] if args else ""
    log(f"start drift mode={mode!r} args={args[1:]!r} user={Path.home().name}")
    try:
        require_tools("osascript", "ioreg", "open", "pgrep")
        cfg = load_config(CONFIG)
        con = db()
        if mode == "tick":
            errs = collect(con, cfg)
            out = check(con, cfg)
            mp = morning_prompt(con, cfg)
            out = "; ".join(x for x in [out, mp, f"source errors: {sorted(errs)}" if errs else None] if x)
        elif mode == "collect":
            errs = collect(con, cfg)
            out = f"collected; errors: {errs}" if errs else "collected all sources"
        elif mode == "check":
            out = check(con, cfg)
        elif mode == "status":
            out = status(con, cfg)
        elif mode == "report":
            out = report(con, cfg, int(args[1]) if len(args) > 1 else 7)
        elif mode == "weekly":
            out = weekly(con, cfg)
        elif mode == "intend" and len(args) > 1:
            set_intention(con, " ".join(args[1:]))
            out = f"intention set: {' '.join(args[1:])}"
        else:
            raise SystemExit(USAGE)
        print(out)
        log(f"done drift mode={mode}: {out.splitlines()[0] if out else ''}")
    except BaseException as e:
        log(f"FAILED drift mode={mode}: {e!r}")
        raise


if __name__ == "__main__":
    main()
