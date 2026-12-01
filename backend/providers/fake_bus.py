"""Timetable-driven fake BusProvider for local runs without TDX.

A free TDX key runs out within minutes of local testing, so ``BUS_PROVIDER=fake``
swaps TDX for this provider.  ``fake_bus_network.json`` holds real Yunlin
routes, stop orders and trip times, built from the local GTFS by
``scripts/build_fake_bus_network.py``.  Each trip leaves its first stop at its
start time and reaches stop *i* ``offsets[i]`` minutes later, on the weekdays
its ``days`` mask allows (Monday first).  ETAs therefore count down in real
time and agree between the stop view and the route view.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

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

_TAIPEI = ZoneInfo("Asia/Taipei")
_DWELL = timedelta(seconds=30)
NETWORK_PATH = Path(__file__).with_name("fake_bus_network.json")


@dataclass(frozen=True, slots=True)
class _Pattern:
    stops: tuple[str, ...]
    offsets: tuple[int, ...]
    trips: tuple[tuple[time, str], ...]  # (start, Monday-first day mask)


@dataclass(frozen=True, slots=True)
class _Next:
    status: StopStatus
    sequence: int | None = None
    arrival_at: datetime | None = None
    vehicle_id: str | None = None

    def eta_seconds(self, now: datetime) -> int | None:
        return None if self.arrival_at is None else round((self.arrival_at - now).total_seconds())


def _pattern(raw: dict[str, Any]) -> _Pattern:
    return _Pattern(
        stops=tuple(raw["stops"]),
        offsets=tuple(raw["offsets"]),
        trips=tuple((time.fromisoformat(start), days) for start, days in raw["trips"]),
    )


class FakeBusProvider(BusProvider):
    def __init__(
        self,
        network: dict[str, Any] | Path = NETWORK_PATH,
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(_TAIPEI),
    ) -> None:
        data = network if isinstance(network, dict) else json.loads(network.read_text(encoding="utf-8"))
        self._routes: dict[str, dict[Direction, tuple[_Pattern, ...]]] = {
            route["name"]: {Direction(d["direction"]): tuple(_pattern(p) for p in d["patterns"]) for d in route["directions"]} for route in data["routes"]
        }
        self._clock = clock

    def _next(self, route: str, patterns: tuple[_Pattern, ...], stop_name: str, now: datetime) -> _Next:
        local = now.astimezone(_TAIPEI)
        weekday = local.weekday()
        first_start: datetime | None = None
        best: tuple[datetime, int, time] | None = None
        for pattern in patterns:
            if stop_name not in pattern.stops:
                continue
            index = pattern.stops.index(stop_name)
            for start, days in pattern.trips:
                if days[weekday] != "1":
                    continue
                departure = datetime.combine(local.date(), start, _TAIPEI)
                first_start = departure if first_start is None else min(first_start, departure)
                arrival = departure + timedelta(minutes=pattern.offsets[index])
                if arrival >= now and (best is None or arrival < best[0]):
                    best = (arrival, index, start)
        if first_start is None:
            return _Next(StopStatus.NOT_OPERATING)
        if now < first_start:
            return _Next(StopStatus.NOT_DEPARTED)
        if best is None:
            return _Next(StopStatus.LAST_DEPARTED)
        arrival, index, start = best
        return _Next(StopStatus.AVAILABLE, index + 1, arrival, f"FAKE-{route}-{start:%H%M}")

    def _legs_at(self, stop_name: str) -> list[tuple[str, Direction, tuple[_Pattern, ...]]]:
        """(route, direction, patterns) for every direction that stops at ``stop_name``."""
        return [
            (name, direction, patterns)
            for name, directions in self._routes.items()
            for direction, patterns in directions.items()
            if any(stop_name in p.stops for p in patterns)
        ]

    @staticmethod
    def _main_stops(patterns: tuple[_Pattern, ...]) -> tuple[str, ...]:
        return max((p.stops for p in patterns), key=len, default=())

    async def fetch_routes_at_stop(self, stop_name: str) -> list[RouteAtStop]:
        seen: dict[str, Direction] = {}
        for name, direction, _ in self._legs_at(stop_name):
            seen.setdefault(name, direction)
        return [RouteAtStop(route_name=name, direction=direction) for name, direction in seen.items()]

    async def fetch_eta_at_stop(self, stop_name: str) -> list[StopArrival]:
        now = self._clock()
        rows: list[StopArrival] = []
        for name, direction, patterns in self._legs_at(stop_name):
            nxt = self._next(name, patterns, stop_name, now)
            rows.append(
                StopArrival(
                    route_name=name,
                    direction=direction,
                    status=nxt.status,
                    eta_seconds=nxt.eta_seconds(now),
                    sequence=nxt.sequence,
                    vehicle_id=nxt.vehicle_id,
                    arrival_at=nxt.arrival_at,
                )
            )
        return rows

    async def fetch_route_estimate(self, route_name: str) -> list[RouteStopEstimate]:
        directions = self._routes.get(route_name)
        if directions is None:
            return []
        now = self._clock()
        rows: list[RouteStopEstimate] = []
        for direction, patterns in directions.items():
            for index, stop_name in enumerate(self._main_stops(patterns)):
                nxt = self._next(route_name, patterns, stop_name, now)
                rows.append(
                    RouteStopEstimate(
                        stop_name=stop_name,
                        sequence=index + 1,
                        direction=direction,
                        status=nxt.status,
                        eta_seconds=nxt.eta_seconds(now),
                        vehicle_id=nxt.vehicle_id,
                        route_name=route_name,
                        arrival_at=nxt.arrival_at,
                    )
                )
        return rows

    async def load_route_info(self, stop_name: str) -> dict[str, RouteInfo]:
        infos: dict[str, RouteInfo] = {}
        for name in dict.fromkeys(name for name, _, _ in self._legs_at(stop_name)):
            directions = self._routes[name]
            outbound = self._main_stops(directions.get(Direction.OUTBOUND, ()))
            inbound = self._main_stops(directions.get(Direction.INBOUND, ()))
            infos[name] = RouteInfo(
                route_name=name,
                outbound_destination=outbound[-1] if outbound else "",
                inbound_destination=inbound[-1] if inbound else "",
                outbound_stops=outbound,
                inbound_stops=inbound,
            )
        return infos

    async def fetch_bus_positions(self, route_name: str) -> list[BusPosition]:
        directions = self._routes.get(route_name)
        if directions is None:
            return []
        now = self._clock()
        local = now.astimezone(_TAIPEI)
        positions: list[BusPosition] = []
        for direction, patterns in directions.items():
            main = self._main_stops(patterns)
            for pattern in patterns:
                for start, days in pattern.trips:
                    if days[local.weekday()] != "1":
                        continue
                    departure = datetime.combine(local.date(), start, _TAIPEI)
                    if not departure <= now <= departure + timedelta(minutes=pattern.offsets[-1]):
                        continue
                    index = max(i for i, offset in enumerate(pattern.offsets) if departure + timedelta(minutes=offset) <= now)
                    stop_name = pattern.stops[index]
                    if stop_name not in main:
                        continue
                    positions.append(
                        BusPosition(
                            route_name=route_name,
                            direction=direction,
                            vehicle_id=f"FAKE-{route_name}-{start:%H%M}",
                            sequence=main.index(stop_name) + 1,
                            stop_name=stop_name,
                            arriving=now - (departure + timedelta(minutes=pattern.offsets[index])) < _DWELL,
                            seen_at=now,
                        )
                    )
        return positions
