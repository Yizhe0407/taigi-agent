"""TDX (tdx.transportdata.tw) concrete `BusProvider` implementation.

Covers both YunlinCounty city buses and intercity (公路客運) buses.

## Circular-route correctness

TDX returns one EstimatedTimeOfArrival row per stop *occurrence*.  Circular
routes (e.g., Y02: 斗六火車站 seq=1 → … → 斗六火車站 seq=10) produce two rows
for the same stop name — one for the boarding point (seq=1) and one for the
arriving bus completing the loop (seq=10).

To avoid showing the irrelevant arrival row, the stop's `StopOfRoute` lookup extracts the
StopUID of the *first* occurrence of the kiosk stop in each route direction
(the boarding point) from the `StopOfRoute` payload.  Subsequent calls to
`fetch_eta_at_stop` query TDX using those UIDs instead of the stop name, so
TDX only returns rows for the boarding-point stops.

The UID set is cached alongside the stop's routes.  A name-based fallback with
min-sequence dedup handles the cold-start window where `load_route_info` and
`fetch_eta_at_stop` are first called concurrently.

## Route classification

  Intercity: sub_route_name matches ^7\\d{3} (7000D, 7120, 7123A, …)
  City:      everything else (101, 201, 701, Y01, …)

`fetch_route_estimate` only queries the relevant endpoint to halve request
volume and avoid 429 rate limits.

## Stop routes cache

`load_route_info` and `fetch_routes_at_stop` are two views of the same
`StopOfRoute` payload, so both read one per-stop `_StopRoutes` snapshot
(`_load_stop_routes`) instead of querying TDX separately.

## Internal row schema

  Native TDX payloads are converted to the provider-neutral models in
  ``providers.bus`` before they cross the provider boundary.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import httpx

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
from providers.http import get_http_client
from providers.tdx_auth import TdxTokenClient
from providers.tdx_rate_limit import TdxRateLimiter, tdx_rate_limiter
from providers.ttl_cache import KeyedLocks, TtlCache
from telemetry import get_telemetry
from upstream_deadline import UpstreamBudgetExceeded, remaining_budget

_log = logging.getLogger(__name__)

_BASE = "https://tdx.transportdata.tw/api/basic/v2/Bus"
_CITY = "YunlinCounty"

_DEFAULT_ROUTE_INFO_TTL = 600.0
_ROUTE_INFO_PARTIAL_TTL = 60.0  # short TTL when a StopOfRoute endpoint failed mid-fetch
_DEFAULT_ROUTE_ESTIMATE_TTL = 30.0  # TDX updates ~30 s; 10 s caused 429 rate-limit hits
_MAX_ROUTE_ESTIMATE_CACHE_ENTRIES = 256
# A2 positions move every few seconds; an old one would park the bus at the wrong stop.
_POSITIONS_TTL = 10.0
_POSITIONS_MAX_STALE = 30.0
_MAX_POSITIONS_CACHE_ENTRIES = 64
_MIN_STOP_ROUTES_SWEEP = 32  # don't bother sweeping _stop_routes_by_stop below this size
_DEFAULT_ETA_TTL = 60.0  # outlives two 25 s warmup ticks, so a tick that waits for a rate-limit slot still lands in time
_MAX_RETRIES = 1  # retries on HTTP 429; Retry-After is 20-40 s so 3 retries = 60-120 s blocking
_MAX_UIDS_PER_FILTER = 15  # keeps encoded $filter well under typical gateway URL-length limits
_MAX_STALE_SECONDS = 300.0  # upstream-down grace period; beyond this, stop serving stale data
# Per-request HTTP timeout. Waiting for a rate-limit slot is not bounded here:
# background work queues as long as it takes, and interactive callers are
# bounded by their `upstream_deadline` budget instead.
_REQUEST_TIMEOUT_SECONDS = 10.0

# The day's timetable is fixed; refetching every few hours only picks up operator edits.
_TIMETABLE_TTL = 6 * 3600.0
_TAIPEI = ZoneInfo("Asia/Taipei")

# (sub_route_name, direction, stop_sequence) → that day's scheduled "HH:MM" arrivals, ascending
_Timetable = dict[tuple[str, int, int], tuple[str, ...]]

_INTERCITY_RE = re.compile(r"^7\d{3}")


def _is_intercity(sub_route_name: str) -> bool:
    """True for public highway buses (7000D, 7120, 7123A, …), False for city buses."""
    return bool(_INTERCITY_RE.match(sub_route_name))


def _odata_escape(value: str) -> str:
    """Escape a single-quoted OData string literal (doubles embedded quotes).

    stop_name / route_name ultimately trace back to LLM tool-call arguments;
    an unescaped `'` breaks the `$filter` expression and turns into a 500
    instead of a clean "not found".
    """
    return value.replace("'", "''")


def _zh(field: object) -> str:
    """Extract Zh_tw from a TDX localised name dict {"Zh_tw": ..., "En": ...}."""
    if isinstance(field, dict):
        return str(field.get("Zh_tw") or "").strip()
    return ""


def _safe_list(result: object) -> list[dict]:
    """Validate a gathered endpoint result and degrade malformed data to empty."""
    if isinstance(result, BaseException):
        _log.warning("TDX endpoint error (degraded gracefully): %s", result)
        return []
    if not isinstance(result, list):
        _log.warning("TDX endpoint returned a non-list payload")
        return []
    return [item for item in result if isinstance(item, dict)]


@dataclass(frozen=True)
class _StopRoutes:
    """Everything derived from one stop's `StopOfRoute` payload."""

    route_info: dict[str, RouteInfo]
    routes: tuple[RouteAtStop, ...]
    boarding_uids: frozenset[str]


class TdxBusProvider(BusProvider):
    """HTTP-backed `BusProvider` for tdx.transportdata.tw."""

    def __init__(
        self,
        client_id: str,
        client_secret: str,
        *,
        route_info_ttl_seconds: float | None = _DEFAULT_ROUTE_INFO_TTL,
        route_estimate_ttl_seconds: float | None = _DEFAULT_ROUTE_ESTIMATE_TTL,
        eta_ttl_seconds: float | None = _DEFAULT_ETA_TTL,
        clock: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        rate_limiter: TdxRateLimiter | None = None,
    ) -> None:
        self._client_id = client_id
        self._client_secret = client_secret
        self._route_info_ttl = route_info_ttl_seconds
        self._route_estimate_ttl = route_estimate_ttl_seconds
        self._eta_ttl = eta_ttl_seconds
        self._clock = clock
        self._wall_clock = wall_clock
        # Shared with every other TDX consumer on this key (bike stations, …).
        self._limiter = rate_limiter or tdx_rate_limiter(client_id)
        # Passed as a factory (not called here) so tests that monkeypatch
        # `tdx_bus.get_http_client` before constructing the provider also cover
        # the token client's requests.
        self._token_client = TdxTokenClient(
            client_id,
            client_secret,
            clock=clock,
            timeout=_REQUEST_TIMEOUT_SECONDS,
            http_client_factory=get_http_client,
        )
        # stop_name → (fetched_at, stop_routes, had_failures); had_failures
        # selects _ROUTE_INFO_PARTIAL_TTL so a partial StopOfRoute result gets
        # re-checked soon instead of caching it for the full TTL.
        self._stop_routes_by_stop: dict[str, tuple[float, _StopRoutes, bool]] = {}
        # Per-key lock guarding _load_stop_routes (see KeyedLocks in ttl_cache.py).
        self._stop_routes_locks: KeyedLocks[str] = KeyedLocks()
        # Amortised sweep bookkeeping for _stop_routes_by_stop (see _maybe_sweep_stop_routes).
        self._stop_routes_sweep_threshold = _MIN_STOP_ROUTES_SWEEP
        # stop_name → set of boarding StopUIDs (first occurrence of that stop in each route)
        self._kiosk_uids: dict[str, set[str]] = {}
        # sub_route_name → (fetched_at, rows)
        self._route_estimate_cache: OrderedDict[str, tuple[float, list[RouteStopEstimate]]] = OrderedDict()
        self._route_estimate_ttl_cache: TtlCache[str, list[RouteStopEstimate]] = TtlCache(
            self._route_estimate_cache,
            clock=clock,
            cache_name="TDX route estimate",
            record_hit=lambda hit: get_telemetry().record_cache_lookup(cache="tdx.route_estimate", hit=hit),
        )
        # sub_route_name → (fetched_at, positions)
        self._positions_cache: OrderedDict[str, tuple[float, list[BusPosition]]] = OrderedDict()
        self._positions_ttl_cache: TtlCache[str, list[BusPosition]] = TtlCache(
            self._positions_cache,
            clock=clock,
            cache_name="TDX bus positions",
            record_hit=lambda hit: get_telemetry().record_cache_lookup(cache="tdx.bus_positions", hit=hit),
        )
        # (scope, taipei date) → (fetched_at, timetable); scope is "city" or an intercity sub-route name
        self._timetable_cache: dict[tuple[str, date], tuple[float, _Timetable]] = {}
        self._timetable_ttl_cache: TtlCache[tuple[str, date], _Timetable] = TtlCache(
            self._timetable_cache,
            clock=clock,
            cache_name="TDX daily timetable",
            record_hit=lambda hit: get_telemetry().record_cache_lookup(cache="tdx.timetable", hit=hit),
        )
        # stop_name → (fetched_at, rows)
        self._eta_cache: dict[str, tuple[float, list[StopArrival]]] = {}
        self._eta_ttl_cache: TtlCache[str, list[StopArrival]] = TtlCache(
            self._eta_cache,
            clock=clock,
            cache_name="TDX ETA",
            record_hit=lambda hit: get_telemetry().record_cache_lookup(cache="tdx.eta", hit=hit),
        )

    @staticmethod
    def _retry_after_seconds(resp: object, default: float) -> float:
        """Parse Retry-After as seconds; RFC also allows an HTTP-date, which
        float() can't handle — fall back to `default` instead of raising."""
        raw = resp.headers.get("Retry-After", "")  # type: ignore[attr-defined]
        try:
            return float(raw)
        except ValueError:
            return default

    async def _get(self, url: str, params: dict) -> list[dict]:
        """GET a TDX endpoint through the key's shared rate limiter.

        Every request first takes a slot from `self._limiter`, which is also
        where all waiting happens: for a free slot, and after a 429 for the
        Retry-After pause the 429 put on the whole key. Background callers wait
        it out; interactive callers (`upstream_deadline`) get
        `UpstreamBudgetExceeded` when the wait would overrun their budget, and
        their request timeout is capped to what is left — so the cache layer
        can answer with stale data instead of the rider waiting 20-40 s.
        """
        http = get_http_client()
        attempt = 0
        while True:

            async def _do(token: str, url: str = url, params: dict = params) -> httpx.Response:
                await self._limiter.acquire()
                budget = remaining_budget()
                if budget is not None and budget <= 0:
                    raise UpstreamBudgetExceeded(f"TDX {url.removeprefix(_BASE)}: caller's budget spent")
                return await http.get(
                    url,
                    params={**params, "$format": "JSON"},
                    headers={"Authorization": f"Bearer {token}"},
                    timeout=_REQUEST_TIMEOUT_SECONDS if budget is None else min(_REQUEST_TIMEOUT_SECONDS, budget),
                )

            # Handles the 401 refresh-and-retry dance internally, independent of
            # the 429 retry budget below — a 401 refresh must not consume it.
            resp = await self._token_client.request_with_retry(_do)
            if resp.status_code == 429:
                get_telemetry().record_provider_rate_limit(provider="tdx", endpoint=url.removeprefix(_BASE))
                wait = self._retry_after_seconds(resp, float(1 << attempt))
                self._limiter.penalize(wait)
                if attempt < _MAX_RETRIES:
                    _log.warning("TDX 429 on %s; key paused %.0fs (attempt %d/%d)", url, wait, attempt + 1, _MAX_RETRIES)
                    attempt += 1
                    continue
            resp.raise_for_status()
            payload = resp.json()
            if not isinstance(payload, list):
                raise ValueError("TDX endpoint returned a non-list payload")
            return [item for item in payload if isinstance(item, dict)]

    # ── Normalizers ───────────────────────────────────────────────────────────

    @staticmethod
    def _norm_status(value: object) -> StopStatus:
        if value == 0:
            return StopStatus.AVAILABLE
        if value == 1:
            return StopStatus.NOT_DEPARTED
        if value == 2:
            return StopStatus.NOT_STOPPING
        if value == 3:
            return StopStatus.LAST_DEPARTED
        if value == 4:
            return StopStatus.NOT_OPERATING
        return StopStatus.UNKNOWN

    @staticmethod
    def _norm_plate(value: object) -> str | None:
        """TDX uses PlateNumb="-1" (or "") for a not-yet-dispatched bus."""
        plate = str(value or "").strip()
        return plate if plate and plate != "-1" else None

    @staticmethod
    def _norm_arrival_at(row: dict, received_at: datetime) -> datetime | None:
        """The absolute instant TDX's relative `EstimateTime` points at.

        EstimateTime counts from TDX's `UpdateTime`, not from our read, and the
        row may then sit in a cache for minutes; only an absolute instant lets
        a stale-served row still count down. `UpdateTime` is TDX's own clock
        (operators' `SrcUpdateTime` clocks are less trustworthy). Missing,
        unparseable, or ahead of our clock (skew) → anchor on our read instead.
        """
        eta = row.get("EstimateTime")
        if not isinstance(eta, int | float):
            return None
        anchor = received_at
        raw = row.get("UpdateTime")
        if isinstance(raw, str):
            try:
                updated_at = datetime.fromisoformat(raw)
            except ValueError:
                updated_at = None
            if updated_at is not None and updated_at.tzinfo is not None and updated_at < received_at:
                anchor = updated_at
        return anchor + timedelta(seconds=eta)

    @classmethod
    def _norm_eta(cls, row: dict, received_at: datetime) -> StopArrival:
        return StopArrival(
            route_name=_zh(row.get("SubRouteName")),
            direction=Direction(row.get("Direction", 0)),
            status=cls._norm_status(row.get("StopStatus", 1)),
            eta_seconds=row.get("EstimateTime"),
            sequence=row.get("StopSequence"),
            vehicle_id=cls._norm_plate(row.get("PlateNumb")),
            arrival_at=cls._norm_arrival_at(row, received_at),
        )

    @classmethod
    def _norm_stop_eta(cls, row: dict, route_name: str, received_at: datetime) -> RouteStopEstimate:
        return RouteStopEstimate(
            stop_name=_zh(row.get("StopName")),
            sequence=row.get("StopSequence"),
            direction=Direction(row.get("Direction", 0)),
            status=cls._norm_status(row.get("StopStatus", 1)),
            eta_seconds=row.get("EstimateTime"),
            route_name=route_name,
            vehicle_id=cls._norm_plate(row.get("PlateNumb")),
            arrival_at=cls._norm_arrival_at(row, received_at),
        )

    @classmethod
    def _norm_position(cls, row: dict, route_name: str) -> BusPosition | None:
        plate = cls._norm_plate(row.get("PlateNumb"))
        sequence = row.get("StopSequence")
        if plate is None or not isinstance(sequence, int) or row.get("DutyStatus") == 2:
            return None
        seen_at = None
        raw = row.get("GPSTime")
        if isinstance(raw, str):
            try:
                seen_at = datetime.fromisoformat(raw)
            except ValueError:
                seen_at = None
        return BusPosition(
            route_name=route_name,
            direction=Direction(row.get("Direction", 0)),
            vehicle_id=plate,
            sequence=sequence,
            stop_name=_zh(row.get("StopName")),
            arriving=row.get("A2EventType") == 1,
            seen_at=seen_at,
        )

    # ── BusProvider ───────────────────────────────────────────────────────────

    async def fetch_routes_at_stop(self, stop_name: str) -> list[RouteAtStop]:
        """Unique route/direction pairs at ``stop_name``."""
        return list((await self._load_stop_routes(stop_name)).routes)

    async def fetch_eta_at_stop(self, stop_name: str) -> list[StopArrival]:
        """ETA rows for every subroute at `stop_name`.

        Uses StopUID filtering when boarding UIDs are already cached from a
        prior `load_route_info` call.  Falls back to stop-name filtering with
        min-sequence dedup during the cold-start window when both methods are
        called concurrently for the first time.
        """

        async def _fetch() -> list[StopArrival]:
            uids = self._kiosk_uids.get(stop_name)
            rows = await (self._fetch_eta_by_uids(uids) if uids else self._fetch_eta_by_name(stop_name))
            return await self._with_scheduled_times(rows)

        # TtlCache.get_or_fetch leaves fetched_at unbumped on a stale-serve, so
        # staleness keeps accumulating toward _MAX_STALE_SECONDS instead of an
        # outage's last-good data resetting the clock on every failed retry.
        rows = await self._eta_ttl_cache.get_or_fetch(
            stop_name,
            _fetch,
            ttl=self._eta_ttl,
            stale_ttl=self._stale_ttl(self._eta_ttl),
        )
        return list(rows)

    async def fetch_route_estimate(self, route_name: str) -> list[RouteStopEstimate]:
        async def _fetch() -> list[RouteStopEstimate]:
            # Only query the endpoint that owns this route — halves request volume.
            if _is_intercity(route_name):
                raw = await self._get(
                    f"{_BASE}/EstimatedTimeOfArrival/InterCity",
                    {"$filter": f"SubRouteName/Zh_tw eq '{_odata_escape(route_name)}'"},
                )
            else:
                raw = await self._get(
                    f"{_BASE}/EstimatedTimeOfArrival/City/{_CITY}",
                    {"$filter": f"SubRouteName/Zh_tw eq '{_odata_escape(route_name)}'"},
                )
            received_at = self._wall_clock()
            return await self._with_scheduled_times([self._norm_stop_eta(r, route_name, received_at) for r in raw])

        def _touch(key: str) -> None:
            self._route_estimate_cache.move_to_end(key)

        def _store(key: str, _rows: list[RouteStopEstimate]) -> None:
            self._route_estimate_cache.move_to_end(key)
            while len(self._route_estimate_cache) > _MAX_ROUTE_ESTIMATE_CACHE_ENTRIES:
                self._route_estimate_cache.popitem(last=False)

        rows = await self._route_estimate_ttl_cache.get_or_fetch(
            route_name,
            _fetch,
            ttl=self._route_estimate_ttl,
            stale_ttl=self._stale_ttl(self._route_estimate_ttl),
            on_hit=_touch,
            on_store=_store,
        )
        return list(rows)

    async def load_route_info(self, stop_name: str) -> dict[str, RouteInfo]:
        return (await self._load_stop_routes(stop_name)).route_info

    async def fetch_bus_positions(self, route_name: str) -> list[BusPosition]:
        """Running vehicles of ``route_name`` from TDX A2 (RealTimeNearStop)."""

        async def _fetch() -> list[BusPosition]:
            scope = "InterCity" if _is_intercity(route_name) else f"City/{_CITY}"
            raw = await self._get(
                f"{_BASE}/RealTimeNearStop/{scope}",
                {"$filter": f"SubRouteName/Zh_tw eq '{_odata_escape(route_name)}'"},
            )
            latest: dict[str, BusPosition] = {}
            for row in raw:
                position = self._norm_position(row, route_name)
                if position is None:
                    continue
                kept = latest.get(position.vehicle_id)
                if kept is None or (position.seen_at and kept.seen_at and position.seen_at > kept.seen_at):
                    latest[position.vehicle_id] = position
            return list(latest.values())

        def _touch(key: str) -> None:
            self._positions_cache.move_to_end(key)

        def _store(key: str, _rows: list[BusPosition]) -> None:
            self._positions_cache.move_to_end(key)
            while len(self._positions_cache) > _MAX_POSITIONS_CACHE_ENTRIES:
                self._positions_cache.popitem(last=False)

        rows = await self._positions_ttl_cache.get_or_fetch(
            route_name,
            _fetch,
            ttl=_POSITIONS_TTL,
            stale_ttl=_POSITIONS_TTL + _POSITIONS_MAX_STALE,
            on_hit=_touch,
            on_store=_store,
        )
        return list(rows)

    async def _load_stop_routes(self, stop_name: str) -> _StopRoutes:
        cached = self._stop_routes_by_stop.get(stop_name)
        ttl = self._route_info_ttl if cached is None or not cached[2] else _ROUTE_INFO_PARTIAL_TTL
        hit = cached is not None and not self._expired(cached[0], ttl)
        get_telemetry().record_cache_lookup(cache="tdx.stop_routes", hit=hit)
        if cached is not None and hit:
            return cached[1]

        # Not a TtlCache: the TTL here depends on had_failures from the
        # *previous* fetch, which doesn't fit TtlCache's fixed-ttl/2-tuple shape.
        # Same budget rule as TtlCache: an interactive caller does not queue
        # behind a background refresh; it takes the last snapshot, any age.
        acquired = False
        try:
            async with self._stop_routes_locks.acquire(stop_name, timeout=remaining_budget()):
                acquired = True
                return await self._refresh_stop_routes(stop_name)
        except TimeoutError:
            if acquired:
                raise
            if cached is not None:
                _log.warning("TDX StopOfRoute refresh still in flight past the caller's budget; serving last snapshot for %s", stop_name)
                return cached[1]
            raise UpstreamBudgetExceeded(f"TDX StopOfRoute for {stop_name}: no snapshot within the caller's budget") from None

    async def _refresh_stop_routes(self, stop_name: str) -> _StopRoutes:
        """Refetch one stop's `StopOfRoute` snapshot; caller holds the stop's lock.

        Route topology changes rarely, so the last complete snapshot beats a
        failed or partial refresh (rate-limited, over budget, endpoint down):
        it is kept and re-stamped as partial, which retries after
        `_ROUTE_INFO_PARTIAL_TTL` instead of hammering the upstream. A partial
        result is only cached when there is nothing better.
        """
        # Re-check after acquiring: first caller fills cache, subsequent callers hit it.
        cached = self._stop_routes_by_stop.get(stop_name)
        ttl = self._route_info_ttl if cached is None or not cached[2] else _ROUTE_INFO_PARTIAL_TTL
        if cached is not None and not self._expired(cached[0], ttl):
            return cached[1]

        try:
            city, intercity, had_failures = await self._stop_of_route(stop_name)
        except Exception as exc:
            if cached is None:
                raise
            _log.warning("TDX StopOfRoute refresh failed for %s (%s); keeping last snapshot", stop_name, exc)
            self._stop_routes_by_stop[stop_name] = (self._clock(), cached[1], True)
            return cached[1]
        if had_failures and cached is not None and not cached[2]:
            _log.warning("TDX StopOfRoute refresh for %s was partial; keeping last complete snapshot", stop_name)
            self._stop_routes_by_stop[stop_name] = (self._clock(), cached[1], True)
            return cached[1]

        records = city + intercity
        info, boarding_uids = self._build_route_info(records, stop_name)
        stop_routes = _StopRoutes(
            route_info=info,
            routes=self._build_routes_at_stop(records),
            boarding_uids=frozenset(boarding_uids),
        )
        self._stop_routes_by_stop[stop_name] = (self._clock(), stop_routes, had_failures)
        if boarding_uids:
            self._kiosk_uids[stop_name] = boarding_uids
        self._maybe_sweep_stop_routes()
        return stop_routes

    def _maybe_sweep_stop_routes(self) -> None:
        """Evict expired `_stop_routes_by_stop` entries (and their `_kiosk_uids`).

        Bounds both dicts to "distinct stops seen within one route-info TTL" —
        without this they'd grow for the life of the process, since entries only
        ever expired at read time.

        Retention uses the full TTL even for `had_failures` entries (whose
        read-time TTL is the shorter partial one): keeping a dead entry slightly
        longer is harmless, dropping a live one costs an extra upstream fetch.

        `_kiosk_uids` has no timestamp of its own, so it is pruned strictly in
        lockstep with the stop-routes entries actually removed here — never by
        reconciling the whole dict, which would also discard directly-seeded UIDs.
        """
        if self._route_info_ttl is None or self._route_info_ttl <= 0:
            return
        if len(self._stop_routes_by_stop) <= self._stop_routes_sweep_threshold:
            return
        expired = [key for key, (fetched_at, _routes, _failed) in self._stop_routes_by_stop.items() if self._expired(fetched_at, self._route_info_ttl)]
        for key in expired:
            del self._stop_routes_by_stop[key]
            self._kiosk_uids.pop(key, None)
        self._stop_routes_sweep_threshold = max(_MIN_STOP_ROUTES_SWEEP, 2 * len(self._stop_routes_by_stop))

    # ── Scheduled times (N1 has none before a bus departs) ─────────────────────

    async def _with_scheduled_times[T: (StopArrival, RouteStopEstimate)](self, rows: list[T]) -> list[T]:
        """Fill `scheduled_time` on not-departed rows from today's timetable.

        N1 gives no time for a bus that has not left yet (Yunlin never fills its
        `ScheduledTime` / `NextBusTime`), so the timetable is the only source.
        Departed buses keep their live estimate only. A timetable failure never
        fails the ETA: the rows just stay without a scheduled time.
        """

        def _needs_time(r: StopArrival | RouteStopEstimate) -> bool:
            return r.status is StopStatus.NOT_DEPARTED and bool(r.route_name) and r.sequence is not None

        pending = [r for r in rows if _needs_time(r)]
        if not pending:
            return rows
        now = self._wall_clock().astimezone(_TAIPEI)
        table: _Timetable = {}
        for scope in {self._timetable_scope(r.route_name) for r in pending}:  # type: ignore[arg-type]
            try:
                table.update(await self._load_timetable(scope, now.date()))
            except Exception as exc:
                _log.warning("TDX daily timetable unavailable for %s (%s); showing no scheduled time", scope, exc)
        hhmm = now.strftime("%H:%M")
        filled: list[T] = []
        for row in rows:
            times = table.get((row.route_name, int(row.direction), row.sequence), ()) if _needs_time(row) else ()
            upcoming = next((t for t in times if t >= hhmm), None)
            filled.append(replace(row, scheduled_time=upcoming) if upcoming else row)
        return filled

    @staticmethod
    def _timetable_scope(route_name: str) -> str:
        return route_name if _is_intercity(route_name) else "city"

    async def _load_timetable(self, scope: str, today: date) -> _Timetable:
        """City buses come as one county-wide payload; intercity is fetched per sub-route (the endpoint is nationwide)."""

        async def _fetch() -> _Timetable:
            if scope == "city":
                raw = await self._get(f"{_BASE}/DailyTimeTable/City/{_CITY}", {})
            else:
                raw = await self._get(
                    f"{_BASE}/DailyTimeTable/InterCity",
                    {"$filter": f"SubRouteName/Zh_tw eq '{_odata_escape(scope)}'"},
                )
            return self._norm_timetable(raw)

        return await self._timetable_ttl_cache.get_or_fetch(
            (scope, today),
            _fetch,
            ttl=_TIMETABLE_TTL,
            stale_ttl=_TIMETABLE_TTL + 24 * 3600.0,
        )

    @staticmethod
    def _norm_timetable(raw: list[dict]) -> _Timetable:
        found: dict[tuple[str, int, int], set[str]] = {}
        for rec in raw:
            name = _zh(rec.get("SubRouteName"))
            direction = rec.get("Direction")
            if not name or direction not in (0, 1):
                continue
            for trip in rec.get("Timetables") or []:
                for stop_time in trip.get("StopTimes") or []:
                    seq = stop_time.get("StopSequence")
                    at = stop_time.get("ArrivalTime") or stop_time.get("DepartureTime")
                    if isinstance(seq, int) and isinstance(at, str):
                        found.setdefault((name, direction, seq), set()).add(at)
        return {key: tuple(sorted(times)) for key, times in found.items()}

    # ── ETA fetch helpers ──────────────────────────────────────────────────────

    async def _fetch_eta_by_uids(self, uids: set[str]) -> list[StopArrival]:
        """Query by StopUID — precise, no dedup needed.

        Chunks the OR filter so an interchange stop with many boarding UIDs
        (e.g. 高鐵雲林站, served by both city and intercity routes in both
        directions) can't build a single `$filter` clause long enough to hit
        a gateway/proxy URL-length limit.
        """
        uid_list = sorted(uids)
        chunks = [uid_list[i : i + _MAX_UIDS_PER_FILTER] for i in range(0, len(uid_list), _MAX_UIDS_PER_FILTER)]

        async def _fetch_chunk(chunk: list[str]) -> tuple[object, object]:
            uid_filter = " or ".join(f"StopUID eq '{uid}'" for uid in chunk)
            return await asyncio.gather(
                self._get(f"{_BASE}/EstimatedTimeOfArrival/City/{_CITY}", {"$filter": uid_filter}),
                self._get(f"{_BASE}/EstimatedTimeOfArrival/InterCity", {"$filter": uid_filter}),
                return_exceptions=True,
            )

        chunk_results = await asyncio.gather(*[_fetch_chunk(chunk) for chunk in chunks])
        all_results = [r for pair in chunk_results for r in pair]
        # Only raise (→ caller serves stale cache) when every request across every
        # chunk failed; a partial outage should still surface the rows that succeeded.
        if all_results and all(isinstance(r, BaseException) for r in all_results):
            raise all_results[0]  # type: ignore[misc]
        received_at = self._wall_clock()
        rows = [row for r in all_results for row in _safe_list(r)]
        return [self._norm_eta(r, received_at) for r in rows]

    async def _fetch_eta_by_name(self, stop_name: str) -> list[StopArrival]:
        """Fallback: query by stop name and dedup by min sequence."""
        results = await asyncio.gather(
            self._get(
                f"{_BASE}/EstimatedTimeOfArrival/City/{_CITY}",
                {"$filter": f"StopName/Zh_tw eq '{_odata_escape(stop_name)}'"},
            ),
            self._get(
                f"{_BASE}/EstimatedTimeOfArrival/InterCity",
                {"$filter": f"StopName/Zh_tw eq '{_odata_escape(stop_name)}'"},
            ),
            return_exceptions=True,
        )
        city_rows = _safe_list(results[0])
        intercity_rows = _safe_list(results[1])
        if isinstance(results[0], BaseException) and isinstance(results[1], BaseException):
            raise results[0]
        received_at = self._wall_clock()
        all_rows = [self._norm_eta(r, received_at) for r in city_rows + intercity_rows]
        return self._dedup_by_min_sequence(all_rows)

    # ── Internal ──────────────────────────────────────────────────────────────

    async def _stop_of_route(self, stop_name: str) -> tuple[list[dict], list[dict], bool]:
        """Fetch StopOfRoute for City and InterCity; degrade gracefully on error.

        Returns (city_rows, intercity_rows, had_failures) — had_failures is True
        when either endpoint errored, so callers can cache the (possibly
        incomplete) result with a short TTL instead of the full route-info TTL.
        Raises when *both* endpoints failed: an empty result there is an
        outage, not "no routes at this stop".
        """
        results = await asyncio.gather(
            self._get(
                f"{_BASE}/StopOfRoute/City/{_CITY}",
                {"$filter": f"Stops/any(s: s/StopName/Zh_tw eq '{_odata_escape(stop_name)}')"},
            ),
            self._get(
                f"{_BASE}/StopOfRoute/InterCity",
                {"$filter": f"Stops/any(s: s/StopName/Zh_tw eq '{_odata_escape(stop_name)}')"},
            ),
            return_exceptions=True,
        )
        if all(isinstance(r, BaseException) for r in results):
            raise results[0]  # type: ignore[misc]
        had_failures = any(isinstance(r, BaseException) for r in results)
        return _safe_list(results[0]), _safe_list(results[1]), had_failures

    @staticmethod
    def _build_route_info(records: list[dict], kiosk_stop: str) -> tuple[dict[str, RouteInfo], set[str]]:
        """Build route_info (terminals + ordered stop names) and collect boarding StopUIDs.

        For each (subroute, direction), the *first* stop occurrence of
        `kiosk_stop` in the ordered stop list is the boarding point.  Its
        StopUID is added to `boarding_uids` so that future ETA queries can
        use UID filtering instead of name filtering, avoiding circular-route
        duplicate rows.

        Returns (route_info, boarding_uids).
        """
        terminals: dict[tuple[str, int], str] = {}
        stop_orders: dict[tuple[str, int], tuple[str, ...]] = {}
        boarding_uids: set[str] = set()

        for rec in records:
            name = _zh(rec.get("SubRouteName"))
            if not name:
                continue
            direction = rec.get("Direction", 0)
            stops = rec.get("Stops") or []
            if not stops:
                continue
            ordered = sorted(stops, key=lambda s: s.get("StopSequence", 0))
            stop_orders[(name, direction)] = tuple(stop_name for stop in ordered if (stop_name := _zh(stop.get("StopName"))))

            # Last stop = terminal for direction label
            terminal = _zh(ordered[-1].get("StopName"))
            if terminal:
                terminals[(name, direction)] = terminal

            # First occurrence of kiosk stop = boarding point → collect its UID
            for stop in ordered:
                if _zh(stop.get("StopName")) == kiosk_stop:
                    uid = stop.get("StopUID")
                    if uid:
                        boarding_uids.add(uid)
                    break  # only the first occurrence matters

        all_names = {name for name, _ in terminals}
        route_info = {
            name: RouteInfo(
                route_name=name,
                outbound_destination=terminals.get((name, 0), ""),
                inbound_destination=terminals.get((name, 1), ""),
                outbound_stops=stop_orders.get((name, 0), ()),
                inbound_stops=stop_orders.get((name, 1), ()),
            )
            for name in all_names
        }
        return route_info, boarding_uids

    @staticmethod
    def _build_routes_at_stop(records: list[dict]) -> tuple[RouteAtStop, ...]:
        """Unique sub-routes in `records`, keeping the first direction seen."""
        seen: set[str] = set()
        result: list[RouteAtStop] = []
        for rec in records:
            name = _zh(rec.get("SubRouteName"))
            if not name or name in seen:
                continue
            seen.add(name)
            result.append(RouteAtStop(route_name=name, direction=Direction(rec.get("Direction", 0))))
        return tuple(result)

    @staticmethod
    def _dedup_by_min_sequence(rows: list[StopArrival]) -> list[StopArrival]:
        """Fallback dedup: keep one row per (sub_route_name, direction) by min StopSequence."""
        best: dict[tuple[str, Direction], StopArrival] = {}
        for row in rows:
            key = (row.route_name, row.direction)
            seq = row.sequence or 9999
            existing = best.get(key)
            if existing is None or (existing.sequence or 9999) > seq:
                best[key] = row
        return list(best.values())

    def _expired(self, fetched_at: float, ttl: float | None) -> bool:
        if ttl is None or ttl <= 0:
            return False
        return (self._clock() - fetched_at) >= ttl

    @staticmethod
    def _stale_ttl(ttl: float | None) -> float | None:
        return None if ttl is None else ttl + _MAX_STALE_SECONDS
