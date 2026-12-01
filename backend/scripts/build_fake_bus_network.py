"""Build the fake bus network from the local Yunlin GTFS.

``FakeBusProvider`` serves real routes, stop orders and timetables without
calling TDX. The input is the GTFS that ``update_yunlin_gtfs.py`` already
downloads for OTP, so this script makes no network request.

    uv run python scripts/build_fake_bus_network.py
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import zipfile
from collections import defaultdict
from pathlib import Path

_BACKEND_ROOT = Path(__file__).resolve().parents[1]
_DEFAULT_GTFS = _BACKEND_ROOT / "otp/data/yunlin-gtfs.zip"
_DEFAULT_OUTPUT = _BACKEND_ROOT / "providers/fake_bus_network.json"
_DAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")


def _table(archive: zipfile.ZipFile, name: str) -> list[dict[str, str]]:
    with archive.open(name) as raw:
        return list(csv.DictReader(io.TextIOWrapper(raw, "utf-8-sig")))


def _minutes(hhmmss: str) -> int:
    h, m, s = (int(part) for part in hhmmss.split(":"))
    return h * 60 + m + round(s / 60)


def _hhmm(minutes: int) -> str:
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def build(gtfs: Path) -> dict:
    with zipfile.ZipFile(gtfs) as archive:
        routes = {r["route_id"]: r["route_short_name"] for r in _table(archive, "routes.txt")}
        stop_names = {s["stop_id"]: s["stop_name"] for s in _table(archive, "stops.txt")}
        days = {c["service_id"]: "".join(c[d] for d in _DAYS) for c in _table(archive, "calendar.txt")}
        trips = _table(archive, "trips.txt")
        times: dict[str, list[dict[str, str]]] = defaultdict(list)
        for row in _table(archive, "stop_times.txt"):
            times[row["trip_id"]].append(row)

    # (route, direction) -> stop tuple -> pattern
    patterns: dict[tuple[str, int], dict[tuple[str, ...], dict]] = defaultdict(dict)
    for trip in trips:
        rows = sorted(times[trip["trip_id"]], key=lambda r: int(r["stop_sequence"]))
        if len(rows) < 2:
            continue
        stops = tuple(stop_names[r["stop_id"]] for r in rows)
        start = _minutes(rows[0]["departure_time"])
        key = (routes[trip["route_id"]], int(trip["direction_id"]))
        pattern = patterns[key].setdefault(
            stops,
            # Offsets come from the first trip seen; trips sharing a stop
            # pattern differ by a minute or two at most.
            {"stops": list(stops), "offsets": [_minutes(r["arrival_time"]) - start for r in rows], "trips": []},
        )
        pattern["trips"].append([_hhmm(start), days.get(trip["service_id"], "1111111")])

    by_route: dict[str, list[dict]] = defaultdict(list)
    for (name, direction), by_stops in sorted(patterns.items()):
        for pattern in by_stops.values():
            pattern["trips"].sort()
        by_route[name].append({"direction": direction, "patterns": list(by_stops.values())})
    return {
        "source": f"{gtfs.name}（雲林 GTFS 轉出，只取星期規則，不看日期）",
        "routes": [{"name": name, "directions": directions} for name, directions in sorted(by_route.items())],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--gtfs", type=Path, default=_DEFAULT_GTFS)
    parser.add_argument("--output", type=Path, default=_DEFAULT_OUTPUT)
    args = parser.parse_args()
    network = build(args.gtfs)
    args.output.write_text(json.dumps(network, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")
    trips = sum(len(p["trips"]) for r in network["routes"] for d in r["directions"] for p in d["patterns"])
    print(f"{len(network['routes'])} routes, {trips} trips -> {args.output}")


if __name__ == "__main__":
    main()
