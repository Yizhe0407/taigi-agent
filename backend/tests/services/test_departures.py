import asyncio
from dataclasses import replace
from datetime import datetime, timedelta
from unittest.mock import patch

import pytest

from providers.bus import (
    BusPosition,
    BusProvider,
    Direction,
    RouteAtStop,
    RouteInfo,
    RouteStopEstimate,
    StopArrival,
    StopStatus,
)
from services import departures
from services.departures import RouteBus
from services.departures import provider as _departures_provider
from services.departures.display import Card, Display, collect_display, publish
from services.departures.normalize import TAIPEI_TZ
from services.departures.renderers import _dest_arrival_text
from services.departures.rows import _is_terminal_direction


def _updated_at() -> datetime:
    return datetime.fromisoformat("2026-05-24T12:00:00+08:00")


_STATUS_BY_CODE = {
    0: StopStatus.AVAILABLE,
    1: StopStatus.NOT_DEPARTED,
    2: StopStatus.NOT_STOPPING,
    3: StopStatus.LAST_DEPARTED,
    4: StopStatus.NOT_OPERATING,
}


def _status(code: object) -> StopStatus:
    return _STATUS_BY_CODE.get(code, StopStatus.UNKNOWN)


def _info(route_name: str, go_dest: str = "", back_dest: str = "") -> RouteInfo:
    return RouteInfo(route_name=route_name, outbound_destination=go_dest, inbound_destination=back_dest)


def _info_map(rows: dict[str, dict]) -> dict[str, RouteInfo]:
    return {name: _info(name, row.get("go_dest", ""), row.get("back_dest", "")) for name, row in rows.items()}


def _arrival(row: dict) -> StopArrival:
    return StopArrival(
        route_name=row["sub_route_name"],
        direction=Direction(row.get("direction", 0)),
        status=_status(row.get("stop_status")),
        eta_seconds=row.get("estimate_seconds"),
        sequence=row.get("stop_sequence"),
        scheduled_time=row.get("scheduled_time"),
        vehicle_id=row.get("car_id"),
    )


def _estimate(row: dict, route_name: str) -> RouteStopEstimate:
    return RouteStopEstimate(
        stop_name=row.get("stop_name", ""),
        sequence=row.get("stop_sequence"),
        direction=Direction(row.get("direction", 0)),
        status=_status(row.get("stop_status")),
        eta_seconds=row.get("estimate_seconds"),
        scheduled_time=row.get("scheduled_time"),
        vehicle_id=row.get("car_id"),
        route_name=route_name,
    )


class FakeBusProvider(BusProvider):
    """In-memory BusProvider used to drive `services.departures` from tests.

    Fixtures are written in the upstream TDX row shape and translated into the
    provider-neutral models at this boundary, exactly as a real adapter does —
    `services.departures` only ever sees typed rows.

    Fixture schema:
      eta_at_stop rows:    sub_route_name, direction (0/1), stop_status (0-4), estimate_seconds
      route_estimate rows: stop_name, stop_sequence, direction (0/1), stop_status, estimate_seconds
      routes_at_stop rows: sub_route_name, direction
      route_info values:   {go_dest: str, back_dest: str}
    """

    def __init__(
        self,
        *,
        route_info: dict[str, dict] | None = None,
        eta_at_stop: list[dict] | None = None,
        route_estimate: list[dict] | None = None,
        route_estimate_by_id: dict[str, list[dict]] | None = None,
        routes_at_stop: list[dict] | None = None,
        eta_error: Exception | None = None,
        route_estimate_error: Exception | None = None,
        bus_positions: list[BusPosition] | None = None,
        bus_positions_error: Exception | None = None,
    ) -> None:
        self._bus_positions = bus_positions or []
        self._bus_positions_error = bus_positions_error
        self._route_info = route_info or {}
        self._eta_at_stop = eta_at_stop or []
        self._route_estimate = route_estimate or []
        # Per-route override for tests where different routes must expose
        # different stop sequences (e.g. one route terminating at a landmark,
        # another continuing through the plain town stop past it).
        self._route_estimate_by_id = route_estimate_by_id or {}
        self._routes_at_stop = routes_at_stop or []
        self._eta_error = eta_error
        self._route_estimate_error = route_estimate_error
        # Live route-estimate requests, in call order — lets tests pin how many
        # upstream round-trips a renderer costs.
        self.route_estimate_calls: list[str] = []

    async def fetch_routes_at_stop(self, stop_name: str) -> list[RouteAtStop]:
        return [RouteAtStop(route_name=row["sub_route_name"], direction=Direction(row.get("direction", 0))) for row in self._routes_at_stop]

    async def fetch_eta_at_stop(self, stop_name: str) -> list[StopArrival]:
        if self._eta_error is not None:
            raise self._eta_error
        return [_arrival(row) for row in self._eta_at_stop]

    async def fetch_route_estimate(self, sub_route_name: str) -> list[RouteStopEstimate]:
        self.route_estimate_calls.append(sub_route_name)
        if self._route_estimate_error is not None:
            raise self._route_estimate_error
        rows = self._route_estimate_by_id.get(sub_route_name, self._route_estimate)
        return [_estimate(row, sub_route_name) for row in rows]

    async def fetch_bus_positions(self, route_name: str) -> list[BusPosition]:
        if self._bus_positions_error is not None:
            raise self._bus_positions_error
        return [p for p in self._bus_positions if p.route_name == route_name]

    async def load_route_info(self, stop_name: str) -> dict[str, RouteInfo]:
        # Like a real adapter, route topology comes with route discovery: each
        # route's stop order is read from the same rows its estimate serves.
        infos = _info_map(self._route_info)
        return {name: self._with_stops(info) for name, info in infos.items()}

    def _with_stops(self, info: RouteInfo) -> RouteInfo:
        rows = self._route_estimate_by_id.get(info.route_name, self._route_estimate)

        def _order(direction: int) -> tuple[str, ...]:
            ordered = sorted((r for r in rows if r.get("direction", 0) == direction and r.get("stop_name")), key=lambda r: r.get("stop_sequence") or 0)
            return tuple(r["stop_name"] for r in ordered)

        return replace(info, outbound_stops=_order(0), inbound_stops=_order(1))


@pytest.fixture
def use_provider(monkeypatch):
    """Swap `services.departures.provider._provider` for the duration of a test."""

    def _install(provider: BusProvider) -> BusProvider:
        monkeypatch.setattr(_departures_provider, "_provider", provider)
        return provider

    return _install


def test_build_departure_snapshot_classifies_and_sorts_routes(use_provider):
    use_provider(
        FakeBusProvider(
            route_info={
                "201": {"id": "201", "go_dest": "雲林科技大學", "back_dest": "高鐵雲林站"},
                "301": {"id": "301", "go_dest": "雲林科技大學", "back_dest": "斗六"},
                "302": {"id": "302", "go_dest": "雲林科技大學", "back_dest": "虎尾"},
                "7101": {"id": "7101", "go_dest": "雲林科技大學", "back_dest": "麥寮"},
                "7000D": {"id": "7000D", "go_dest": "台北站", "back_dest": "梅山站"},
                "101": {"id": "101", "go_dest": "受天宮", "back_dest": "斗六棒球場"},
            },
            eta_at_stop=[
                # direction=1 = 回程
                {"sub_route_name": "302", "direction": 1, "stop_status": 0, "estimate_seconds": 1500},
                {"sub_route_name": "101", "direction": 1, "stop_status": 3, "estimate_seconds": None},
                {"sub_route_name": "201", "direction": 1, "stop_status": 0, "estimate_seconds": 120},
                {"sub_route_name": "7000D", "direction": 1, "stop_status": 1, "estimate_seconds": None},
                {"sub_route_name": "301", "direction": 1, "stop_status": 0, "estimate_seconds": 720},
                {"sub_route_name": "7101", "direction": 1, "stop_status": 4, "estimate_seconds": None},
            ],
        )
    )

    snapshot = asyncio.run(
        departures.build_departure_snapshot(
            "雲林科技大學",
            go_back=1,  # 回程 = direction 1
            updated_at=_updated_at(),
        )
    )

    assert snapshot.stop_name == "雲林科技大學"
    assert snapshot.direction_filter == 1
    assert snapshot.updated_at == _updated_at()
    assert snapshot.summary.available_count == 3
    assert snapshot.summary.not_departed_count == 1  # only stop_status=1; status=4 → unknown
    assert snapshot.summary.last_departed_count == 1
    assert snapshot.summary.unknown_count == 1  # stop_status=4 (今日未營運)
    assert [route.route for route in snapshot.routes] == [
        "201",
        "301",
        "302",
        "7000D",
        "101",
        "7101",
    ]
    assert [route.decision for route in snapshot.routes] == [
        "arriving_soon",
        "can_wait",
        "long_wait",
        "not_departed",
        "last_departed",
        "unknown",
    ]
    assert snapshot.routes[0].status_text == "即將到站"
    assert snapshot.routes[1].decision_text == "可以等"
    assert snapshot.routes[2].decision_text == "等待較久"
    assert snapshot.routes[3].section == "not_departed"
    assert snapshot.routes[4].section == "last_departed"
    assert snapshot.routes[5].status_text == "今日未營運"
    assert snapshot.routes[5].section == "unknown"


def test_build_departure_snapshot_applies_direction_filter(use_provider):
    use_provider(
        FakeBusProvider(
            route_info={
                "201": {"id": "201", "go_dest": "雲林科技大學", "back_dest": "高鐵雲林站"},
            },
            eta_at_stop=[
                {"sub_route_name": "201", "direction": 0, "stop_status": 0, "estimate_seconds": 360},
                {"sub_route_name": "201", "direction": 1, "stop_status": 0, "estimate_seconds": 480},
            ],
        )
    )

    snapshot = asyncio.run(
        departures.build_departure_snapshot(
            "雲林科技大學",
            go_back=0,  # 去程 = direction 0
            updated_at=_updated_at(),
        )
    )

    assert len(snapshot.routes) == 1
    assert snapshot.routes[0].go_back == 0
    assert snapshot.routes[0].direction == "往雲林科技大學"


def test_build_departure_snapshot_marks_unexpected_values_unknown(use_provider):
    use_provider(
        FakeBusProvider(
            route_info={
                "201": {"id": "201", "go_dest": "雲林科技大學", "back_dest": "高鐵雲林站"},
            },
            # stop_status=0 but no estimate_seconds → data inconsistency → UNKNOWN
            eta_at_stop=[{"sub_route_name": "201", "direction": 1, "stop_status": 0, "estimate_seconds": None}],
        )
    )

    snapshot = asyncio.run(
        departures.build_departure_snapshot(
            "雲林科技大學",
            go_back=1,
            updated_at=_updated_at(),
        )
    )

    assert snapshot.summary.unknown_count == 1
    assert snapshot.routes[0].section == "unknown"
    assert snapshot.routes[0].decision == "unknown"
    assert snapshot.routes[0].decision_text == "資料異常"


def test_build_departure_snapshot_wraps_provider_errors(use_provider):
    use_provider(FakeBusProvider(eta_error=RuntimeError("upstream failed")))

    with pytest.raises(departures.DepartureSnapshotUnavailable) as error:
        asyncio.run(departures.build_departure_snapshot("雲林科技大學"))

    assert "公車資訊暫時無法取得" in str(error.value)


def test_build_route_detail_returns_structured_stop_order(use_provider):
    use_provider(
        FakeBusProvider(
            route_info={
                "201": {"id": "201", "go_dest": "雲林科技大學", "back_dest": "高鐵雲林站"},
            },
            route_estimate=[
                {"stop_name": "高鐵雲林站", "stop_sequence": 3, "direction": 1, "stop_status": 1, "estimate_seconds": None},
                {"stop_name": "雲林科技大學", "stop_sequence": 1, "direction": 1, "stop_status": 0, "estimate_seconds": 0},
                {"stop_name": "大學路口", "stop_sequence": 2, "direction": 1, "stop_status": 0, "estimate_seconds": 240},
                {"stop_name": "雲林科技大學", "stop_sequence": 4, "direction": 0, "stop_status": 3, "estimate_seconds": None},
            ],
        )
    )

    detail = asyncio.run(
        departures.build_route_detail(
            "201",
            "雲林科技大學",
            go_back=1,  # 回程 = direction 1
        )
    )

    assert detail.route == "201"
    assert detail.route_id == "201"
    assert detail.stop_name == "雲林科技大學"
    assert detail.direction_filter == 1
    assert len(detail.directions) == 1
    direction = detail.directions[0]
    assert direction.go_back == 1
    assert direction.label == "往高鐵雲林站"
    assert [stop.name for stop in direction.stops] == [
        "雲林科技大學",
        "大學路口",
        "高鐵雲林站",
    ]
    assert direction.stops[0].is_current_stop is True
    assert direction.stops[0].status_text == "即將到站"
    assert direction.stops[1].minutes == 4
    assert direction.stops[2].status_text == "未發車"


def test_build_route_detail_skips_traffic_controlled_stop(use_provider):
    """StopStatus=2 (交管不停靠) rows must be dropped before classify, not shown
    as "狀態不明" in the stop-order detail."""
    use_provider(
        FakeBusProvider(
            route_info={
                "201": {"id": "201", "go_dest": "雲林科技大學", "back_dest": "高鐵雲林站"},
            },
            route_estimate=[
                {"stop_name": "雲林科技大學", "stop_sequence": 1, "direction": 1, "stop_status": 0, "estimate_seconds": 0},
                {"stop_name": "大學路口", "stop_sequence": 2, "direction": 1, "stop_status": 2, "estimate_seconds": None},
                {"stop_name": "高鐵雲林站", "stop_sequence": 3, "direction": 1, "stop_status": 1, "estimate_seconds": None},
            ],
        )
    )

    detail = asyncio.run(departures.build_route_detail("201", "雲林科技大學", go_back=1))

    direction = detail.directions[0]
    names = [stop.name for stop in direction.stops]
    assert "大學路口" not in names  # traffic-controlled stop dropped, not shown as 狀態不明
    assert names == ["雲林科技大學", "高鐵雲林站"]
    assert all(stop.status_text != "狀態不明" for stop in direction.stops)


def test_build_route_detail_raises_not_found_for_non_kiosk_route(use_provider):
    use_provider(FakeBusProvider(route_info={}))

    with pytest.raises(departures.RouteDetailNotFound) as error:
        asyncio.run(departures.build_route_detail("999", "雲林科技大學"))

    assert "找不到停靠路線 999" in str(error.value)


# ── string renderers ──────────────────────────────────────────────────────────


def test_render_stop_arrival_statuses_groups_by_section(use_provider):
    use_provider(
        FakeBusProvider(
            route_info={
                "201": {"id": "201", "go_dest": "雲林科技大學", "back_dest": "高鐵雲林站"},
                "7000D": {"id": "7000D", "go_dest": "台北站", "back_dest": "梅山站"},
                "101": {"id": "101", "go_dest": "受天宮", "back_dest": "斗六棒球場"},
            },
            eta_at_stop=[
                {"sub_route_name": "201", "direction": 1, "stop_status": 0, "estimate_seconds": 720},
                {"sub_route_name": "7000D", "direction": 1, "stop_status": 1, "estimate_seconds": None},
                {"sub_route_name": "101", "direction": 1, "stop_status": 3, "estimate_seconds": None},
            ],
        )
    )

    statuses = asyncio.run(departures.render_stop_arrival_statuses("雲林科技大學", go_back=1))
    assert statuses == (
        "雲林科技大學 目前到站狀態：\n有車：\n201 往高鐵雲林站：約十二分鐘後\n尚未發車：\n7000D 往梅山站：未發車\n末班已過：\n101 往斗六棒球場：末班駛離"
    )


def test_render_stop_arrival_statuses_surfaces_unknown_count(use_provider):
    use_provider(
        FakeBusProvider(
            route_info={
                "201": {"id": "201", "go_dest": "雲林科技大學", "back_dest": "高鐵雲林站"},
                "999": {"id": "999", "go_dest": "某站", "back_dest": "某站"},
            },
            eta_at_stop=[
                {"sub_route_name": "201", "direction": 1, "stop_status": 0, "estimate_seconds": 720},
                # stop_status 4 = 今日未營運 → classified UNKNOWN, excluded from the
                # section groups but must still be surfaced as a count.
                {"sub_route_name": "999", "direction": 1, "stop_status": 4, "estimate_seconds": None},
            ],
        )
    )

    statuses = asyncio.run(departures.render_stop_arrival_statuses("雲林科技大學", go_back=1))
    assert statuses == ("雲林科技大學 目前到站狀態：\n有車：\n201 往高鐵雲林站：約十二分鐘後\n1 條路線今日未營運或無即時資料")


def test_render_stop_arrival_statuses_all_unknown_still_reports_count(use_provider):
    use_provider(
        FakeBusProvider(
            route_info={"999": {"id": "999", "go_dest": "某站", "back_dest": "某站"}},
            eta_at_stop=[
                {"sub_route_name": "999", "direction": 1, "stop_status": 4, "estimate_seconds": None},
            ],
        )
    )

    statuses = asyncio.run(departures.render_stop_arrival_statuses("雲林科技大學", go_back=1))
    assert statuses == "雲林科技大學 目前到站狀態：\n1 條路線今日未營運或無即時資料"


def test_render_arrivals_uses_classify(use_provider):
    use_provider(
        FakeBusProvider(
            route_info={
                "201": {"id": "201", "go_dest": "斗六火車站", "back_dest": "高鐵雲林站"},
            },
            route_estimate=[
                {"stop_name": "雲林科技大學", "stop_sequence": 1, "direction": 0, "stop_status": 0, "estimate_seconds": 120},
                {"stop_name": "雲林科技大學", "stop_sequence": 1, "direction": 1, "stop_status": 0, "estimate_seconds": 720},
                {"stop_name": "其他站", "stop_sequence": 2, "direction": 0, "stop_status": 0, "estimate_seconds": 0},
            ],
        )
    )

    assert asyncio.run(departures.render_arrivals("201", "雲林科技大學")) == ("往斗六火車站：即將到站\n往高鐵雲林站：約十二分鐘後到這站")


def test_render_arrivals_drops_the_direction_that_ends_here(use_provider):
    """Like the stop snapshot, a direction terminating at the kiosk is not a
    bus to board: neither spoken nor shown."""
    use_provider(
        FakeBusProvider(
            route_info={"7131": {"id": "7131", "go_dest": "梅林", "back_dest": "斗六火車站"}},
            route_estimate=[
                {"stop_name": "斗六火車站", "stop_sequence": 1, "direction": 0, "stop_status": 1, "estimate_seconds": None},
                {"stop_name": "斗六火車站", "stop_sequence": 30, "direction": 1, "stop_status": 1, "estimate_seconds": None},
            ],
        )
    )

    async def run():
        with collect_display() as sink:
            text = await departures.render_arrivals("7131", "斗六火車站")
        return text, sink.display

    text, display = asyncio.run(run())
    assert "往梅林" in text
    assert "往斗六火車站" not in text
    assert display == Display("arrivals", cards=(Card("7131", 0),))


def test_render_arrivals_says_so_when_this_stop_is_the_only_terminus(use_provider):
    use_provider(
        FakeBusProvider(
            route_info={"7131": {"id": "7131", "go_dest": "梅林", "back_dest": "斗六火車站"}},
            route_estimate=[
                {"stop_name": "斗六火車站", "stop_sequence": 30, "direction": 1, "stop_status": 1, "estimate_seconds": None},
            ],
        )
    )
    assert asyncio.run(departures.render_arrivals("7131", "斗六火車站")) == "斗六火車站 是路線 7131 的終點站，在這裡不能上車。"


def test_render_arrivals_skips_traffic_controlled_stop(use_provider):
    """StopStatus=2 (交管不停靠) rows must be dropped before classify, not shown
    as "狀態不明" — consistent with `iter_scoped_stop_etas`'s silent skip."""
    use_provider(
        FakeBusProvider(
            route_info={
                "201": {"id": "201", "go_dest": "雲林科技大學", "back_dest": "高鐵雲林站"},
            },
            route_estimate=[
                {"stop_name": "雲林科技大學", "stop_sequence": 1, "direction": 0, "stop_status": 2, "estimate_seconds": None},
                {"stop_name": "雲林科技大學", "stop_sequence": 1, "direction": 1, "stop_status": 0, "estimate_seconds": 720},
            ],
        )
    )
    result = asyncio.run(departures.render_arrivals("201", "雲林科技大學"))
    assert "狀態不明" not in result
    assert "往高鐵雲林站：約十二分鐘後到這站" in result
    assert "往雲林科技大學" not in result  # the traffic-controlled direction is dropped entirely


def test_render_route_stops_lists_both_directions(use_provider):
    use_provider(
        FakeBusProvider(
            route_info={
                "201": {"id": "201", "go_dest": "雲林科技大學", "back_dest": "高鐵雲林站"},
            },
            route_estimate=[
                {"stop_name": "高鐵雲林站", "stop_sequence": 1, "direction": 0, "stop_status": 1, "estimate_seconds": None},
                {"stop_name": "雲林科技大學", "stop_sequence": 2, "direction": 0, "stop_status": 0, "estimate_seconds": 0},
                {"stop_name": "雲林科技大學", "stop_sequence": 1, "direction": 1, "stop_status": 0, "estimate_seconds": 0},
                {"stop_name": "高鐵雲林站", "stop_sequence": 2, "direction": 1, "stop_status": 0, "estimate_seconds": 240},
            ],
        )
    )

    assert asyncio.run(departures.render_route_stops("201", "雲林科技大學")) == (
        "往雲林科技大學：高鐵雲林站、雲林科技大學\n往高鐵雲林站：雲林科技大學、高鐵雲林站"
    )


def test_render_route_stops_mishearing_auto_resolves_top_candidate(use_provider):
    """ASR rescue: mis-heard route auto-resolves the top candidate's real stop list."""
    use_provider(
        FakeBusProvider(
            route_info={"7126": {"id": "7126", "go_dest": "斗六火車站", "back_dest": "雲林科技大學"}},
            route_estimate=[
                {"stop_name": "雲林科技大學", "stop_sequence": 1, "direction": 0, "stop_status": 0, "estimate_seconds": 0},
                {"stop_name": "斗六火車站", "stop_sequence": 2, "direction": 0, "stop_status": 0, "estimate_seconds": 600},
            ],
        )
    )
    result = asyncio.run(departures.render_route_stops("7226", "雲林科技大學"))
    assert "最接近的是「7126」" in result
    assert "往斗六火車站：雲林科技大學、斗六火車站" in result
    assert "本站沒有路線" not in result  # took the auto-resolve path, not the fallback


def test_render_routes_at_stop_lists_unique_routes(use_provider):
    use_provider(
        FakeBusProvider(
            routes_at_stop=[
                {"sub_route_name": "201", "direction": 0},
                {"sub_route_name": "201", "direction": 1},
                {"sub_route_name": "7126", "direction": 0},
            ],
        )
    )

    assert asyncio.run(departures.render_routes_at_stop("雲林科技大學")) == ("雲林科技大學 停靠路線：\n201\n7126")


def test_render_stop_on_route_found(use_provider):
    use_provider(
        FakeBusProvider(
            route_info={"201": {"id": "201", "go_dest": "高鐵雲林站", "back_dest": "雲林科技大學"}},
            route_estimate=[
                {"direction": 0, "stop_sequence": 1, "stop_name": "雲林科技大學", "stop_status": 0, "estimate_seconds": 600},
                {"direction": 0, "stop_sequence": 2, "stop_name": "斗六火車站", "stop_status": 0, "estimate_seconds": 1200},
            ],
        )
    )
    result = asyncio.run(departures.render_stop_on_route("201", "斗六火車站", "雲林科技大學"))
    assert result.startswith("有")
    assert "201" in result
    assert "斗六火車站" in result


def test_render_stop_on_route_not_found(use_provider):
    use_provider(
        FakeBusProvider(
            route_info={"201": {"id": "201", "go_dest": "高鐵雲林站", "back_dest": "雲林科技大學"}},
            route_estimate=[
                {"direction": 0, "stop_sequence": 1, "stop_name": "雲林科技大學", "stop_status": 0, "estimate_seconds": 600},
            ],
        )
    )
    result = asyncio.run(departures.render_stop_on_route("201", "台北101", "雲林科技大學"))
    assert result.startswith("沒有")


def test_render_stop_on_route_mishearing_auto_resolves_top_candidate(use_provider):
    """ASR rescue: mis-heard route auto-resolves the top candidate's real 有/沒有 answer."""
    use_provider(
        FakeBusProvider(
            route_info={"7126": {"id": "7126", "go_dest": "斗六火車站", "back_dest": "雲林科技大學"}},
            route_estimate=[
                {"direction": 0, "stop_sequence": 1, "stop_name": "雲林科技大學", "stop_status": 0, "estimate_seconds": 0},
                {"direction": 0, "stop_sequence": 2, "stop_name": "斗六火車站", "stop_status": 0, "estimate_seconds": 600},
            ],
        )
    )
    result = asyncio.run(departures.render_stop_on_route("7226", "斗六火車站", "雲林科技大學"))
    assert "最接近的是「7126」" in result
    assert "有，7126" in result
    assert "本站沒有路線" not in result  # took the auto-resolve path, not the fallback


def test_render_arrivals_route_not_found_lists_similar_routes(use_provider):
    """Route not found: error lists similarity-ranked candidates, not the full stop list (ASR rescue path)."""
    use_provider(
        FakeBusProvider(
            route_info={
                "201": {"id": "201", "go_dest": "雲林科技大學", "back_dest": "高鐵雲林站"},
                "701": {"id": "701", "go_dest": "雲林科技大學", "back_dest": "斗六火車站"},
                "7126": {"id": "7126", "go_dest": "雲林科技大學", "back_dest": "斗六火車站"},
            },
        )
    )
    result = asyncio.run(departures.render_arrivals("301", "雲林科技大學"))
    # No estimate data for the candidates → auto-resolve can't produce a real
    # status → fall back to the plain candidate-list miss message.
    assert result.startswith("本站沒有路線 301。相近路線：")
    assert "201" in result
    assert "701" in result
    assert "7126" not in result


def test_render_arrivals_route_not_found_unrelated_input_no_candidates(use_provider):
    """Completely unrelated route input: no candidate list, just the plain not-found message."""
    use_provider(
        FakeBusProvider(
            route_info={
                "201": {"id": "201", "go_dest": "雲林科技大學", "back_dest": "高鐵雲林站"},
            },
        )
    )
    result = asyncio.run(departures.render_arrivals("ABCDE", "雲林科技大學"))
    assert result == "本站沒有路線 ABCDE。"
    assert "相近路線" not in result


def test_render_arrivals_route_not_found_empty_route_info(use_provider):
    """Empty route_info: fall back to plain not-found message, no dangling colon."""
    use_provider(FakeBusProvider(route_info={}))
    result = asyncio.run(departures.render_arrivals("221", "雲林科技大學"))
    assert result == "本站沒有路線 221。"


def test_render_arrivals_mishearing_auto_resolves_top_candidate(use_provider):
    """ASR rescue: mis-heard route auto-resolves the top candidate's real status.

    The 4B won't issue a second tool call, so the renderer re-queries itself and
    returns the candidate's actual arrival status behind a confirmation prefix —
    no fabricated ETA. Guards against the turn-1 time-hallucination regression.
    """
    use_provider(
        FakeBusProvider(
            route_info={"7126": {"id": "7126", "go_dest": "斗六火車站", "back_dest": "雲林科技大學"}},
            route_estimate=[
                {"direction": 0, "stop_sequence": 1, "stop_name": "雲林科技大學", "stop_status": 3, "estimate_seconds": None},
            ],
        )
    )
    # 7226 is not served; 7126 is the phonetic candidate and its real status is
    # "末班已過" (stop_status=3) — the reply must carry that, not a made-up time.
    result = asyncio.run(departures.render_arrivals("7226", "雲林科技大學"))
    assert "最接近的是「7126」" in result
    assert "分鐘後" not in result  # no fabricated ETA leaked in
    assert "本站沒有路線" not in result  # took the auto-resolve path, not the fallback
    # The mis-heard route number must not be restated: a compressive downstream
    # model treats a repeated original term as license to echo it back instead
    # of the resolved canonical route (eval R9 "YO2"→Y02).
    assert "7226" not in result


# ── render_arrivals_to_destination ───────────────────────────────────────────


def _two_routes_to_station(use_provider):
    def rows(seconds):
        return [
            {"direction": 0, "stop_sequence": 1, "stop_name": "雲林科技大學", "stop_status": 0, "estimate_seconds": seconds},
            {"direction": 0, "stop_sequence": 2, "stop_name": "斗六火車站", "stop_status": 0, "estimate_seconds": seconds + 720},
        ]

    use_provider(
        FakeBusProvider(
            route_info={
                "201": {"id": "201", "go_dest": "斗六火車站", "back_dest": "雲林科技大學"},
                "301": {"id": "301", "go_dest": "斗六火車站", "back_dest": "雲林科技大學"},
            },
            route_estimate_by_id={"201": rows(900), "301": rows(480)},
        )
    )


def test_render_arrivals_to_destination_returns_only_the_fastest(use_provider):
    """The model can't volunteer a second bus it never sees; follow-ups get the rest."""
    _two_routes_to_station(use_provider)

    result = asyncio.run(departures.render_arrivals_to_destination("斗六火車站", "雲林科技大學"))

    assert result.startswith("301 ")
    assert "八分" in result
    assert "201" not in result


def test_render_other_arrivals_walks_the_rest_of_a_destination(use_provider):
    _two_routes_to_station(use_provider)

    def other(said):
        return asyncio.run(departures.render_other_arrivals("斗六火車站", said, "雲林科技大學"))

    assert other(["301"]) == "還有一班是201，約十五分鐘後到這站。"
    assert other(["301", "201"]) == "去斗六火車站沒有別台車了喔。"


def test_render_other_arrivals_without_destination_uses_the_whole_stop(use_provider):
    use_provider(
        FakeBusProvider(
            route_info={
                "201": {"id": "201", "go_dest": "雲林科技大學", "back_dest": "高鐵雲林站"},
                "301": {"id": "301", "go_dest": "雲林科技大學", "back_dest": "斗六"},
                "7000D": {"id": "7000D", "go_dest": "台北站", "back_dest": "梅山站"},
            },
            eta_at_stop=[
                {"sub_route_name": "201", "direction": 1, "stop_status": 0, "estimate_seconds": 120},
                {"sub_route_name": "301", "direction": 1, "stop_status": 0, "estimate_seconds": 720},
                {"sub_route_name": "7000D", "direction": 1, "stop_status": 1, "estimate_seconds": None},
            ],
        )
    )

    def other(said):
        return asyncio.run(departures.render_other_arrivals(None, said, "雲林科技大學"))

    assert other(["201"]) == "還有一班是301，約十二分鐘後到這站。"
    assert other(["201", "301"]) == "還有一班是7000D，還沒發車。"
    assert other(["201", "301", "7000D"]) == "目前沒有別台車了喔。"


def test_render_arrivals_to_destination_no_dest_eta_when_kiosk_not_departed(use_provider):
    """Kiosk row 未發車 but the destination row carries an ETA from an *earlier*
    trip already past the kiosk — quoting it yields impossible replies like
    「預計22:46發車，22:37抵達」. The 抵達 suffix must be suppressed. Eval v6 case D9.
    """
    use_provider(
        FakeBusProvider(
            route_info={"201": {"id": "201", "go_dest": "高鐵雲林站", "back_dest": "雲林科技大學"}},
            route_estimate=[
                {"direction": 0, "stop_sequence": 1, "stop_name": "雲林科技大學", "stop_status": 1, "estimate_seconds": None},
                {"direction": 0, "stop_sequence": 2, "stop_name": "高鐵雲林站", "stop_status": 0, "estimate_seconds": 300},
            ],
        )
    )
    result = asyncio.run(departures.render_arrivals_to_destination("高鐵雲林站", "雲林科技大學"))
    assert "未發車" in result
    assert "抵達" not in result


def test_destination_arrival_time_comes_from_the_estimate_not_from_now():
    """A cached estimate observed 200 s ago still arrives when it said it would:
    「預計 HH:MM 抵達」 must not slide later by the time the row sat in the cache."""
    observed = datetime(2026, 10, 7, 8, 0, tzinfo=TAIPEI_TZ)
    now = observed + timedelta(seconds=200)

    def _row(stop_name: str, sequence: int, eta: int) -> RouteStopEstimate:
        return RouteStopEstimate(
            stop_name=stop_name,
            sequence=sequence,
            direction=Direction.OUTBOUND,
            status=StopStatus.AVAILABLE,
            eta_seconds=eta,
            arrival_at=observed + timedelta(seconds=eta),
        )

    suffix = _dest_arrival_text([_row("高鐵雲林站", 5, 920)], _row("雲林科技大學", 1, 320), "高鐵雲林站", now)
    assert suffix == "，預計 08:15 抵達高鐵雲林站，車程約 10 分鐘"


def test_render_arrivals_to_destination_all_last_departed_single_conclusion(use_provider):
    """Routes serve the destination but every one has run its last bus.

    The reply must be one closed 末班 conclusion — never the per-route list and
    never the 沒有直達 (no such route) template — so the 4B can't misread
    "last bus gone" as "route doesn't exist". Eval v5 hole #1 (C1/C2/C5, D3, E3/E4/E7/E8).
    """
    use_provider(
        FakeBusProvider(
            route_info={"7700": {"id": "7700", "go_dest": "北港", "back_dest": "雲林科技大學"}},
            route_estimate=[
                {"direction": 0, "stop_sequence": 1, "stop_name": "雲林科技大學", "stop_status": 3, "estimate_seconds": None},
                {"direction": 0, "stop_sequence": 2, "stop_name": "北港", "stop_status": 3, "estimate_seconds": None},
            ],
        )
    )
    result = asyncio.run(departures.render_arrivals_to_destination("北港", "雲林科技大學"))
    assert result == "去北港的公車今天班次都跑完了，末班已經開走囉。"
    assert "沒有直達" not in result
    assert "7700" not in result


def test_render_arrivals_to_destination_no_routes(use_provider):
    """Returns 本站沒有直達 when destination not served."""
    use_provider(
        FakeBusProvider(
            route_info={"201": {"id": "201", "go_dest": "高鐵雲林站", "back_dest": "雲林科技大學"}},
            route_estimate=[
                {"direction": 0, "stop_sequence": 1, "stop_name": "雲林科技大學", "stop_status": 0, "estimate_seconds": 600},
            ],
        )
    )
    result = asyncio.run(departures.render_arrivals_to_destination("台北101", "雲林科技大學"))
    assert result == "本站沒有直達「台北101」的路線。"


def test_render_arrivals_to_destination_no_eta_row(use_provider):
    """Route serves destination but kiosk row missing → 無即時資料, still listed."""
    use_provider(
        FakeBusProvider(
            route_info={"7000D": {"id": "7000D", "go_dest": "西螺", "back_dest": "雲林科技大學"}},
            route_estimate=[
                {"direction": 0, "stop_sequence": 1, "stop_name": "別的站", "stop_status": 0, "estimate_seconds": 300},
                {"direction": 0, "stop_sequence": 2, "stop_name": "西螺", "stop_status": 0, "estimate_seconds": 900},
            ],
        )
    )
    result = asyncio.run(departures.render_arrivals_to_destination("西螺", "雲林科技大學"))
    # 雲林科技大學 not in stop sequence → no downstream match → no hit
    assert result == "本站沒有直達「西螺」的路線。"


def test_render_arrivals_to_destination_no_routes_with_fuzzy_candidate(use_provider):
    """ASR mis-hearing rescue: no exact-match route, but a similarly-spelled stop exists downstream."""
    use_provider(
        FakeBusProvider(
            route_info={"201": {"id": "201", "go_dest": "斗六火車站", "back_dest": "雲林科技大學"}},
            route_estimate=[
                {"direction": 0, "stop_sequence": 1, "stop_name": "雲林科技大學", "stop_status": 0, "estimate_seconds": 0},
                {"direction": 0, "stop_sequence": 2, "stop_name": "斗六火車站", "stop_status": 0, "estimate_seconds": 600},
            ],
        )
    )
    result = asyncio.run(departures.render_arrivals_to_destination("斗溜火車站", "雲林科技大學"))
    # Auto-resolve: renderer re-queries the top phonetic candidate itself and
    # returns its real ETA behind a confirmation prefix (no fabricated time).
    assert "最接近的是「斗六火車站」" in result
    assert "201" in result


def test_render_arrivals_to_destination_direct_match_uses_canonical_name(use_provider):
    """Abbreviated/truncated destination that still substring-matches a real
    stop must report the real stop name, not the rider's raw wording, in the
    末班 collapse sentence. Eval E4 "西螺轉運"→西螺轉運站, E8 "古坑鄉公"→古坑鄉公所.
    """
    use_provider(
        FakeBusProvider(
            route_info={"7000D": {"id": "7000D", "go_dest": "西螺轉運站", "back_dest": "雲林科技大學"}},
            route_estimate=[
                {"direction": 0, "stop_sequence": 1, "stop_name": "雲林科技大學", "stop_status": 3, "estimate_seconds": None},
                {"direction": 0, "stop_sequence": 2, "stop_name": "西螺轉運站", "stop_status": 3, "estimate_seconds": None},
            ],
        )
    )
    result = asyncio.run(departures.render_arrivals_to_destination("西螺轉運", "雲林科技大學"))
    assert result == "去西螺轉運站的公車今天班次都跑完了，末班已經開走囉。"


def test_render_arrivals_to_destination_rejects_reverse_substring_match(use_provider):
    """A short, unrelated real stop must not swallow a longer, more specific
    query merely because it's a prefix of it — that pre-empts the fuzzy-rescue
    path, which correctly ranks the actual target instead. Eval E3: "虎尾科大"
    (mis-hearing of 虎尾科技大學) must not resolve to the unrelated "虎尾" stop
    just because "虎尾" ⊂ "虎尾科大".
    """
    use_provider(
        FakeBusProvider(
            route_info={"7123": {"id": "7123", "go_dest": "虎尾科技大學", "back_dest": "雲林科技大學"}},
            route_estimate=[
                {"direction": 0, "stop_sequence": 1, "stop_name": "雲林科技大學", "stop_status": 3, "estimate_seconds": None},
                {"direction": 0, "stop_sequence": 2, "stop_name": "虎尾", "stop_status": 3, "estimate_seconds": None},
                {"direction": 0, "stop_sequence": 3, "stop_name": "虎尾科技大學", "stop_status": 3, "estimate_seconds": None},
            ],
        )
    )
    result = asyncio.run(departures.render_arrivals_to_destination("虎尾科大", "雲林科技大學"))
    assert "最接近的是「虎尾科技大學」" in result
    assert "去虎尾科技大學的公車今天班次都跑完了" in result
    assert "「虎尾」" not in result


def test_render_arrivals_to_destination_canonical_prefers_more_specific_route(use_provider):
    """Different routes can resolve the same query to differently-specific real
    names sharing a prefix (a shuttle terminating at a landmark vs a local
    route continuing through the plain town stop past it) — the shortest
    (most exact) resolved name wins, not whichever route's async task settles
    first. Eval D3/C2: querying "北港" must report "北港", never "北港朝天宮",
    even when a landmark-only route resolves first.
    """
    use_provider(
        FakeBusProvider(
            route_info={
                "Y02": {"id": "Y02", "go_dest": "北港朝天宮", "back_dest": "雲林科技大學"},
                "7123": {"id": "7123", "go_dest": "北港", "back_dest": "雲林科技大學"},
            },
            route_estimate_by_id={
                "Y02": [
                    {"direction": 0, "stop_sequence": 1, "stop_name": "雲林科技大學", "stop_status": 3, "estimate_seconds": None},
                    {"direction": 0, "stop_sequence": 2, "stop_name": "北港朝天宮", "stop_status": 3, "estimate_seconds": None},
                ],
                "7123": [
                    {"direction": 0, "stop_sequence": 1, "stop_name": "雲林科技大學", "stop_status": 3, "estimate_seconds": None},
                    {"direction": 0, "stop_sequence": 2, "stop_name": "北港", "stop_status": 3, "estimate_seconds": None},
                    {"direction": 0, "stop_sequence": 3, "stop_name": "北港朝天宮", "stop_status": 3, "estimate_seconds": None},
                ],
            },
        )
    )
    result = asyncio.run(departures.render_arrivals_to_destination("北港", "雲林科技大學"))
    assert result == "去北港的公車今天班次都跑完了，末班已經開走囉。"


def _two_stop_route(kiosk: str, dest: str, *, status: int = 0, eta: int | None = 300) -> list[dict]:
    return [
        {"direction": 0, "stop_sequence": 1, "stop_name": kiosk, "stop_status": status, "estimate_seconds": eta},
        {"direction": 0, "stop_sequence": 2, "stop_name": dest, "stop_status": status, "estimate_seconds": None if eta is None else eta + 600},
    ]


def test_render_arrivals_to_destination_fetches_only_matching_routes(use_provider):
    """Which routes reach the destination is read from static route topology;
    live estimates are fetched for those routes only. A busy kiosk (斗六火車站
    has ~30 routes) used to fetch every route's estimate per query, which blew
    through the upstream rate limit (78× HTTP 429 in the 2026-09-25 test).
    """
    estimates = {f"R{i}": _two_stop_route("雲林科技大學", f"別處{i}") for i in range(30)}
    estimates["201"] = _two_stop_route("雲林科技大學", "斗六火車站")
    provider = use_provider(
        FakeBusProvider(
            route_info={name: {"go_dest": rows[-1]["stop_name"]} for name, rows in estimates.items()},
            route_estimate_by_id=estimates,
        )
    )
    result = asyncio.run(departures.render_arrivals_to_destination("斗六火車站", "雲林科技大學"))
    assert "201" in result
    assert provider.route_estimate_calls == ["201"]


def test_render_arrivals_to_destination_miss_costs_no_live_requests(use_provider):
    """A destination no route serves is answered from topology alone."""
    provider = use_provider(
        FakeBusProvider(
            route_info={"201": {"go_dest": "高鐵雲林站"}},
            route_estimate=_two_stop_route("雲林科技大學", "高鐵雲林站"),
        )
    )
    result = asyncio.run(departures.render_arrivals_to_destination("台北101", "雲林科技大學"))
    assert result == "本站沒有直達「台北101」的路線。"
    assert provider.route_estimate_calls == []


def test_render_arrivals_to_destination_rescue_fetches_only_resolved_route(use_provider):
    """ASR rescue resolves the candidate from topology, then fetches just that route."""
    provider = use_provider(
        FakeBusProvider(
            route_info={"201": {"go_dest": "斗六火車站"}, "301": {"go_dest": "高鐵雲林站"}},
            route_estimate_by_id={
                "201": _two_stop_route("雲林科技大學", "斗六火車站"),
                "301": _two_stop_route("雲林科技大學", "高鐵雲林站"),
            },
        )
    )
    result = asyncio.run(departures.render_arrivals_to_destination("斗溜火車站", "雲林科技大學"))
    assert "最接近的是「斗六火車站」" in result
    assert provider.route_estimate_calls == ["201"]


def test_render_arrivals_to_destination_kiosk_name_matches_only_loops(use_provider):
    """Asking for the stop you stand at must not match every route through it
    (2026-09-25 test: 「我欲去斗六火車站」 at 斗六火車站 fetched all ~30 routes).
    Only a loop that comes back here serves it, with a real travel time."""
    provider = use_provider(
        FakeBusProvider(
            route_info={"201": {"go_dest": "雲林科技大學"}, "Y02": {"go_dest": "斗六火車站"}},
            route_estimate_by_id={
                "201": _two_stop_route("斗六火車站", "雲林科技大學"),
                "Y02": [
                    {"direction": 0, "stop_sequence": 1, "stop_name": "斗六火車站", "stop_status": 0, "estimate_seconds": 120},
                    {"direction": 0, "stop_sequence": 2, "stop_name": "高鐵雲林站", "stop_status": 0, "estimate_seconds": 900},
                    {"direction": 0, "stop_sequence": 3, "stop_name": "斗六火車站", "stop_status": 0, "estimate_seconds": 1800},
                ],
            },
        )
    )
    result = asyncio.run(departures.render_arrivals_to_destination("斗六火車站", "斗六火車站"))
    assert provider.route_estimate_calls == ["Y02"]
    assert "車程約 28 分鐘" in result


def test_render_arrivals_to_destination_live_failure_still_lists_route(use_provider):
    """The route is known to serve the destination, so a failed live fetch must
    still name it, collapsed into one "查不到即時" sentence — never 沒有直達,
    which would be a false answer."""
    use_provider(
        FakeBusProvider(
            route_info={"201": {"go_dest": "斗六火車站"}},
            route_estimate=_two_stop_route("雲林科技大學", "斗六火車站"),
            route_estimate_error=RuntimeError("upstream down"),
        )
    )
    result = asyncio.run(departures.render_arrivals_to_destination("斗六火車站", "雲林科技大學"))
    assert result == "去斗六火車站可以搭201，不過現在查不到即時到站時間，請稍後再問一次。"


# ── geo-awareness ────────────────────────────────────────────────────────────


def test_render_stop_on_route_rejects_upstream_destination(use_provider):
    """`check_stop_on_route` is geo-aware: upstream destination → 沒有."""
    use_provider(
        FakeBusProvider(
            route_info={
                "201": {"id": "201", "go_dest": "東邊終點", "back_dest": "西邊終點"},
            },
            route_estimate=[
                # 虎尾 is at seq 1, kiosk at seq 2 — upstream from kiosk.
                {"direction": 0, "stop_sequence": 1, "stop_name": "虎尾", "stop_status": 0, "estimate_seconds": 300},
                {"direction": 0, "stop_sequence": 2, "stop_name": "雲林科技大學", "stop_status": 0, "estimate_seconds": 600},
            ],
        )
    )
    result = asyncio.run(departures.render_stop_on_route("201", "虎尾", "雲林科技大學"))
    assert result.startswith("沒有")


def test_render_stop_on_route_allows_kiosk_itself(use_provider):
    """Asking '有沒有停 <kiosk>' at the kiosk should answer 有 (trivially)."""
    use_provider(
        FakeBusProvider(
            route_info={
                "201": {"id": "201", "go_dest": "東邊終點", "back_dest": "西邊終點"},
            },
            route_estimate=[
                {"direction": 0, "stop_sequence": 1, "stop_name": "雲林科技大學", "stop_status": 0, "estimate_seconds": 0},
                {"direction": 0, "stop_sequence": 2, "stop_name": "斗六", "stop_status": 0, "estimate_seconds": 600},
            ],
        )
    )
    result = asyncio.run(departures.render_stop_on_route("201", "雲林科技大學", "雲林科技大學"))
    assert result.startswith("有")


# ── _is_terminal_direction ────────────────────────────────────────────────────


def test_is_terminal_direction_empty_go_dest_not_circular():
    """Empty go_dest must NOT trigger the circular-route exception.

    Before the fix, _name_matches(stop, "") returned True (empty string is
    a substring of everything), causing is_circular=True and skipping the
    terminal filter for direction=1 even when back_dest matched the kiosk.
    """
    route_info = {"201A": _info("201A", "", "斗六火車站")}
    # Direction 1 ends at the kiosk → should be treated as terminal
    assert _is_terminal_direction("斗六火車站", route_info, "201A", 1) is True


def test_is_terminal_direction_empty_go_dest_direction0_not_filtered():
    """Direction 0 with empty go_dest should NOT be filtered (unknown terminus)."""
    route_info = {"201A": _info("201A", "", "斗六火車站")}
    assert _is_terminal_direction("斗六火車站", route_info, "201A", 0) is False


def test_is_terminal_direction_both_empty_not_filtered():
    """Both termini empty → neither direction filtered (safe fallback)."""
    route_info = {"X": _info("X")}
    assert _is_terminal_direction("斗六火車站", route_info, "X", 0) is False
    assert _is_terminal_direction("斗六火車站", route_info, "X", 1) is False


def test_is_terminal_direction_circular_both_match():
    """Genuine circular route (kiosk matches both termini) → not filtered."""
    route_info = {"Y01": _info("Y01", "斗六火車站", "斗六火車站")}
    assert _is_terminal_direction("斗六火車站", route_info, "Y01", 0) is False
    assert _is_terminal_direction("斗六火車站", route_info, "Y01", 1) is False


def test_snapshot_filters_inbound_when_back_dest_matches_kiosk(use_provider):
    """Route with empty go_dest and back_dest=kiosk: direction=1 filtered, direction=0 shown."""
    use_provider(
        FakeBusProvider(
            route_info={
                "201A": {"id": "201A", "go_dest": "", "back_dest": "斗六火車站"},
            },
            eta_at_stop=[
                {"sub_route_name": "201A", "direction": 0, "stop_status": 0, "estimate_seconds": 420},
                {"sub_route_name": "201A", "direction": 1, "stop_status": 0, "estimate_seconds": 1260},
            ],
        )
    )
    snapshot = asyncio.run(departures.build_departure_snapshot("斗六火車站", updated_at=_updated_at()))
    route_ids = [(r.route, r.go_back) for r in snapshot.routes]
    assert ("201A", 0) in route_ids  # outbound shown
    assert ("201A", 1) not in route_ids  # inbound to kiosk filtered


# ── departures.decision metric ────────────────────────────────────────────────


def test_build_departure_snapshot_records_decision_per_route(use_provider):
    use_provider(
        FakeBusProvider(
            route_info={
                "201": {"id": "201", "go_dest": "雲林科技大學", "back_dest": "高鐵雲林站"},
                "101": {"id": "101", "go_dest": "受天宮", "back_dest": "斗六棒球場"},
            },
            eta_at_stop=[
                {"sub_route_name": "201", "direction": 0, "stop_status": 0, "estimate_seconds": 120},
                {"sub_route_name": "101", "direction": 0, "stop_status": 3, "estimate_seconds": None},
            ],
        )
    )
    with patch("services.departures.snapshot.get_telemetry") as mock_get_telemetry:
        asyncio.run(departures.build_departure_snapshot("雲林科技大學", go_back=0, updated_at=_updated_at()))

    recorded = [call.kwargs["decision"] for call in mock_get_telemetry.return_value.record_departure_decision.call_args_list]
    assert recorded == ["arriving_soon", "last_departed"]


def test_build_departure_snapshot_records_filtered_terminal_direction(use_provider):
    """Auto-detect direction (go_back=None) drops the terminal direction; that drop is counted too."""
    use_provider(
        FakeBusProvider(
            route_info={
                "201A": {"id": "201A", "go_dest": "", "back_dest": "斗六火車站"},
            },
            eta_at_stop=[
                {"sub_route_name": "201A", "direction": 0, "stop_status": 0, "estimate_seconds": 420},
                {"sub_route_name": "201A", "direction": 1, "stop_status": 0, "estimate_seconds": 1260},
            ],
        )
    )
    with patch("services.departures.rows.get_telemetry") as mock_get_telemetry:
        asyncio.run(departures.build_departure_snapshot("斗六火車站", updated_at=_updated_at()))

    mock_get_telemetry.return_value.record_departure_decision.assert_called_once_with(decision="filtered_terminal_direction")


# ── display: what the screen shows beside the spoken answer ──────────────────


def _displayed(coro):
    async def run():
        with collect_display() as sink:
            text = await coro
        return text, sink.display

    return asyncio.run(run())


def test_destination_answer_shows_the_bus_it_speaks_about(use_provider):
    _two_routes_to_station(use_provider)
    _, display = _displayed(departures.render_arrivals_to_destination("斗六火車站", "雲林科技大學"))
    assert display == Display("arrivals", cards=(Card("301", 0, "斗六火車站"),))


def test_follow_up_appends_the_next_bus_and_keeps_the_screen_when_none_left(use_provider):
    _two_routes_to_station(use_provider)
    _, display = _displayed(departures.render_other_arrivals("斗六火車站", ["301"], "雲林科技大學"))
    assert display == Display("arrivals", cards=(Card("201", 0, "斗六火車站"),), append=True)
    _, display = _displayed(departures.render_other_arrivals("斗六火車站", ["301", "201"], "雲林科技大學"))
    assert display == Display("arrivals", append=True)


def test_rescued_answer_marks_the_card_with_what_it_guessed(use_provider):
    use_provider(
        FakeBusProvider(
            route_info={"201": {"id": "201", "go_dest": "斗六火車站", "back_dest": "雲林科技大學"}},
            route_estimate=[
                {"direction": 0, "stop_sequence": 1, "stop_name": "雲林科技大學", "stop_status": 0, "estimate_seconds": 0},
                {"direction": 0, "stop_sequence": 2, "stop_name": "斗六火車站", "stop_status": 0, "estimate_seconds": 600},
            ],
        )
    )
    _, display = _displayed(departures.render_arrivals_to_destination("斗溜火車站", "雲林科技大學"))
    assert display == Display("arrivals", cards=(Card("201", 0, "斗六火車站"),), rescued="斗六火車站")


def test_rescue_that_also_misses_shows_nothing(use_provider):
    use_provider(
        FakeBusProvider(
            route_info={"201": {"id": "201", "go_dest": "高鐵雲林站", "back_dest": "雲林科技大學"}},
            route_estimate=[{"direction": 0, "stop_sequence": 1, "stop_name": "雲林科技大學", "stop_status": 0, "estimate_seconds": 600}],
        )
    )
    text, display = _displayed(departures.render_arrivals("202", "雲林科技大學", 1))
    assert text.startswith("本站沒有路線")
    assert display is None


def test_all_last_departed_points_at_the_routes_instead_of_a_card(use_provider):
    rows = [
        {"direction": 0, "stop_sequence": 1, "stop_name": "雲林科技大學", "stop_status": 3, "estimate_seconds": None},
        {"direction": 0, "stop_sequence": 2, "stop_name": "斗六火車站", "stop_status": 3, "estimate_seconds": None},
    ]
    use_provider(
        FakeBusProvider(
            route_info={"201": {"id": "201", "go_dest": "斗六火車站", "back_dest": "雲林科技大學"}},
            route_estimate=rows,
        )
    )
    _, display = _displayed(departures.render_arrivals_to_destination("斗六火車站", "雲林科技大學"))
    assert display == Display("highlight", routes=("201",))


def test_stop_on_route_shows_the_line_up_to_the_real_stop_name(use_provider):
    use_provider(
        FakeBusProvider(
            route_info={"201": {"id": "201", "go_dest": "斗六火車站", "back_dest": "雲林科技大學"}},
            route_estimate=[
                {"direction": 0, "stop_sequence": 1, "stop_name": "雲林科技大學", "stop_status": 0, "estimate_seconds": 0},
                {"direction": 0, "stop_sequence": 2, "stop_name": "斗六火車站", "stop_status": 0, "estimate_seconds": 600},
            ],
        )
    )
    _, display = _displayed(departures.render_stop_on_route("201", "斗六", "雲林科技大學"))
    assert display == Display("route", cards=(Card("201", 0, "斗六火車站"),))
    _, display = _displayed(departures.render_stop_on_route("201", "台北", "雲林科技大學"))
    assert display is None


def test_routes_here_highlight_but_another_stop_does_not(use_provider):
    use_provider(FakeBusProvider(routes_at_stop=[{"sub_route_name": "201"}, {"sub_route_name": "7126"}]))
    _, display = _displayed(departures.render_routes_at_stop("雲林科技大學", here=True))
    assert display == Display("highlight", routes=("201", "7126"))
    _, display = _displayed(departures.render_routes_at_stop("斗六火車站"))
    assert display is None


def test_publish_outside_a_turn_is_a_no_op():
    publish(Display("highlight", routes=("201",)))


def test_one_turn_merges_lookups_and_cards_outrank_highlights():
    async def run():
        with collect_display() as sink:
            await asyncio.gather(
                asyncio.to_thread(lambda: None),
                _publish_later(Display("arrivals", cards=(Card("201", 0),))),
                _publish_later(Display("arrivals", cards=(Card("7", 1),))),
                _publish_later(Display("highlight", routes=("8",))),
            )
        return sink.display

    assert asyncio.run(run()) == Display("arrivals", cards=(Card("201", 0), Card("7", 1)))


async def _publish_later(display):
    await asyncio.sleep(0)
    publish(display)


def test_route_detail_carries_bus_positions(use_provider):
    use_provider(
        FakeBusProvider(
            route_info={"201": {"id": "201", "go_dest": "斗六火車站", "back_dest": "雲林科技大學"}},
            route_estimate=[
                {"direction": 0, "stop_sequence": 1, "stop_name": "雲林科技大學", "stop_status": 0, "estimate_seconds": 0},
                {"direction": 0, "stop_sequence": 2, "stop_name": "斗六火車站", "stop_status": 0, "estimate_seconds": 600, "car_id": "AAA-1"},
            ],
            bus_positions=[
                BusPosition("201", Direction.OUTBOUND, "AAA-1", 2, "斗六火車站", False),
                BusPosition("201", Direction.INBOUND, "BBB-2", 1, "斗六火車站", True),
            ],
        )
    )
    detail = asyncio.run(departures.build_route_detail("201", "雲林科技大學"))
    assert detail.directions[0].buses == (RouteBus(seq=2, arriving=False, vehicle_id="AAA-1"),)
    # The stop's estimate names its bus, so the screen can tell whose time it is.
    assert [stop.car_id for stop in detail.directions[0].stops] == [None, "AAA-1"]


def test_route_detail_without_positions_still_answers(use_provider):
    use_provider(
        FakeBusProvider(
            route_info={"201": {"id": "201", "go_dest": "斗六火車站", "back_dest": "雲林科技大學"}},
            route_estimate=[{"direction": 0, "stop_sequence": 1, "stop_name": "雲林科技大學", "stop_status": 0, "estimate_seconds": 0}],
            bus_positions_error=RuntimeError("A2 down"),
        )
    )
    detail = asyncio.run(departures.build_route_detail("201", "雲林科技大學"))
    assert detail.directions[0].buses is None
    assert detail.directions[0].stops[0].minutes == 0
