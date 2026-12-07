"""Collectors: read new activity rows from local macOS databases.

Each collector takes a unix timestamp and returns rows of (device, ts, end_ts, app, url, title), or
None when its source does not exist on this Mac. Source databases are copied to a temp folder and
read from the copy; they are never opened in place or written.
"""
import datetime as dt
import shutil
import sqlite3
import struct
import tempfile
import time
from pathlib import Path

from common import FDA_HINT, idle_minutes, osa
from drift_logic import BROWSERS

HOME = Path.home()
_UTC = dt.timezone.utc
_UNIX = dt.datetime(1970, 1, 1, tzinfo=_UTC)
MAC_EPOCH = int((dt.datetime(2001, 1, 1, tzinfo=_UTC) - _UNIX).total_seconds())     # Safari, Screen Time, Biome
CHROME_EPOCH = int((_UNIX - dt.datetime(1601, 1, 1, tzinfo=_UTC)).total_seconds())  # Chromium, in microseconds
BIOME_REMOTE = HOME / "Library/Biome/streams/restricted/App.InFocus/remote"
MAX_FOCUS_SEC = 3600   # cap one app-focus interval (a phone left unlocked on one app)


def copy_sqlite(path):
    """Copy a live sqlite db (plus WAL/SHM) to a temp dir so the source is never touched."""
    path = Path(path)
    if not path.exists():
        return None
    tmp = Path(tempfile.mkdtemp(prefix="drift_nudge_"))
    try:
        for suffix in ("", "-wal", "-shm"):
            src = Path(str(path) + suffix)
            if src.exists():
                shutil.copy2(src, tmp / (path.name + suffix))
    except PermissionError:
        shutil.rmtree(tmp, ignore_errors=True)
        raise PermissionError(f"cannot read {path}: {FDA_HINT}")
    return tmp / path.name


def read_copy(path, sql, params):
    copy = copy_sqlite(path)
    if copy is None:
        return None
    try:
        con = sqlite3.connect(copy)
        try:
            return con.execute(sql(con), params).fetchall()
        finally:
            con.close()
    finally:
        shutil.rmtree(copy.parent, ignore_errors=True)


def collect_safari(since):
    def sql(con):
        cols = {r[1] for r in con.execute("pragma table_info(history_visits)")}
        origin = "v.origin" if "origin" in cols else "0"   # origin=1: synced from another device
        return (f"select {origin}, v.visit_time, i.url, v.title from history_visits v "
                "join history_items i on v.history_item=i.id where v.visit_time > ?")
    rows = read_copy(HOME / "Library/Safari/History.db", sql, (since - MAC_EPOCH,))
    if rows is None:
        return None
    return [("synced" if o else "mac", t + MAC_EPOCH, None, "com.apple.Safari", u, ti) for o, t, u, ti in rows]


def collect_chromium(app, base):
    def collect(since):
        if not (HOME / base).exists():
            return None
        try:
            names = sorted(p.name for p in (HOME / base).iterdir())
        except PermissionError:
            raise PermissionError(f"cannot list {HOME / base}: {FDA_HINT}")
        profiles = [HOME / base / n for n in names if n == "Default" or n.startswith("Profile ")]
        if not profiles:
            return None
        out = []
        for p in profiles:
            rows = read_copy(p / "History",
                             lambda _: "select v.visit_time, v.visit_duration, u.url, u.title from visits v "
                                       "join urls u on v.url=u.id where v.visit_time > ?",
                             (int((since + CHROME_EPOCH) * 1e6),))
            for t, d, u, ti in rows or []:
                start = t / 1e6 - CHROME_EPOCH
                out.append(("mac", start, start + d / 1e6 if d else None, app, u, ti))
        return out
    return collect


def collect_screentime(since):
    rows = read_copy(
        HOME / "Library/Application Support/Knowledge/knowledgeC.db",
        lambda _: "select s.ZDEVICEID, o.ZSTARTDATE, o.ZENDDATE, o.ZVALUESTRING from ZOBJECT o "
                  "left join ZSOURCE s on o.ZSOURCE=s.Z_PK "
                  "where o.ZSTREAMNAME='/app/usage' and o.ZSTARTDATE > ?",
        (since - MAC_EPOCH,))
    if rows is None:
        return None
    return [(dev or "mac", s + MAC_EPOCH, e + MAC_EPOCH if e else None, app, None, None) for dev, s, e, app in rows]


# ---- iPhone and other synced devices: Biome App.InFocus "remote" streams (SEGB v2 files of protobuf records) ----

def _varint(b, i):
    r = s = 0
    while True:
        c = b[i]
        i += 1
        r |= (c & 0x7F) << s
        s += 7
        if c < 0x80:
            return r, i


def protobuf_fields(b):
    """First value of each field number in a flat protobuf message (no nested decoding)."""
    i, out = 0, {}
    while i < len(b):
        key, i = _varint(b, i)
        field, wire = key >> 3, key & 7
        if wire == 0:
            v, i = _varint(b, i)
        elif wire == 1:
            v = struct.unpack("<d", b[i:i + 8])[0]
            i += 8
        elif wire == 2:
            n, i = _varint(b, i)
            v = b[i:i + n]
            i += n
        elif wire == 5:
            v = None
            i += 4
        else:
            raise ValueError(f"unexpected protobuf wire type {wire}")
        out.setdefault(field, v)
    return out


def parse_segb(b, name="<bytes>"):
    """Yield (mac_abs_ts, starting, bundle_id) from the bytes of one SEGB v2 App.InFocus file.

    Layout: 32-byte header ('SEGB', int32 count, double ts, ...); records from offset 32, each an
    8-byte header + protobuf, 4-byte aligned; entry table of (int32 end, int32 state, double ts)
    at the file's end, newest-first. Protobuf: 3=starting, 4=timestamp, 6=bundle id.
    The layout was worked out from files on disk; Apple does not document it."""
    if b[:4] != b"SEGB":
        raise ValueError(f"{name} is not a SEGB v2 file (magic {b[:4]!r})")
    count = struct.unpack("<i", b[4:8])[0]
    start = 32
    for i in range(count):
        end, state, _ = struct.unpack("<iid", b[len(b) - (i + 1) * 16:len(b) - i * 16])
        rec = b[start:32 + end]
        start = (32 + end + 3) // 4 * 4
        if state != 1:          # 1 = written; others are deleted or empty slots
            continue
        p = protobuf_fields(rec[8:])
        if 4 in p and 6 in p:
            yield p[4], bool(p.get(3)), p[6].decode()


def focus_intervals(events, since):
    """Rows from sorted (mac_ts, starting, app) events: an app's focus runs from its start event to
    the next event of any kind, capped at MAX_FOCUS_SEC. The newest start stays open until the next
    event arrives."""
    out = []
    for (t, starting, app), (t2, _, _) in zip(events, events[1:]):
        if starting and t + MAC_EPOCH > since:
            out.append((t + MAC_EPOCH, min(t2, t + MAX_FOCUS_SEC) + MAC_EPOCH, app))
    return out


def collect_iphone(since):
    if not BIOME_REMOTE.exists():
        return None
    try:
        devices = [d for d in BIOME_REMOTE.iterdir() if d.is_dir()]
    except PermissionError:
        raise PermissionError(f"cannot list {BIOME_REMOTE}: {FDA_HINT}")
    out = []
    for dev in devices:
        events = sorted(e for f in dev.iterdir() if f.is_file() and f.name.isdigit()
                        for e in parse_segb(f.read_bytes(), str(f)))
        out += [(f"remote:{dev.name[:8]}", start, end, app, None, None)
                for start, end, app in focus_intervals(events, since)]
    return out


COLLECTORS = {
    "safari": collect_safari,
    "chrome": collect_chromium("com.google.Chrome", "Library/Application Support/Google/Chrome"),
    "brave": collect_chromium("com.brave.Browser", "Library/Application Support/BraveSoftware/Brave-Browser"),
    "screentime": collect_screentime,
    "iphone": collect_iphone,
}


def sample_live(idle_skip_min):
    """Front app and front tab right now. Catches a long video that history logs as one visit."""
    if idle_minutes() > idle_skip_min:
        return []
    app = osa('tell application "System Events" to get bundle identifier of first application process '
              'whose frontmost is true')
    url = title = None
    if app in BROWSERS:
        name, expr = BROWSERS[app]
        out = osa(f'tell application "{name}" to if (count of windows) > 0 then get {expr}')
        if out:
            url, _, title = out.partition(", ")
    return [("mac", time.time(), None, app, url, title)]
