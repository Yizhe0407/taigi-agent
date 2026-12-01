import asyncio

from providers.fake_bike import FakeBikeProvider
from services import bike_provider


def test_stations_are_consistent():
    stations = asyncio.run(FakeBikeProvider().fetch_stations())
    assert stations
    assert len({s.station_uid for s in stations}) == len(stations)
    for s in stations:
        assert s.provider == "fake"
        assert (s.available_rent_bikes or 0) + (s.available_return_bikes or 0) == s.bike_capacity


def test_bike_provider_order_selects_fake():
    with bike_provider.provider_override(bike_provider.configure_providers(["fake"])) as provider:
        assert isinstance(provider, FakeBikeProvider)
