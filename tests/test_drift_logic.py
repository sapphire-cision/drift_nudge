"""Pure drift logic, exercised with synthetic rows on placeholder .example domains."""
import pytest

from drift_logic import (POINT_SEC, binge_hits, build_events, classify, current_streak, day_minutes,
                         ended_by_switch, host_of, minutes_by_bucket, nudge_level, recent_queries,
                         search_query, streaks, thresholds)

CFG = {
    "buckets": [
        {"name": "search", "drift": False, "url_contains": ["search.example/search"]},
        {"name": "video", "drift": True, "domains": ["video.example"], "apps": ["com.example.VideoApp"]},
        {"name": "social", "drift": True, "domains": ["social.example"]},
        {"name": "work", "drift": False, "domains": ["docs.example"], "apps": ["com.example.Editor"]},
    ],
    "streak_gap_min": 8,
    "level1_min": 10,
    "level2_min": 20,
    "late_night_start_hour": 23,
    "late_night_end_hour": 5,
    "late_night_factor": 0.5,
}
T0 = 1_000_000.0  # arbitrary synthetic unix time
MIN = 60


def ev(minute, bucket="video", drift=True, url=None, source="safari", phone=False, end=None):
    ts = T0 + minute * MIN
    return dict(source=source, device="mac", ts=ts, end=end if end is not None else ts + POINT_SEC,
                app=None, url=url, title=None, bucket=bucket, drift=drift, phone=phone)


# ---------- classification ----------

@pytest.mark.parametrize("url, host", [
    ("https://www.video.example/watch?v=1", "video.example"),
    ("https://m.video.example/", "m.video.example"),
    ("http://docs.example:8080/x", "docs.example"),
    (None, None),
    ("", None),
])
def test_host_of(url, host):
    assert host_of(url) == host


def test_classify_domain_and_subdomain():
    assert classify(CFG, "com.apple.Safari", "https://video.example/a") == ("video", True)
    assert classify(CFG, "com.apple.Safari", "https://m.video.example/a") == ("video", True)


def test_classify_does_not_match_lookalike_domain():
    assert classify(CFG, "com.apple.Safari", "https://notvideo.example/a") == ("other", False)


def test_classify_first_bucket_wins():
    cfg = {"buckets": [{"name": "a", "drift": False, "domains": ["video.example"]},
                       {"name": "b", "drift": True, "domains": ["video.example"]}]}
    assert classify(cfg, None, "https://video.example/") == ("a", False)


def test_classify_url_contains():
    assert classify(CFG, None, "https://search.example/search?q=x") == ("search", False)


def test_classify_app_only_when_no_url():
    assert classify(CFG, "com.example.VideoApp", None) == ("video", True)
    # With a URL present, the app id is ignored and the URL decides.
    assert classify(CFG, "com.example.VideoApp", "https://docs.example/") == ("work", False)


def test_classify_unknown_is_other():
    assert classify(CFG, "com.example.Unknown", None) == ("other", False)


@pytest.mark.parametrize("url, q", [
    ("https://search.example/search?q=hello+world", "hello world"),
    ("https://search.example/?q=%20padded%20", "padded"),
    ("https://search.example/?t=1&q=root", "root"),
    ("https://search.example/search?x=1", None),
    ("https://video.example/watch?q=nope", None),
    (None, None),
])
def test_search_query(url, q):
    assert search_query(url) == q


def test_build_events_skips_screentime_browser_rows_and_sets_flags():
    rows = [
        ("screentime", "mac", T0, T0 + 600, "com.apple.Safari", None, None),
        ("screentime", "DEVICE01", T0, T0 + 600, "com.example.VideoApp", None, None),
        ("safari", "mac", T0, None, "com.apple.Safari", "https://video.example/", "t"),
        ("live", "mac", T0, None, "com.example.Editor", None, None),
    ]
    events = build_events(CFG, rows)
    assert [e["source"] for e in events] == ["screentime", "safari", "live"]
    phone_row, safari, live = events
    assert phone_row["phone"] and phone_row["bucket"] == "video" and phone_row["end"] == T0 + 600
    assert not safari["phone"] and safari["end"] == T0 + POINT_SEC   # a point visit counts one minute
    assert not live["phone"] and live["bucket"] == "work"


# ---------- streaks and minutes ----------

def test_streaks_merge_within_gap_and_split_after():
    events = [ev(0), ev(5), ev(12, bucket="social"), ev(30)]
    s = streaks(events, gap_min=8)
    assert len(s) == 2
    assert s[0]["start"] == T0 and s[0]["end"] == T0 + 13 * MIN
    assert s[0]["minutes"] == pytest.approx(13)
    assert s[0]["label"] == "video/social"
    assert s[1]["start"] == T0 + 30 * MIN


def test_streaks_ignore_non_drift_events():
    events = [ev(0), ev(3, bucket="work", drift=False), ev(20)]
    assert len(streaks(events, gap_min=8)) == 2


def test_streak_counts_hosts():
    events = [ev(0, url="https://video.example/a"), ev(1, url="https://www.video.example/b")]
    assert streaks(events, 8)[0]["hosts"] == {"video.example": 2}


def test_current_streak_open_or_closed():
    events = [ev(0), ev(5)]
    assert current_streak(events, 8, now=T0 + 10 * MIN)["start"] == T0
    assert current_streak(events, 8, now=T0 + 6 * MIN + 8 * MIN + 1) is None


def test_ended_by_switch():
    s = streaks([ev(0), ev(5)], 8)[0]
    drifting = ev(5, source="live")
    switched = ev(5.5, bucket="work", drift=False, source="live")
    stale_switch = ev(1, bucket="work", drift=False, source="live")
    assert ended_by_switch(s, [ev(0), ev(5), switched])
    assert not ended_by_switch(s, [ev(0), drifting])
    assert not ended_by_switch(s, [stale_switch, ev(5)])
    assert not ended_by_switch(s, [ev(0), ev(5)])


def test_minutes_by_bucket_unions_overlaps_per_device_class():
    events = [ev(0, end=T0 + 10 * MIN), ev(5, end=T0 + 12 * MIN),   # overlap: 12 min
              ev(30),                                                  # separate: 1 min
              ev(0, phone=True, end=T0 + 4 * MIN)]
    mb = minutes_by_bucket(events, gap_min=8)
    assert mb[("video", False)] == pytest.approx(13)
    assert mb[("video", True)] == pytest.approx(4)


def test_day_minutes_counts_only_drift_buckets():
    events = [ev(0, end=T0 + 10 * MIN), ev(0, bucket="work", drift=False, end=T0 + 30 * MIN),
              ev(40, bucket="social", phone=True, end=T0 + 45 * MIN)]
    _, desk, phone = day_minutes(CFG, events)
    assert desk == pytest.approx(10)
    assert phone == pytest.approx(5)


# ---------- escalation ----------

@pytest.mark.parametrize("hour, late", [(22, False), (23, True), (0, True), (4, True), (5, False), (12, False)])
def test_thresholds_late_night(hour, late):
    l1, l2, is_late = thresholds(CFG, hour)
    assert is_late is late
    assert (l1, l2) == ((5, 10) if late else (10, 20))


NOW = T0 + 3600


@pytest.mark.parametrize("minutes, last, expected", [
    (5, None, None),                          # below level 1
    (10, None, 1),                            # level 1, first time
    (15, (NOW - 300, 1), None),               # level 1 already sent
    (20, (NOW - 300, 1), 2),                  # level 2 after a level 1
    (20, None, 2),                            # level 2 directly
    (25, (NOW - 10 * MIN, 2), None),          # level 2 sent recently: wait for repeat_min
    (40, (NOW - 15 * MIN, 2), 2),             # repeat after repeat_min
])
def test_nudge_level(minutes, last, expected):
    assert nudge_level(minutes, last, l1=10, l2=20, repeat_min=15, now=NOW) == expected


# ---------- patterns ----------

def test_binge_hits_counts_distinct_urls_in_window():
    pat = {"url_contains": "video.example/clips/", "window_min": 10}
    now = T0 + 20 * MIN
    events = [ev(5, url="https://video.example/clips/old"),       # outside the window
              ev(12, url="https://video.example/clips/a"),
              ev(13, url="https://video.example/clips/a"),        # duplicate URL
              ev(14, url="https://video.example/clips/b"),
              ev(15, url="https://video.example/watch?v=c"),       # not a clip
              ev(16)]                                               # no URL
    assert binge_hits(events, pat, now) == {"https://video.example/clips/a", "https://video.example/clips/b"}


def test_recent_queries_distinct_in_first_seen_order():
    now = T0 + 30 * MIN
    events = [ev(0, url="https://search.example/search?q=too+old"),
              ev(10, url="https://search.example/search?q=b"),
              ev(11, url="https://search.example/search?q=a"),
              ev(12, url="https://search.example/search?q=b"),
              ev(13, url="https://docs.example/page")]
    assert recent_queries(events, now, window_sec=25 * MIN) == ["b", "a"]
