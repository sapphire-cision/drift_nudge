"""Epoch constants and the SEGB / protobuf parser, using synthetic bytes."""
import datetime as dt
import struct

import pytest

from collectors import CHROME_EPOCH, MAC_EPOCH, MAX_FOCUS_SEC, focus_intervals, parse_segb, protobuf_fields

UTC = dt.timezone.utc


def test_epochs():
    assert dt.datetime.fromtimestamp(MAC_EPOCH, UTC) == dt.datetime(2001, 1, 1, tzinfo=UTC)
    assert dt.datetime.fromtimestamp(-CHROME_EPOCH, UTC) == dt.datetime(1601, 1, 1, tzinfo=UTC)


def record(ts, app, starting=True):
    """Protobuf with 3=starting (varint), 4=timestamp (double), 6=bundle id (bytes)."""
    name = app.encode()
    return (bytes([3 << 3 | 0, int(starting)]) + bytes([4 << 3 | 1]) + struct.pack("<d", ts)
            + bytes([6 << 3 | 2, len(name)]) + name)


def segb(records, states=None):
    """Build a SEGB v2 file: header, 4-byte-aligned records, newest-first entry table at the end."""
    states = states or [1] * len(records)
    body, ends = b"", []
    for r in records:
        body += b"\0" * 8 + r                     # 8-byte record header, then the protobuf
        ends.append(len(body))
        body += b"\0" * (-len(body) % 4)
    header = b"SEGB" + struct.pack("<i", len(records)) + struct.pack("<d", 0.0)
    header += b"\0" * (32 - len(header))
    # The parser reads 16-byte entries from the file's end, so the first record's entry goes last.
    entries = [struct.pack("<iid", end, st, 0.0) for end, st in zip(ends, states)]
    table = b"".join(reversed(entries))
    return header + body + table


def test_protobuf_fields_first_value_wins():
    b = bytes([1 << 3 | 0, 5, 1 << 3 | 0, 7])
    assert protobuf_fields(b) == {1: 5}


def test_protobuf_rejects_unknown_wire_type():
    with pytest.raises(ValueError):
        protobuf_fields(bytes([1 << 3 | 3]))


def test_parse_segb_reads_written_records_and_skips_deleted():
    data = segb([record(100.0, "com.example.A"), record(160.0, "com.example.B", starting=False),
                 record(200.0, "com.example.C")], states=[1, 1, 3])
    assert list(parse_segb(data)) == [(100.0, True, "com.example.A"), (160.0, False, "com.example.B")]


def test_parse_segb_rejects_bad_magic():
    with pytest.raises(ValueError, match="not a SEGB"):
        list(parse_segb(b"NOPE" + b"\0" * 40))


def test_focus_intervals_end_at_next_event_and_cap():
    events = [(100.0, True, "a"), (160.0, False, "a"), (200.0, True, "b"),
              (200.0 + MAX_FOCUS_SEC + 50, True, "c")]
    rows = focus_intervals(events, since=0)
    assert rows == [(100.0 + MAC_EPOCH, 160.0 + MAC_EPOCH, "a"),
                    (200.0 + MAC_EPOCH, 200.0 + MAX_FOCUS_SEC + MAC_EPOCH, "b")]
    # The newest start ("c") stays open; starts before `since` are dropped.
    assert focus_intervals(events, since=150.0 + MAC_EPOCH) == rows[1:]
