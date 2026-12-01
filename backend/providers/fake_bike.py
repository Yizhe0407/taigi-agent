"""Fixed fake bike stations around 斗六 for local runs without TDX.

Bike and bus share one TDX key, so local testing selects this with
``BIKE_PROVIDER_ORDER=fake`` together with ``BUS_PROVIDER=fake``.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

from providers.bike import BikeProvider, BikeStation

# name, lat, lon, capacity, rentable
_STATIONS = (
    ("斗六火車站(前站)", 23.71180, 120.54080, 40, 12),
    ("斗六火車站(後站)", 23.71240, 120.53890, 30, 3),
    ("太平老街", 23.70990, 120.54330, 20, 0),
    ("斗六市公所", 23.70910, 120.54510, 24, 9),
    ("人文公園", 23.70610, 120.54260, 30, 17),
    ("雲林縣政府", 23.69960, 120.52640, 36, 21),
    ("斗六棒球場", 23.70280, 120.52990, 20, 20),
    ("雲林科技大學", 23.69440, 120.53470, 50, 6),
)


class FakeBikeProvider(BikeProvider):
    def __init__(self, *, clock: Callable[[], datetime] = lambda: datetime.now(UTC)) -> None:
        self._clock = clock

    async def fetch_stations(self) -> tuple[BikeStation, ...]:
        now = self._clock()
        return tuple(
            BikeStation(
                station_uid=f"FAKE{index:03d}",
                station_id=f"{index:03d}",
                name=name,
                latitude=lat,
                longitude=lon,
                bike_capacity=capacity,
                available_rent_bikes=rentable,
                available_return_bikes=capacity - rentable,
                service_status=1,
                update_time=now,
                provider="fake",
            )
            for index, (name, lat, lon, capacity, rentable) in enumerate(_STATIONS, start=1)
        )
