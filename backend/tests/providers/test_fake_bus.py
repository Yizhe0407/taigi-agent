import asyncio
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from providers.bus import Direction, StopStatus
from providers.fake_bus import NETWORK_PATH, FakeBusProvider
from services.departures import provider as departures_provider
from services.departures.rows import _is_terminal_direction

TAIPEI = ZoneInfo("Asia/Taipei")
DAILY = "1111111"


def _leg(direction, stops, offsets, *starts, days=DAILY):
    return {"direction": direction, "patterns": [{"stops": stops, "offsets": offsets, "trips": [[s, days] for s in starts]}]}


NETWORK = {
    "routes": [
        {
            "name": "A1",
            "directions": [
                _leg(0, ["甲", "乙", "丙"], [0, 5, 10], "06:00", "06:20", "07:00"),
                _leg(1, ["丙", "乙", "甲"], [0, 5, 10], "06:00", "06:20", "07:00"),
            ],
        },
        {"name": "W1", "directions": [_leg(0, ["甲", "丁"], [0, 6], "08:00", days="1111100")]},
        {"name": "B2", "directions": [_leg(0, ["甲", "丁", "甲"], [0, 4, 8], "06:00"), _leg(1, ["甲", "丁", "甲"], [0, 4, 8], "06:30")]},
        {
            "name": "P2",
            "directions": [
                {
                    "direction": 0,
                    "patterns": [
                        {"stops": ["甲", "乙", "丙"], "offsets": [0, 5, 10], "trips": [["09:00", DAILY]]},
                        {"stops": ["甲", "丙"], "offsets": [0, 6], "trips": [["09:30", DAILY]]},
                    ],
                }
            ],
        },
    ]
}

MONDAY, SUNDAY = "2026-11-02", "2026-11-01"


def _at(hhmm: str, day: str = MONDAY) -> FakeBusProvider:
    now = datetime.fromisoformat(f"{day}T{hhmm}:00+08:00")
    return FakeBusProvider(NETWORK, clock=lambda: now)


def _row(provider: FakeBusProvider, stop: str, route: str, direction: Direction = Direction.OUTBOUND):
    return next(r for r in asyncio.run(provider.fetch_eta_at_stop(stop)) if r.route_name == route and r.direction == direction)


def test_counts_down_to_next_trip_at_stop():
    # A1 leaves 甲 at 06:00/06:20/07:00 and reaches 乙 5 min later.
    row = _row(_at("06:07"), "乙", "A1")
    assert row.status == StopStatus.AVAILABLE
    assert row.eta_seconds == 18 * 60
    assert row.arrival_at == datetime(2026, 11, 2, 6, 25, tzinfo=TAIPEI)
    assert row.sequence == 2
    assert row.vehicle_id == "FAKE-A1-0620"


def test_bus_arriving_now_has_zero_eta():
    assert _row(_at("06:25"), "乙", "A1").eta_seconds == 0


def test_uneven_gap_uses_the_real_next_trip():
    # No trip between 06:20 and 07:00, so at 06:30 the next bus at 乙 is 07:05.
    assert _row(_at("06:30"), "乙", "A1").eta_seconds == 35 * 60


@pytest.mark.parametrize(
    ("hhmm", "status"),
    [("05:59", StopStatus.NOT_DEPARTED), ("07:06", StopStatus.LAST_DEPARTED)],
)
def test_outside_service_hours(hhmm, status):
    row = _row(_at(hhmm), "乙", "A1")
    assert row.status == status
    assert row.eta_seconds is None
    assert row.arrival_at is None


def test_weekday_route_is_not_operating_on_sunday():
    assert _row(_at("07:00"), "甲", "W1").status == StopStatus.NOT_DEPARTED
    assert _row(_at("07:00", SUNDAY), "甲", "W1").status == StopStatus.NOT_OPERATING


def test_inbound_direction_has_its_own_stop_order():
    row = _row(_at("06:07"), "乙", "A1", Direction.INBOUND)
    assert row.sequence == 2
    assert row.eta_seconds == 18 * 60


def test_picks_earliest_trip_across_stop_patterns():
    # 09:00 trip reached 丙 at 09:10; the 09:30 express reaches it at 09:36 as its 2nd stop.
    row = _row(_at("09:12"), "丙", "P2")
    assert row.eta_seconds == 24 * 60
    assert row.sequence == 2


def test_loop_boards_at_first_occurrence_and_is_shown_at_its_terminal():
    rows = [r for r in asyncio.run(_at("05:00").fetch_eta_at_stop("甲")) if r.route_name == "B2"]
    assert [(r.direction, r.status) for r in rows] == [
        (Direction.OUTBOUND, StopStatus.NOT_DEPARTED),
        (Direction.INBOUND, StopStatus.NOT_DEPARTED),
    ]
    infos = asyncio.run(_at("12:00").load_route_info("甲"))
    assert not _is_terminal_direction("甲", infos, "B2", Direction.OUTBOUND)


def test_route_estimate_matches_stop_view():
    provider = _at("06:07")
    estimate = asyncio.run(provider.fetch_route_estimate("A1"))
    at_b = next(r for r in estimate if r.stop_name == "乙" and r.direction == Direction.OUTBOUND)
    assert at_b.eta_seconds == _row(provider, "乙", "A1").eta_seconds
    assert [r.stop_name for r in estimate if r.direction == Direction.INBOUND] == ["丙", "乙", "甲"]


def test_route_estimate_lists_the_longest_pattern():
    estimate = asyncio.run(_at("08:00").fetch_route_estimate("P2"))
    assert [r.stop_name for r in estimate] == ["甲", "乙", "丙"]


def test_unknown_route_and_stop_are_empty():
    provider = _at("12:00")
    assert asyncio.run(provider.fetch_route_estimate("Z9")) == []
    assert asyncio.run(provider.fetch_eta_at_stop("不存在")) == []
    assert asyncio.run(provider.load_route_info("不存在")) == {}


def test_route_info_has_terminals_and_stop_order():
    infos = asyncio.run(_at("12:00").load_route_info("甲"))
    assert set(infos) == {"A1", "W1", "B2", "P2"}
    assert infos["A1"].outbound_destination == "丙"
    assert infos["A1"].inbound_destination == "甲"
    assert infos["A1"].inbound_stops == ("丙", "乙", "甲")
    assert infos["W1"].inbound_stops == ()
    assert infos["W1"].inbound_destination == ""


def test_routes_at_stop():
    routes = asyncio.run(_at("12:00").fetch_routes_at_stop("丙"))
    assert [(r.route_name, r.direction) for r in routes] == [("A1", Direction.OUTBOUND), ("P2", Direction.OUTBOUND)]


def test_bundled_network_serves_kiosk_stops():
    provider = FakeBusProvider(NETWORK_PATH)
    for stop in ("斗六火車站", "雲林科技大學"):
        assert asyncio.run(provider.load_route_info(stop))
        assert asyncio.run(provider.fetch_eta_at_stop(stop))


@pytest.mark.parametrize(("value", "expected"), [("fake", FakeBusProvider), ("", None), ("tdx", None)])
def test_bus_provider_env_selects_source(monkeypatch, value, expected):
    from providers.tdx_bus import TdxBusProvider

    monkeypatch.setenv("BUS_PROVIDER", value)
    departures_provider.reset_provider()
    try:
        assert isinstance(departures_provider.get_provider(), expected or TdxBusProvider)
    finally:
        departures_provider.reset_provider()


def test_unknown_bus_provider_is_rejected(monkeypatch):
    monkeypatch.setenv("BUS_PROVIDER", "nope")
    departures_provider.reset_provider()
    with pytest.raises(ValueError, match="nope"):
        departures_provider.get_provider()
    departures_provider.reset_provider()


def test_positions_follow_the_timetable():
    positions = asyncio.run(_at("06:07").fetch_bus_positions("A1"))
    by_direction = {(p.direction, p.vehicle_id): (p.sequence, p.stop_name, p.arriving) for p in positions}
    assert by_direction == {
        (Direction.OUTBOUND, "FAKE-A1-0600"): (2, "乙", False),
        (Direction.INBOUND, "FAKE-A1-0600"): (2, "乙", False),
    }


def test_position_is_arriving_just_after_reaching_a_stop():
    (position,) = [p for p in asyncio.run(_at("06:05").fetch_bus_positions("A1")) if p.direction == Direction.OUTBOUND]
    assert (position.sequence, position.arriving) == (2, True)


def test_position_vehicle_matches_the_eta_vehicle():
    provider = _at("06:07")
    eta = _row(provider, "丙", "A1")
    (position,) = [p for p in asyncio.run(provider.fetch_bus_positions("A1")) if p.direction == Direction.OUTBOUND]
    assert position.vehicle_id == eta.vehicle_id


def test_no_positions_outside_service():
    assert asyncio.run(_at("05:00").fetch_bus_positions("A1")) == []
    assert asyncio.run(_at("06:07").fetch_bus_positions("nope")) == []
