"""Pure drift logic: classification, streaks, escalation, and pattern detection.

No I/O and no clock reads: every function takes the time it needs as an argument, so it can be
tested with synthetic rows.
"""
from collections import Counter, defaultdict
from urllib.parse import parse_qs, urlsplit

POINT_SEC = 60   # a single page visit counts as one minute on its own

# Browser bundle id -> (AppleScript application name, expression for the front tab's URL and title)
BROWSERS = {
    "com.apple.Safari": ("Safari", "{URL, name} of current tab of front window"),
    "com.google.Chrome": ("Google Chrome", "{URL, title} of active tab of front window"),
    "com.brave.Browser": ("Brave Browser", "{URL, title} of active tab of front window"),
}


# ---------- classification ----------

def host_of(url):
    if not url:
        return None
    h = urlsplit(url).hostname or ""
    return h[4:] if h.startswith("www.") else h


def classify(cfg, app, url):
    """(bucket name, counts as drift) for one event. Buckets are tried top to bottom; first match
    wins. A URL matches by substring or by domain (including subdomains); an event without a URL
    matches by app bundle id."""
    host = host_of(url)
    for b in cfg["buckets"]:
        if url and any(s in url for s in b.get("url_contains", [])):
            return b["name"], b["drift"]
        if host and any(host == d or host.endswith("." + d) for d in b.get("domains", [])):
            return b["name"], b["drift"]
        if not url and app and app in b.get("apps", []):
            return b["name"], b["drift"]
    return "other", False


def search_query(url):
    """The `q` parameter of a search results URL: a path containing /search, or a bare site root
    carrying ?q= (engines that put results on the home page)."""
    if not url:
        return None
    parts = urlsplit(url)
    if "/search" not in parts.path and parts.path not in ("", "/"):
        return None
    q = parse_qs(parts.query).get("q")
    return q[0].strip() if q else None


def build_events(cfg, rows):
    """Turn stored rows (source, device, ts, end_ts, app, url, title) into classified events."""
    out = []
    for source, device, ts, end_ts, app, url, title in rows:
        # A browser app-usage row from Screen Time says nothing about the site; skip it.
        if source == "screentime" and app in BROWSERS:
            continue
        bucket, drift = classify(cfg, app, url)
        end = max(end_ts or 0, ts + POINT_SEC)
        out.append(dict(source=source, device=device, ts=ts, end=end, app=app, url=url, title=title,
                        bucket=bucket, drift=drift, phone=device != "mac" and source != "live"))
    return out


# ---------- streaks and minutes ----------

def streaks(events, gap_min):
    """Merge drift events into streaks: runs where the gap between drift activity is <= gap_min."""
    out = []
    for e in (e for e in events if e["drift"]):
        if out and e["ts"] - out[-1]["end"] <= gap_min * 60:
            s = out[-1]
            s["end"] = max(s["end"], e["end"])
        else:
            s = dict(start=e["ts"], end=e["end"], buckets=Counter(), hosts=Counter())
            out.append(s)
        s["buckets"][e["bucket"]] += 1
        if e["url"]:
            s["hosts"][host_of(e["url"])] += 1
    for s in out:
        s["minutes"] = (s["end"] - s["start"]) / 60
        s["label"] = "/".join(b for b, _ in s["buckets"].most_common(2))
    return out


def current_streak(events, gap_min, now):
    """The most recent streak if it is still open (its last activity within gap_min of now)."""
    return next((s for s in reversed(streaks(events, gap_min)) if now - s["end"] <= gap_min * 60), None)


def ended_by_switch(streak, events):
    """True when the newest live front-app sample, taken at or after the streak's last activity,
    is not drift: switching away ends the streak at once instead of after the gap."""
    live = [e for e in events if e["source"] == "live"]
    return bool(live) and live[-1]["ts"] >= streak["end"] - POINT_SEC and not live[-1]["drift"]


def minutes_by_bucket(events, gap_min):
    """Estimated minutes per (bucket, phone) as the union of each bucket's activity intervals."""
    groups = defaultdict(list)
    for e in events:
        groups[(e["bucket"], e["phone"])].append(e)
    out = {}
    for key, evs in groups.items():
        total, cur_s, cur_e = 0.0, None, None
        for e in sorted(evs, key=lambda e: e["ts"]):
            if cur_e is not None and e["ts"] - cur_e <= gap_min * 60:
                cur_e = max(cur_e, e["end"])
            else:
                if cur_e is not None:
                    total += cur_e - cur_s
                cur_s, cur_e = e["ts"], e["end"]
        if cur_e is not None:
            total += cur_e - cur_s
        out[key] = total / 60
    return out


def day_minutes(cfg, day_events):
    """(minutes per (bucket, phone), desktop drift minutes, phone drift minutes) for one day."""
    drift_names = {b["name"] for b in cfg["buckets"] if b["drift"]}
    mb = minutes_by_bucket(day_events, cfg["streak_gap_min"])
    desk = sum(v for (b, p), v in mb.items() if b in drift_names and not p)
    phone = sum(v for (b, p), v in mb.items() if b in drift_names and p)
    return mb, desk, phone


# ---------- escalation ----------

def thresholds(cfg, hour):
    """(level 1 minutes, level 2 minutes, is late night) for a local hour 0-23."""
    late = hour >= cfg["late_night_start_hour"] or hour < cfg["late_night_end_hour"]
    f = cfg["late_night_factor"] if late else 1.0
    return cfg["level1_min"] * f, cfg["level2_min"] * f, late


def nudge_level(minutes, last, l1, l2, repeat_min, now):
    """Which nudge an open streak gets now: 2 (dialog), 1 (notification), or None.

    `last` is (ts, level) of the latest streak nudge since the streak began, or None. Level 2 fires
    at l2 minutes, then repeats every repeat_min; level 1 fires once, at l1, if nothing has fired."""
    if minutes >= l2 and (last is None or last[1] < 2 or now - last[0] >= repeat_min * 60):
        return 2
    if minutes >= l1 and last is None:
        return 1
    return None


# ---------- patterns ----------

def binge_hits(events, pattern, now):
    """Distinct URLs containing pattern["url_contains"] within the last pattern["window_min"]."""
    since = now - pattern["window_min"] * 60
    return {e["url"] for e in events if e["ts"] >= since and e["url"] and pattern["url_contains"] in e["url"]}


def recent_queries(events, now, window_sec):
    """Distinct search queries within the window, in first-seen order."""
    return list(dict.fromkeys(q for e in events if e["ts"] >= now - window_sec
                              for q in [search_query(e["url"])] if q))
