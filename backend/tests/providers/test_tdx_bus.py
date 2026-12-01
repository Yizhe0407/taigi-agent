"""Tests for the TdxBusProvider.

Covers token caching, response normalisation, route-info construction,
estimate caching, and the UID-based ETA path.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta

import pytest

from providers import tdx_bus
from providers.bus import Direction, RouteInfo, StopArrival, StopStatus
from providers.tdx_bus import TdxBusProvider
from providers.tdx_rate_limit import RateLimit, TdxRateLimiter
from services.departures.classification import _classify_stop
from services.departures.normalize import TAIPEI_TZ


def _limiter(sleeps: list[float] | None = None, now: list[float] | None = None) -> TdxRateLimiter:
    """An effectively unlimited limiter whose waits are recorded and advance a fake clock."""
    clock = now if now is not None else [0.0]

    async def fake_sleep(seconds: float) -> None:
        if sleeps is not None:
            sleeps.append(seconds)
        clock[0] += seconds

    return TdxRateLimiter(RateLimit(requests=1000, per_seconds=1.0), clock=lambda: clock[0], sleep=fake_sleep)


class _FakeResp:
    def __init__(self, payload, status_code: int = 200):
        self._payload = payload
        self.status_code = status_code
        self.headers: dict = {}

    def raise_for_status(self):
        if self.status_code >= 400:
            import httpx

            raise httpx.HTTPStatusError(str(self.status_code), request=None, response=self)

    def json(self):
        return self._payload


def _patch_http(monkeypatch, token_resp: dict, api_resp):
    class FakeClient:
        async def post(self, url, **kwargs):
            return _FakeResp(token_resp)

        async def get(self, url, **kwargs):
            payload = api_resp() if callable(api_resp) else api_resp
            return _FakeResp(payload)

    monkeypatch.setattr(tdx_bus, "get_http_client", lambda: FakeClient())


_TOKEN = {"access_token": "fake-token", "expires_in": 3600}

_STOP_OF_ROUTE = [
    {
        "SubRouteName": {"Zh_tw": "201"},
        "Direction": 0,
        "Stops": [
            {"StopUID": "YUN-A", "StopSequence": 1, "StopName": {"Zh_tw": "高鐵雲林站"}},
            {"StopUID": "YUN-B", "StopSequence": 2, "StopName": {"Zh_tw": "雲林科技大學"}},
        ],
    },
    {
        "SubRouteName": {"Zh_tw": "201"},
        "Direction": 1,
        "Stops": [
            {"StopUID": "YUN-C", "StopSequence": 1, "StopName": {"Zh_tw": "雲林科技大學"}},
            {"StopUID": "YUN-D", "StopSequence": 2, "StopName": {"Zh_tw": "高鐵雲林站"}},
        ],
    },
]

_ETA_ROWS = [
    {"SubRouteName": {"Zh_tw": "201"}, "Direction": 0, "StopStatus": 0, "EstimateTime": 300},
    {"SubRouteName": {"Zh_tw": "201"}, "Direction": 1, "StopStatus": 1, "EstimateTime": None},
]

# Circular route: kiosk (斗六火車站) is both seq=1 (departure) and seq=10 (arrival).
_CIRCULAR_STOP_OF_ROUTE = [
    {
        "SubRouteName": {"Zh_tw": "Y02"},
        "Direction": 0,
        "Stops": [
            {"StopUID": "YUN-Y02-1", "StopSequence": 1, "StopName": {"Zh_tw": "斗六火車站"}},
            {"StopUID": "YUN-Y02-5", "StopSequence": 5, "StopName": {"Zh_tw": "高鐵雲林站"}},
            {"StopUID": "YUN-Y02-10", "StopSequence": 10, "StopName": {"Zh_tw": "斗六火車站"}},
        ],
    },
]


def test_load_route_info_builds_terminals(monkeypatch):
    _patch_http(monkeypatch, _TOKEN, _STOP_OF_ROUTE)
    provider = TdxBusProvider("id", "secret")
    info = asyncio.run(provider.load_route_info("雲林科技大學"))
    assert info["201"] == RouteInfo(
        "201",
        "雲林科技大學",
        "高鐵雲林站",
        outbound_stops=("高鐵雲林站", "雲林科技大學"),
        inbound_stops=("雲林科技大學", "高鐵雲林站"),
    )


def test_load_route_info_collects_boarding_uids(monkeypatch):
    """After load_route_info, boarding UIDs for the kiosk stop are cached."""
    _patch_http(monkeypatch, _TOKEN, _STOP_OF_ROUTE)
    provider = TdxBusProvider("id", "secret")
    asyncio.run(provider.load_route_info("雲林科技大學"))
    uids = provider._kiosk_uids.get("雲林科技大學")
    # 雲林科技大學 is seq=2 dir=0 (UID=YUN-B) and seq=1 dir=1 (UID=YUN-C)
    assert uids == {"YUN-B", "YUN-C"}


def test_load_route_info_circular_route_captures_first_occurrence(monkeypatch):
    """For a circular route, only the first (seq=1) StopUID is collected, not seq=10."""
    _patch_http(monkeypatch, _TOKEN, _CIRCULAR_STOP_OF_ROUTE)
    provider = TdxBusProvider("id", "secret")
    asyncio.run(provider.load_route_info("斗六火車站"))
    uids = provider._kiosk_uids.get("斗六火車站")
    assert "YUN-Y02-1" in uids, "seq=1 UID should be collected (boarding point)"
    assert "YUN-Y02-10" not in uids, "seq=10 UID must NOT be collected (arrival point)"


def test_fetch_eta_at_stop_uses_uid_filter_when_cached(monkeypatch):
    """When boarding UIDs are cached, fetch_eta_at_stop queries by StopUID."""
    get_params = []

    class TrackingClient:
        async def post(self, url, **kwargs):
            return _FakeResp(_TOKEN)

        async def get(self, url, **kwargs):
            get_params.append(kwargs.get("params", {}))
            return _FakeResp(_ETA_ROWS)

    monkeypatch.setattr(tdx_bus, "get_http_client", lambda: TrackingClient())
    provider = TdxBusProvider("id", "secret")
    # Pre-populate UIDs so the UID path is taken (skip cold-start fallback)
    provider._kiosk_uids["斗六火車站"] = {"YUN-Y02-1", "YUN-Y02-5"}

    asyncio.run(provider.fetch_eta_at_stop("斗六火車站"))

    # Both City and InterCity requests should use StopUID in their filter
    assert all("StopUID" in p.get("$filter", "") for p in get_params)
    assert all("StopName" not in p.get("$filter", "") for p in get_params)


def test_fetch_eta_at_stop_fallback_deduplicates_circular(monkeypatch):
    """Cold-start fallback: name query + min-sequence dedup handles circular routes."""
    circular_eta = [
        {"SubRouteName": {"Zh_tw": "Y02"}, "Direction": 0, "StopStatus": 3, "EstimateTime": None, "StopSequence": 1},
        {"SubRouteName": {"Zh_tw": "Y02"}, "Direction": 0, "StopStatus": 0, "EstimateTime": 27000, "StopSequence": 10},
    ]

    class FixedClient:
        async def post(self, url, **kwargs):
            return _FakeResp(_TOKEN)

        async def get(self, url, **kwargs):
            return _FakeResp(circular_eta if "City" in url else [])

    monkeypatch.setattr(tdx_bus, "get_http_client", lambda: FixedClient())
    provider = TdxBusProvider("id", "secret")
    # No UIDs cached → fallback path
    rows = asyncio.run(provider.fetch_eta_at_stop("斗六火車站"))

    y02 = [r for r in rows if r.route_name == "Y02"]
    assert len(y02) == 1
    assert y02[0].status is StopStatus.LAST_DEPARTED
    assert y02[0].sequence == 1


def test_load_route_info_caches_per_stop(monkeypatch):
    calls = []

    class CountingClient:
        async def post(self, url, **kwargs):
            return _FakeResp(_TOKEN)

        async def get(self, url, **kwargs):
            calls.append(url)
            return _FakeResp(_STOP_OF_ROUTE)

    monkeypatch.setattr(tdx_bus, "get_http_client", lambda: CountingClient())
    provider = TdxBusProvider("id", "secret")
    asyncio.run(provider.load_route_info("雲林科技大學"))
    asyncio.run(provider.load_route_info("雲林科技大學"))  # cache hit
    assert len(calls) == 2  # City + InterCity on first fetch only


def test_load_route_info_refetches_after_ttl(monkeypatch):
    calls = []

    class CountingClient:
        async def post(self, url, **kwargs):
            return _FakeResp(_TOKEN)

        async def get(self, url, **kwargs):
            calls.append(url)
            return _FakeResp(_STOP_OF_ROUTE)

    monkeypatch.setattr(tdx_bus, "get_http_client", lambda: CountingClient())
    fake_now = [1000.0]
    provider = TdxBusProvider("id", "secret", route_info_ttl_seconds=60.0, clock=lambda: fake_now[0])
    asyncio.run(provider.load_route_info("雲林科技大學"))
    assert len(calls) == 2
    fake_now[0] += 30
    asyncio.run(provider.load_route_info("雲林科技大學"))
    assert len(calls) == 2
    fake_now[0] += 60
    asyncio.run(provider.load_route_info("雲林科技大學"))
    assert len(calls) == 4


def test_fetch_eta_at_stop_normalises_fields(monkeypatch):
    _patch_http(monkeypatch, _TOKEN, _ETA_ROWS)
    provider = TdxBusProvider("id", "secret")
    rows = asyncio.run(provider.fetch_eta_at_stop("雲林科技大學"))
    # No UIDs cached → fallback; City + InterCity both return same 2 rows → dedup → 2 unique rows
    assert len(rows) == 2
    r = next(r for r in rows if r.direction is Direction.OUTBOUND)
    assert r.route_name == "201"
    assert r.status is StopStatus.AVAILABLE
    assert r.eta_seconds == 300


def test_fetch_eta_at_stop_caches_within_ttl(monkeypatch):
    """fetch_eta_at_stop should not re-fetch TDX within the ETA TTL window."""
    calls = []

    class CountingClient:
        async def post(self, url, **kwargs):
            return _FakeResp(_TOKEN)

        async def get(self, url, **kwargs):
            calls.append(url)
            return _FakeResp(_ETA_ROWS)

    monkeypatch.setattr(tdx_bus, "get_http_client", lambda: CountingClient())
    fake_now = [0.0]
    provider = TdxBusProvider("id", "secret", eta_ttl_seconds=30.0, clock=lambda: fake_now[0])
    asyncio.run(provider.fetch_eta_at_stop("雲林科技大學"))
    first_calls = len(calls)
    fake_now[0] += 15
    asyncio.run(provider.fetch_eta_at_stop("雲林科技大學"))
    assert len(calls) == first_calls  # cache hit, no new requests


def test_fetch_eta_at_stop_refetches_after_ttl(monkeypatch):
    calls = []

    class CountingClient:
        async def post(self, url, **kwargs):
            return _FakeResp(_TOKEN)

        async def get(self, url, **kwargs):
            calls.append(url)
            return _FakeResp(_ETA_ROWS)

    monkeypatch.setattr(tdx_bus, "get_http_client", lambda: CountingClient())
    fake_now = [0.0]
    provider = TdxBusProvider("id", "secret", eta_ttl_seconds=30.0, clock=lambda: fake_now[0])
    asyncio.run(provider.fetch_eta_at_stop("雲林科技大學"))
    first_calls = len(calls)
    fake_now[0] += 31
    asyncio.run(provider.fetch_eta_at_stop("雲林科技大學"))
    assert len(calls) > first_calls  # cache expired, re-fetched


def test_fetch_route_estimate_caches_within_ttl(monkeypatch):
    calls = []

    class CountingClient:
        async def post(self, url, **kwargs):
            return _FakeResp(_TOKEN)

        async def get(self, url, **kwargs):
            calls.append(url)
            return _FakeResp(_ETA_ROWS)

    monkeypatch.setattr(tdx_bus, "get_http_client", lambda: CountingClient())
    fake_now = [0.0]
    provider = TdxBusProvider("id", "secret", route_estimate_ttl_seconds=10.0, clock=lambda: fake_now[0])
    asyncio.run(provider.fetch_route_estimate("201"))
    fetch1 = len(calls)
    fake_now[0] += 5
    asyncio.run(provider.fetch_route_estimate("201"))
    assert len(calls) == fetch1


def test_fetch_route_estimate_refetches_after_ttl(monkeypatch):
    calls = []

    class CountingClient:
        async def post(self, url, **kwargs):
            return _FakeResp(_TOKEN)

        async def get(self, url, **kwargs):
            calls.append(url)
            return _FakeResp(_ETA_ROWS)

    monkeypatch.setattr(tdx_bus, "get_http_client", lambda: CountingClient())
    fake_now = [0.0]
    provider = TdxBusProvider("id", "secret", route_estimate_ttl_seconds=10.0, clock=lambda: fake_now[0])
    asyncio.run(provider.fetch_route_estimate("201"))
    fetch1 = len(calls)
    fake_now[0] += 11
    asyncio.run(provider.fetch_route_estimate("201"))
    assert len(calls) > fetch1


def test_fetch_route_estimate_cache_is_lru_bounded(monkeypatch):
    _patch_http(monkeypatch, _TOKEN, [])
    provider = TdxBusProvider("id", "secret")

    async def fill_cache() -> None:
        for route_number in range(257):
            await provider.fetch_route_estimate(str(1000 + route_number))

    asyncio.run(fill_cache())

    assert len(provider._route_estimate_cache) == 256
    assert "1000" not in provider._route_estimate_cache
    assert "1256" in provider._route_estimate_cache


def test_token_is_cached(monkeypatch):
    post_calls = []

    class CountingClient:
        async def post(self, url, **kwargs):
            post_calls.append(url)
            return _FakeResp(_TOKEN)

        async def get(self, url, **kwargs):
            return _FakeResp([])

    monkeypatch.setattr(tdx_bus, "get_http_client", lambda: CountingClient())
    provider = TdxBusProvider("id", "secret")
    asyncio.run(provider.fetch_eta_at_stop("A"))
    asyncio.run(provider.fetch_eta_at_stop("B"))
    assert len(post_calls) == 1


def test_fetch_routes_at_stop_deduplicates(monkeypatch):
    _patch_http(monkeypatch, _TOKEN, _STOP_OF_ROUTE)
    provider = TdxBusProvider("id", "secret")
    routes = asyncio.run(provider.fetch_routes_at_stop("雲林科技大學"))
    names = [r.route_name for r in routes]
    assert names.count("201") == 1


def test_fetch_routes_at_stop_shares_cache_with_load_route_info(monkeypatch):
    """Both methods read the same StopOfRoute snapshot: one upstream fetch serves both."""
    calls = []

    class CountingClient:
        async def post(self, url, **kwargs):
            return _FakeResp(_TOKEN)

        async def get(self, url, **kwargs):
            calls.append(url)
            return _FakeResp(_STOP_OF_ROUTE)

    monkeypatch.setattr(tdx_bus, "get_http_client", lambda: CountingClient())
    provider = TdxBusProvider("id", "secret")
    asyncio.run(provider.load_route_info("雲林科技大學"))
    routes = asyncio.run(provider.fetch_routes_at_stop("雲林科技大學"))
    asyncio.run(provider.fetch_routes_at_stop("雲林科技大學"))
    assert [r.route_name for r in routes] == ["201"]
    assert len(calls) == 2  # City + InterCity StopOfRoute, fetched once


def test_fetch_routes_at_stop_refetches_after_ttl(monkeypatch):
    calls = []

    class CountingClient:
        async def post(self, url, **kwargs):
            return _FakeResp(_TOKEN)

        async def get(self, url, **kwargs):
            calls.append(url)
            return _FakeResp(_STOP_OF_ROUTE)

    monkeypatch.setattr(tdx_bus, "get_http_client", lambda: CountingClient())
    fake_now = [0.0]
    provider = TdxBusProvider("id", "secret", route_info_ttl_seconds=60.0, clock=lambda: fake_now[0])
    asyncio.run(provider.fetch_routes_at_stop("雲林科技大學"))
    fake_now[0] += 30
    asyncio.run(provider.fetch_routes_at_stop("雲林科技大學"))
    assert len(calls) == 2
    fake_now[0] += 60
    asyncio.run(provider.fetch_routes_at_stop("雲林科技大學"))
    assert len(calls) == 4


def test_fetch_route_estimate_city_uses_single_endpoint(monkeypatch):
    calls = []

    class CountingClient:
        async def post(self, url, **kwargs):
            return _FakeResp(_TOKEN)

        async def get(self, url, **kwargs):
            calls.append(url)
            return _FakeResp(_ETA_ROWS)

    monkeypatch.setattr(tdx_bus, "get_http_client", lambda: CountingClient())
    provider = TdxBusProvider("id", "secret")
    asyncio.run(provider.fetch_route_estimate("201"))
    assert len(calls) == 1
    assert "City" in calls[0]


def test_fetch_route_estimate_intercity_uses_single_endpoint(monkeypatch):
    calls = []

    class CountingClient:
        async def post(self, url, **kwargs):
            return _FakeResp(_TOKEN)

        async def get(self, url, **kwargs):
            calls.append(url)
            return _FakeResp(_ETA_ROWS)

    monkeypatch.setattr(tdx_bus, "get_http_client", lambda: CountingClient())
    provider = TdxBusProvider("id", "secret")
    asyncio.run(provider.fetch_route_estimate("7123A"))
    assert len(calls) == 1
    assert "InterCity" in calls[0]


def test_fetch_eta_at_stop_degrades_when_one_endpoint_fails(monkeypatch):
    import httpx

    class PartialClient:
        async def post(self, url, **kwargs):
            return _FakeResp(_TOKEN)

        async def get(self, url, **kwargs):
            if "InterCity" in url:
                raise httpx.HTTPStatusError("429", request=None, response=None)
            return _FakeResp(_ETA_ROWS)

    monkeypatch.setattr(tdx_bus, "get_http_client", lambda: PartialClient())
    provider = TdxBusProvider("id", "secret")
    rows = asyncio.run(provider.fetch_eta_at_stop("雲林科技大學"))
    assert len(rows) == 2


def test_fetch_eta_at_stop_raises_when_both_endpoints_fail(monkeypatch):
    import httpx

    class FailingClient:
        async def post(self, url, **kwargs):
            return _FakeResp(_TOKEN)

        async def get(self, url, **kwargs):
            raise httpx.HTTPStatusError("429", request=None, response=None)

    monkeypatch.setattr(tdx_bus, "get_http_client", lambda: FailingClient())
    provider = TdxBusProvider("id", "secret")
    try:
        asyncio.run(provider.fetch_eta_at_stop("雲林科技大學"))
        assert False, "should have raised"
    except Exception as e:
        assert "429" in str(e)


def test_get_retries_on_429_then_succeeds(monkeypatch):
    """A 429 pauses the key for its backoff (1 s without Retry-After); the retry
    waits that out in the limiter, then succeeds."""
    calls = []
    sleeps = []

    class RetryClient:
        async def post(self, url, **kwargs):
            return _FakeResp(_TOKEN)

        async def get(self, url, **kwargs):
            calls.append(url)
            return _FakeResp([], status_code=429) if len(calls) == 1 else _FakeResp(_ETA_ROWS)

    monkeypatch.setattr(tdx_bus, "get_http_client", lambda: RetryClient())
    provider = TdxBusProvider("id", "secret", rate_limiter=_limiter(sleeps))
    rows = asyncio.run(provider._get(f"{tdx_bus._BASE}/x", {}))

    assert sleeps == [1.0]  # 1<<0
    assert len(calls) == 2
    assert rows == _ETA_ROWS


def test_get_raises_after_max_retries(monkeypatch):
    """_get raises after exhausting all retries on persistent 429."""
    import httpx

    class Always429Client:
        async def post(self, url, **kwargs):
            return _FakeResp(_TOKEN)

        async def get(self, url, **kwargs):
            return _FakeResp([], status_code=429)

    monkeypatch.setattr(tdx_bus, "get_http_client", lambda: Always429Client())
    provider = TdxBusProvider("id", "secret", rate_limiter=_limiter())
    provider._kiosk_uids["A"] = {"UID1"}
    try:
        asyncio.run(provider.fetch_eta_at_stop("A"))
        assert False, "should have raised"
    except httpx.HTTPStatusError as e:
        assert "429" in str(e)


def test_fetch_route_estimate_concurrent_miss_calls_upstream_once(monkeypatch):
    """Two concurrent cache misses for the same sub_route_name must only hit TDX once
    (per-key lock mirrors the fetch_eta_at_stop stampede guard)."""
    calls = []

    class SlowClient:
        async def post(self, url, **kwargs):
            return _FakeResp(_TOKEN)

        async def get(self, url, **kwargs):
            calls.append(url)
            await asyncio.sleep(0.05)  # force both callers to be in-flight together
            return _FakeResp(_ETA_ROWS)

    monkeypatch.setattr(tdx_bus, "get_http_client", lambda: SlowClient())
    provider = TdxBusProvider("id", "secret")

    async def run():
        await asyncio.gather(
            provider.fetch_route_estimate("201"),
            provider.fetch_route_estimate("201"),
        )

    asyncio.run(run())
    assert len(calls) == 1


def test_load_route_info_concurrent_miss_calls_upstream_once(monkeypatch):
    """Two concurrent cache misses for the same stop_name must only hit TDX once
    (per-key lock mirrors fetch_eta_at_stop / fetch_route_estimate's stampede guard)."""
    calls = []

    class SlowClient:
        async def post(self, url, **kwargs):
            return _FakeResp(_TOKEN)

        async def get(self, url, **kwargs):
            calls.append(url)
            await asyncio.sleep(0.05)  # force both callers to be in-flight together
            return _FakeResp(_STOP_OF_ROUTE)

    monkeypatch.setattr(tdx_bus, "get_http_client", lambda: SlowClient())
    provider = TdxBusProvider("id", "secret")

    async def run():
        await asyncio.gather(
            provider.load_route_info("雲林科技大學"),
            provider.load_route_info("雲林科技大學"),
        )

    asyncio.run(run())
    assert len(calls) == 2  # City + InterCity StopOfRoute, fetched exactly once


def test_load_route_info_uses_short_ttl_when_stop_of_route_partially_fails(monkeypatch):
    """When one StopOfRoute endpoint fails, the (partial) result is cached with the
    short _ROUTE_INFO_PARTIAL_TTL instead of the full route-info TTL, so it gets
    re-checked soon instead of pinning an incomplete route list for 600s."""
    import httpx

    calls = []

    class PartialClient:
        async def post(self, url, **kwargs):
            return _FakeResp(_TOKEN)

        async def get(self, url, **kwargs):
            calls.append(url)
            if "InterCity" in url:
                raise httpx.HTTPStatusError("500", request=None, response=_FakeResp([], status_code=500))
            return _FakeResp(_STOP_OF_ROUTE)

    monkeypatch.setattr(tdx_bus, "get_http_client", lambda: PartialClient())
    fake_now = [0.0]
    provider = TdxBusProvider("id", "secret", route_info_ttl_seconds=600.0, clock=lambda: fake_now[0])

    asyncio.run(provider.load_route_info("雲林科技大學"))
    first_call_count = len(calls)
    assert provider._stop_routes_by_stop["雲林科技大學"][2] is True  # had_failures recorded

    # Within the 60s partial TTL → still served from cache.
    fake_now[0] += 30
    asyncio.run(provider.load_route_info("雲林科技大學"))
    assert len(calls) == first_call_count

    # Past the 60s partial TTL (but well within the 600s full TTL) → re-fetched.
    fake_now[0] += 40
    asyncio.run(provider.load_route_info("雲林科技大學"))
    assert len(calls) > first_call_count


def test_load_route_info_uses_full_ttl_when_stop_of_route_succeeds(monkeypatch):
    """Sanity check: a clean (no-failure) fetch keeps the full TTL, not the partial one."""
    calls = []

    class CountingClient:
        async def post(self, url, **kwargs):
            return _FakeResp(_TOKEN)

        async def get(self, url, **kwargs):
            calls.append(url)
            return _FakeResp(_STOP_OF_ROUTE)

    monkeypatch.setattr(tdx_bus, "get_http_client", lambda: CountingClient())
    fake_now = [0.0]
    provider = TdxBusProvider("id", "secret", route_info_ttl_seconds=600.0, clock=lambda: fake_now[0])

    asyncio.run(provider.load_route_info("雲林科技大學"))
    assert provider._stop_routes_by_stop["雲林科技大學"][2] is False
    first_call_count = len(calls)

    fake_now[0] += 70  # past the 60s partial TTL but this fetch had no failures
    asyncio.run(provider.load_route_info("雲林科技大學"))
    assert len(calls) == first_call_count


def test_fetch_eta_at_stop_returns_stale_on_error(monkeypatch):
    """When TDX fails but stale cache exists, return stale data instead of raising."""

    class Always429Client:
        async def post(self, url, **kwargs):
            return _FakeResp(_TOKEN)

        async def get(self, url, **kwargs):
            return _FakeResp([], status_code=429)

    monkeypatch.setattr(tdx_bus, "get_http_client", lambda: Always429Client())
    fake_now = [0.0]
    provider = TdxBusProvider("id", "secret", eta_ttl_seconds=30.0, clock=lambda: fake_now[0], rate_limiter=_limiter())
    provider._kiosk_uids["A"] = {"UID1"}

    # Seed stale cache manually (expired)
    stale_rows = [StopArrival(route_name="201", direction=Direction.OUTBOUND, status=StopStatus.AVAILABLE, eta_seconds=120, sequence=1)]
    provider._eta_cache["A"] = (0.0, stale_rows)
    fake_now[0] = 60.0  # TTL expired

    rows = asyncio.run(provider.fetch_eta_at_stop("A"))
    assert rows == stale_rows  # stale returned, not raised
    # Cache timestamp must NOT be refreshed — bumping it would make an upstream
    # outage's last-good data live forever instead of aging toward the hard cap.
    assert provider._eta_cache["A"][0] == 0.0

    # Past the hard staleness cap (eta_ttl + _MAX_STALE_SECONDS), stop serving
    # stale data and let the upstream error propagate instead.
    fake_now[0] = 30.0 + tdx_bus._MAX_STALE_SECONDS + 1.0
    with pytest.raises(Exception):  # noqa: B017 — any upstream failure, not a specific type
        asyncio.run(provider.fetch_eta_at_stop("A"))


class _OkThen429:
    """Serves `payload` until `fail` is set, then answers every request with 429."""

    def __init__(self, payload: list[dict]) -> None:
        self.payload = payload
        self.fail = False

    async def post(self, url, **kwargs):
        return _FakeResp(_TOKEN)

    async def get(self, url, **kwargs):
        return _FakeResp([], status_code=429) if self.fail else _FakeResp(self.payload)


_T0 = datetime(2026, 10, 7, 8, 0, tzinfo=TAIPEI_TZ)


def _clocked_provider(monkeypatch, client: _OkThen429, now: list[float]) -> TdxBusProvider:
    """A provider whose TTL clock and wall clock both read `now` (seconds after `_T0`)."""
    monkeypatch.setattr(tdx_bus, "get_http_client", lambda: client)
    return TdxBusProvider(
        "id",
        "secret",
        clock=lambda: now[0],
        wall_clock=lambda: _T0 + timedelta(seconds=now[0]),
        rate_limiter=_limiter(),
    )


def test_stale_eta_counts_down_while_served_from_cache(monkeypatch):
    """Rate-limited, the cache serves a 200 s old row: "約N分鐘後" must have
    shrunk by those 200 s, not be announced as if TDX had just said it."""
    client = _OkThen429([{"SubRouteName": {"Zh_tw": "201"}, "Direction": 0, "StopStatus": 0, "EstimateTime": 600, "UpdateTime": "2026-10-07T08:00:00+08:00"}])
    now = [0.0]
    provider = _clocked_provider(monkeypatch, client, now)

    fresh = asyncio.run(provider.fetch_eta_at_stop("雲林科技大學"))
    assert _classify_stop(fresh[0], _T0).minutes == 10

    now[0] += 200
    client.fail = True
    stale = asyncio.run(provider.fetch_eta_at_stop("雲林科技大學"))
    assert stale == fresh  # served from cache, not refetched
    assert _classify_stop(stale[0], _T0 + timedelta(seconds=200)).minutes == 6


def test_eta_counts_from_tdx_update_time_not_from_our_read(monkeypatch):
    """EstimateTime is relative to TDX's UpdateTime: a row TDX updated 60 s
    before we read it is already a minute old."""
    client = _OkThen429([{"SubRouteName": {"Zh_tw": "201"}, "Direction": 0, "StopStatus": 0, "EstimateTime": 600, "UpdateTime": "2026-10-07T07:59:00+08:00"}])
    provider = _clocked_provider(monkeypatch, client, [0.0])

    rows = asyncio.run(provider.fetch_eta_at_stop("雲林科技大學"))
    assert rows[0].arrival_at == _T0 + timedelta(seconds=540)


def test_eta_anchors_on_read_time_without_a_usable_update_time(monkeypatch):
    """No UpdateTime, or one ahead of our clock (skew), anchors on when we read the row."""
    client = _OkThen429(
        [
            {"SubRouteName": {"Zh_tw": "201"}, "Direction": 0, "StopStatus": 0, "EstimateTime": 300},
            {"SubRouteName": {"Zh_tw": "301"}, "Direction": 0, "StopStatus": 0, "EstimateTime": 300, "UpdateTime": "2026-10-07T08:05:00+08:00"},
            {"SubRouteName": {"Zh_tw": "401"}, "Direction": 0, "StopStatus": 1, "EstimateTime": None},
        ]
    )
    provider = _clocked_provider(monkeypatch, client, [0.0])

    rows = {row.route_name: row for row in asyncio.run(provider.fetch_eta_at_stop("雲林科技大學"))}
    assert rows["201"].arrival_at == _T0 + timedelta(seconds=300)
    assert rows["301"].arrival_at == _T0 + timedelta(seconds=300)
    assert rows["401"].arrival_at is None


def test_stale_route_estimate_counts_down_while_served_from_cache(monkeypatch):
    """Same countdown for route estimates (route details, destination ETAs)."""
    client = _OkThen429([{"StopName": {"Zh_tw": "A"}, "StopSequence": 1, "Direction": 0, "StopStatus": 0, "EstimateTime": 600}])
    now = [0.0]
    provider = _clocked_provider(monkeypatch, client, now)

    asyncio.run(provider.fetch_route_estimate("201"))
    now[0] += 200
    client.fail = True
    stale = asyncio.run(provider.fetch_route_estimate("201"))
    assert _classify_stop(stale[0], _T0 + timedelta(seconds=200)).minutes == 6


# ── Cache-growth bounds (see providers/ttl_cache.py) ──────────────────────────


def test_stop_routes_locks_do_not_accumulate(monkeypatch):
    """Per-key route-info locks must not leak one entry per stop name ever seen."""
    _patch_http(monkeypatch, _TOKEN, _STOP_OF_ROUTE)
    provider = TdxBusProvider("id", "secret")

    async def load_many() -> None:
        for index in range(200):
            await provider.load_route_info(f"stop-{index}")

    asyncio.run(load_many())
    assert len(provider._stop_routes_locks) == 0


def test_concurrent_load_route_info_coalesces_into_one_fetch(monkeypatch):
    """Concurrent misses on one stop must share a single upstream round trip.

    This is what keeps a burst of requests from turning into a 429 cascade.
    """
    get_calls: list[str] = []
    gate = asyncio.Event()

    class GatedClient:
        async def post(self, url, **kwargs):
            return _FakeResp(_TOKEN)

        async def get(self, url, **kwargs):
            get_calls.append(url)
            await gate.wait()
            return _FakeResp(_STOP_OF_ROUTE)

    monkeypatch.setattr(tdx_bus, "get_http_client", lambda: GatedClient())
    provider = TdxBusProvider("id", "secret")

    async def scenario():
        tasks = [asyncio.create_task(provider.load_route_info("雲林科技大學")) for _ in range(15)]
        # Spin the loop until all 15 are registered on the stop's lock.
        while len(provider._stop_routes_locks) == 0 or provider._stop_routes_locks._entries["雲林科技大學"].users < 15:
            await asyncio.sleep(0)
        gate.set()
        return await asyncio.gather(*tasks)

    results = asyncio.run(scenario())

    # One winner fetches both endpoints (City + InterCity); the other 14 re-check
    # under the lock and hit the freshly filled cache.
    assert len(get_calls) == 2, f"expected a single coalesced fetch, got {len(get_calls)} requests"
    assert all(result == results[0] for result in results)
    assert len(provider._stop_routes_locks) == 0


def _patch_http_echoing_stop_name(monkeypatch):
    """Fake TDX that returns a StopOfRoute payload containing the queried stop.

    `_kiosk_uids` is only populated when the requested stop actually appears in
    the payload, so a fixed fixture would leave it empty and make the eviction
    assertions vacuous.
    """
    import re

    class EchoClient:
        async def post(self, url, **kwargs):
            return _FakeResp(_TOKEN)

        async def get(self, url, **kwargs):
            match = re.search(r"eq '([^']*)'", kwargs.get("params", {}).get("$filter", ""))
            stop_name = match.group(1) if match else "unknown"
            return _FakeResp(
                [
                    {
                        "SubRouteName": {"Zh_tw": "201"},
                        "Direction": 0,
                        "Stops": [
                            {"StopUID": f"UID-{stop_name}", "StopSequence": 1, "StopName": {"Zh_tw": stop_name}},
                            {"StopUID": "UID-END", "StopSequence": 2, "StopName": {"Zh_tw": "終點"}},
                        ],
                    }
                ]
            )

    monkeypatch.setattr(tdx_bus, "get_http_client", lambda: EchoClient())


def test_route_info_cache_evicts_expired_entries(monkeypatch):
    """_stop_routes_by_stop and _kiosk_uids must not grow for the process lifetime."""
    _patch_http_echoing_stop_name(monkeypatch)
    fake_now = [0.0]
    provider = TdxBusProvider("id", "secret", route_info_ttl_seconds=100.0, clock=lambda: fake_now[0])

    async def load_many() -> None:
        for index in range(300):
            await provider.load_route_info(f"stop-{index}")
            fake_now[0] += 200.0  # every entry expires before the next store

    asyncio.run(load_many())

    assert len(provider._stop_routes_by_stop) < 64, f"route_info cache grew to {len(provider._stop_routes_by_stop)}"
    # Removal, not read-time masking.
    assert "stop-0" not in provider._stop_routes_by_stop
    # _kiosk_uids is pruned in lockstep with the entries actually swept.
    assert "stop-0" not in provider._kiosk_uids
    assert len(provider._kiosk_uids) == len(provider._stop_routes_by_stop)


def test_route_info_sweep_keeps_unexpired_entries(monkeypatch):
    """A sweep must never drop a still-live route-info entry (or its UIDs)."""
    _patch_http_echoing_stop_name(monkeypatch)
    fake_now = [0.0]
    provider = TdxBusProvider("id", "secret", route_info_ttl_seconds=10_000.0, clock=lambda: fake_now[0])

    async def load_many() -> None:
        for index in range(100):
            await provider.load_route_info(f"stop-{index}")
            fake_now[0] += 1.0

    asyncio.run(load_many())

    assert len(provider._stop_routes_by_stop) == 100
    assert "stop-0" in provider._stop_routes_by_stop
    assert "stop-0" in provider._kiosk_uids


# ── upstream budget (interactive callers) ─────────────────────────────────────


class _RateLimitedResp(_FakeResp):
    def __init__(self, retry_after: str):
        super().__init__([], status_code=429)
        self.headers = {"Retry-After": retry_after}


def test_429_under_budget_fails_fast_instead_of_sleeping(monkeypatch):
    """A rider-facing call must not sit out a 20-40 s Retry-After."""
    from upstream_deadline import UpstreamBudgetExceeded, upstream_deadline

    sleeps: list[float] = []

    class Limited:
        async def post(self, url, **kwargs):
            return _FakeResp(_TOKEN)

        async def get(self, url, **kwargs):
            return _RateLimitedResp("30")

    monkeypatch.setattr(tdx_bus, "get_http_client", lambda: Limited())
    provider = TdxBusProvider("id", "secret", rate_limiter=_limiter(sleeps))

    async def scenario() -> None:
        with upstream_deadline(3.0):
            await provider._get(f"{tdx_bus._BASE}/x", {})

    with pytest.raises(UpstreamBudgetExceeded):
        asyncio.run(scenario())
    assert sleeps == []


def test_429_without_budget_still_waits_retry_after(monkeypatch):
    """Background refreshes keep the old behaviour: honour Retry-After, then retry."""
    sleeps: list[float] = []
    calls: list[str] = []

    class LimitedOnce:
        async def post(self, url, **kwargs):
            return _FakeResp(_TOKEN)

        async def get(self, url, **kwargs):
            calls.append(url)
            return _RateLimitedResp("30") if len(calls) == 1 else _FakeResp([])

    monkeypatch.setattr(tdx_bus, "get_http_client", lambda: LimitedOnce())
    provider = TdxBusProvider("id", "secret", rate_limiter=_limiter(sleeps))
    assert asyncio.run(provider._get(f"{tdx_bus._BASE}/x", {})) == []
    assert sleeps == [30.0]


def test_request_timeout_is_capped_by_the_budget(monkeypatch):
    from upstream_deadline import upstream_deadline

    timeouts: list[float] = []

    class Recording:
        async def post(self, url, **kwargs):
            return _FakeResp(_TOKEN)

        async def get(self, url, **kwargs):
            timeouts.append(kwargs["timeout"])
            return _FakeResp([])

    monkeypatch.setattr(tdx_bus, "get_http_client", lambda: Recording())
    provider = TdxBusProvider("id", "secret")

    async def scenario() -> None:
        with upstream_deadline(2.0):
            await provider._get(f"{tdx_bus._BASE}/x", {})

    asyncio.run(scenario())
    assert timeouts and timeouts[0] <= 2.0


def test_route_estimate_rate_limited_under_budget_serves_stale(monkeypatch):
    """End to end: the interactive path answers from the last estimate at once."""
    from providers.bus import RouteStopEstimate
    from upstream_deadline import upstream_deadline

    class Limited:
        async def post(self, url, **kwargs):
            return _FakeResp(_TOKEN)

        async def get(self, url, **kwargs):
            return _RateLimitedResp("30")

    now = [1000.0]
    monkeypatch.setattr(tdx_bus, "get_http_client", lambda: Limited())
    provider = TdxBusProvider("id", "secret", clock=lambda: now[0])
    stale = [RouteStopEstimate(stop_name="A", sequence=1, direction=Direction.OUTBOUND, status=StopStatus.AVAILABLE, eta_seconds=120, route_name="201")]
    provider._route_estimate_cache["201"] = (now[0] - 45.0, stale)  # past the 30 s TTL, within stale grace

    async def scenario():
        with upstream_deadline(3.0):
            return await provider.fetch_route_estimate("201")

    assert asyncio.run(scenario()) == stale


def test_failed_route_refresh_keeps_last_complete_snapshot(monkeypatch):
    """Both StopOfRoute endpoints failing must not replace good topology with an
    empty snapshot (which would answer 查詢失敗 for the next minute)."""
    now = [0.0]
    _patch_http(monkeypatch, _TOKEN, _STOP_OF_ROUTE)
    provider = TdxBusProvider("id", "secret", clock=lambda: now[0])
    good = asyncio.run(provider.load_route_info("雲林科技大學"))
    assert "201" in good

    class Down:
        async def post(self, url, **kwargs):
            return _FakeResp(_TOKEN)

        async def get(self, url, **kwargs):
            return _FakeResp([], status_code=503)

    monkeypatch.setattr(tdx_bus, "get_http_client", lambda: Down())
    now[0] += tdx_bus._DEFAULT_ROUTE_INFO_TTL + 1
    assert asyncio.run(provider.load_route_info("雲林科技大學")) == good
    # Re-stamped as partial: retried after the short TTL, not on every call.
    assert provider._stop_routes_by_stop["雲林科技大學"][2] is True


def test_partial_route_refresh_keeps_last_complete_snapshot(monkeypatch):
    now = [0.0]
    _patch_http(monkeypatch, _TOKEN, _STOP_OF_ROUTE)
    provider = TdxBusProvider("id", "secret", clock=lambda: now[0])
    good = asyncio.run(provider.load_route_info("雲林科技大學"))

    class HalfDown:
        async def post(self, url, **kwargs):
            return _FakeResp(_TOKEN)

        async def get(self, url, **kwargs):
            return _FakeResp([], status_code=503) if "InterCity" in url else _FakeResp([])

    monkeypatch.setattr(tdx_bus, "get_http_client", lambda: HalfDown())
    now[0] += tdx_bus._DEFAULT_ROUTE_INFO_TTL + 1
    assert asyncio.run(provider.load_route_info("雲林科技大學")) == good


def test_route_refresh_with_no_snapshot_and_both_endpoints_down_raises(monkeypatch):
    import httpx

    class Down:
        async def post(self, url, **kwargs):
            return _FakeResp(_TOKEN)

        async def get(self, url, **kwargs):
            return _FakeResp([], status_code=503)

    monkeypatch.setattr(tdx_bus, "get_http_client", lambda: Down())
    provider = TdxBusProvider("id", "secret")
    with pytest.raises(httpx.HTTPStatusError):
        asyncio.run(provider.load_route_info("雲林科技大學"))
    assert "雲林科技大學" not in provider._stop_routes_by_stop


def _a2(plate, seq, event, *, gps="2026-12-01T14:58:30+08:00", duty=1, direction=0):
    return {
        "PlateNumb": plate,
        "SubRouteName": {"Zh_tw": "201"},
        "Direction": direction,
        "StopName": {"Zh_tw": f"站{seq}"},
        "StopSequence": seq,
        "A2EventType": event,
        "DutyStatus": duty,
        "GPSTime": gps,
    }


def test_fetch_bus_positions_keeps_latest_row_per_vehicle(monkeypatch):
    calls = []

    class Client:
        async def post(self, url, **kwargs):
            return _FakeResp(_TOKEN)

        async def get(self, url, **kwargs):
            calls.append((url, kwargs["params"]["$filter"]))
            return _FakeResp(
                [
                    _a2("AAA-1", 3, 0, gps="2026-12-01T14:58:00+08:00"),
                    _a2("AAA-1", 4, 1, gps="2026-12-01T14:58:30+08:00"),
                    _a2("-1", 2, 1),
                    _a2("BBB-2", 9, 1, duty=2),
                ]
            )

    monkeypatch.setattr(tdx_bus, "get_http_client", lambda: Client())
    positions = asyncio.run(TdxBusProvider("id", "secret").fetch_bus_positions("201"))

    assert calls == [(f"{tdx_bus._BASE}/RealTimeNearStop/City/YunlinCounty", "SubRouteName/Zh_tw eq '201'")]
    assert [(p.vehicle_id, p.sequence, p.stop_name, p.arriving, p.direction) for p in positions] == [("AAA-1", 4, "站4", True, Direction.OUTBOUND)]


def test_fetch_bus_positions_intercity_endpoint_and_short_cache(monkeypatch):
    calls = []

    class Client:
        async def post(self, url, **kwargs):
            return _FakeResp(_TOKEN)

        async def get(self, url, **kwargs):
            calls.append(url)
            return _FakeResp([])

    monkeypatch.setattr(tdx_bus, "get_http_client", lambda: Client())
    now = [0.0]
    provider = TdxBusProvider("id", "secret", clock=lambda: now[0])
    asyncio.run(provider.fetch_bus_positions("7120"))
    now[0] += 5
    asyncio.run(provider.fetch_bus_positions("7120"))
    assert calls == [f"{tdx_bus._BASE}/RealTimeNearStop/InterCity"]
    now[0] += 6
    asyncio.run(provider.fetch_bus_positions("7120"))
    assert len(calls) == 2


def _timetable_row(route: str, direction: int, trips: dict[int, list[str]]) -> dict:
    """One DailyTimeTable sub-route: `trips` maps stop sequence → that stop's times, one per trip."""
    n = len(next(iter(trips.values())))

    def trip(i: int) -> dict:
        stop_times = [{"StopSequence": seq, "ArrivalTime": times[i], "DepartureTime": times[i]} for seq, times in trips.items()]
        return {"TripID": str(i), "StopTimes": stop_times}

    return {"SubRouteName": {"Zh_tw": route}, "Direction": direction, "Timetables": [trip(i) for i in range(n)]}


class _TimetableClient:
    """ETA endpoints answer `eta`; DailyTimeTable endpoints answer `timetable` (or 500)."""

    def __init__(self, eta: list[dict], timetable: list[dict], *, timetable_fails: bool = False) -> None:
        self.eta = eta
        self.timetable = timetable
        self.timetable_fails = timetable_fails
        self.timetable_urls: list[str] = []

    async def post(self, url, **kwargs):
        return _FakeResp(_TOKEN)

    async def get(self, url, **kwargs):
        if "DailyTimeTable" in url:
            self.timetable_urls.append(url)
            return _FakeResp([], status_code=500) if self.timetable_fails else _FakeResp(self.timetable)
        return _FakeResp(self.eta)


_NOT_DEPARTED = {"SubRouteName": {"Zh_tw": "Y01"}, "Direction": 0, "StopSequence": 2, "StopStatus": 1, "EstimateTime": None}


def test_not_departed_row_gets_the_next_scheduled_arrival_at_its_stop(monkeypatch):
    client = _TimetableClient([_NOT_DEPARTED], [_timetable_row("Y01", 0, {1: ["07:00", "09:00", "10:00"], 2: ["07:04", "09:04", "10:04"]})])
    provider = _clocked_provider(monkeypatch, client, [0.0])  # 08:00 Taipei

    [row] = asyncio.run(provider.fetch_eta_at_stop("雲中街"))

    assert row.scheduled_time == "09:04"
    assert _classify_stop(row, _T0).minutes == 64


def test_timetable_is_fetched_once_per_day_and_shared_by_all_rows(monkeypatch):
    other = {**_NOT_DEPARTED, "Direction": 1}
    client = _TimetableClient(
        [_NOT_DEPARTED, other],
        [_timetable_row("Y01", 0, {2: ["09:04"]}), _timetable_row("Y01", 1, {2: ["11:00"]})],
    )
    now = [0.0]
    provider = _clocked_provider(monkeypatch, client, now)

    rows = asyncio.run(provider.fetch_eta_at_stop("雲中街"))
    now[0] += 120  # past the ETA cache, still inside the timetable's
    asyncio.run(provider.fetch_eta_at_stop("雲中街"))

    assert [r.scheduled_time for r in rows] == ["09:04", "11:00"]
    assert len(client.timetable_urls) == 1


def test_departed_buses_keep_only_their_live_estimate(monkeypatch):
    live = {"SubRouteName": {"Zh_tw": "Y01"}, "Direction": 0, "StopSequence": 2, "StopStatus": 0, "EstimateTime": 300}
    client = _TimetableClient([live], [_timetable_row("Y01", 0, {2: ["09:04"]})])
    provider = _clocked_provider(monkeypatch, client, [0.0])

    [row] = asyncio.run(provider.fetch_eta_at_stop("雲中街"))

    assert row.scheduled_time is None
    assert client.timetable_urls == []


def test_no_timetable_or_no_later_trip_leaves_not_departed_unchanged(monkeypatch):
    client = _TimetableClient([_NOT_DEPARTED], [_timetable_row("Y01", 0, {2: ["06:04", "07:04"]})])  # all before 08:00
    provider = _clocked_provider(monkeypatch, client, [0.0])

    [row] = asyncio.run(provider.fetch_eta_at_stop("雲中街"))

    assert row.status is StopStatus.NOT_DEPARTED
    assert row.scheduled_time is None


def test_timetable_outage_does_not_fail_the_eta(monkeypatch):
    client = _TimetableClient([_NOT_DEPARTED], [], timetable_fails=True)
    provider = _clocked_provider(monkeypatch, client, [0.0])

    [row] = asyncio.run(provider.fetch_eta_at_stop("雲中街"))

    assert row.status is StopStatus.NOT_DEPARTED
    assert row.scheduled_time is None


def test_intercity_timetable_is_filtered_to_its_sub_route(monkeypatch):
    seen: list[dict] = []
    eta = [{"SubRouteName": {"Zh_tw": "7123A"}, "Direction": 0, "StopSequence": 2, "StopStatus": 1, "EstimateTime": None}]

    class Client(_TimetableClient):
        async def get(self, url, **kwargs):
            if "DailyTimeTable/InterCity" in url:
                seen.append(kwargs["params"])
            return await super().get(url, **kwargs)

    client = Client(eta, [_timetable_row("7123A", 0, {2: ["18:32"]})])
    provider = _clocked_provider(monkeypatch, client, [0.0])

    [row] = asyncio.run(provider.fetch_eta_at_stop("台電大樓"))

    assert row.scheduled_time == "18:32"
    assert seen[0]["$filter"] == "SubRouteName/Zh_tw eq '7123A'"


def test_route_estimate_not_departed_rows_get_scheduled_times(monkeypatch):
    eta = [{"SubRouteName": {"Zh_tw": "Y01"}, "StopName": {"Zh_tw": "雲中街"}, "Direction": 0, "StopSequence": 2, "StopStatus": 1}]
    client = _TimetableClient(eta, [_timetable_row("Y01", 0, {2: ["09:04"]})])
    provider = _clocked_provider(monkeypatch, client, [0.0])

    [row] = asyncio.run(provider.fetch_route_estimate("Y01"))

    assert row.scheduled_time == "09:04"
