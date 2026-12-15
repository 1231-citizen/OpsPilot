from __future__ import annotations

import time

from app.core.clock import iso_after, now_iso, parse_iso, to_iso, utcnow
from app.core.ids import new_id, new_request_id, new_ulid

ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"


def test_ulid_shape() -> None:
    value = new_ulid()
    assert len(value) == 26
    assert set(value) <= set(ALPHABET)


def test_ulid_is_time_ordered() -> None:
    first = new_ulid()
    time.sleep(0.002)
    second = new_ulid()
    assert first < second  # 前 10 位是毫秒时间戳，字典序即时间序


def test_ids_are_unique() -> None:
    values = {new_ulid() for _ in range(2000)}
    assert len(values) == 2000


def test_prefixed_ids() -> None:
    assert new_request_id().startswith("req_")
    assert new_id("tc").startswith("tc_")


def test_iso_round_trip() -> None:
    raw = now_iso()
    assert raw.endswith("Z")
    parsed = parse_iso(raw)
    assert to_iso(parsed) == raw
    assert parse_iso(iso_after(60)) > utcnow()
