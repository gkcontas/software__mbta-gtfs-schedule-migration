#!/usr/bin/env python3
"""Extract Red Line fixture from full MBTA GTFS archive for Dec 24-28, 2025.

Source: https://cdn.mbtace.com/archive/20251224.zip
SHA256: c68d9e7f66269ad9b96643a6b647cc82412f144370f26003482784ad3723e930

This script extracts all route_id='Red' trips active on each of Dec 24-28, 2025,
along with their stop_times, stops, calendar, and calendar_dates records.
Calendar_dates override base calendar entries per GTFS semantics.

Output: mbta-redline-extract.zip containing routes.txt, trips.txt, stop_times.txt,
stops.txt, calendar.txt, calendar_dates.txt

Attribution: MassDOT/MBTA GTFS data licensed per
https://github.com/mbta/gtfs-documentation/blob/master/developers-license-agreement.pdf

Expected coverage counts:
  Dec 24 (Wed): 446 trips, 7804 stop_times, 22 trips with post-midnight times
  Dec 25 (Thu): 342 trips, 5984 stop_times, 21 trips with post-midnight times
  Dec 26 (Fri): 454 trips, 7944 stop_times, 30 trips with post-midnight times
  Dec 27 (Sat): 362 trips, 6334 stop_times, 27 trips with post-midnight times
  Dec 28 (Sun): 342 trips, 5984 stop_times, 21 trips with post-midnight times
  Total: 1946 trip instances, 34050 stop_times, 44 stops
  22 Red Line stops each with a pair of oppositely-directed boarding platforms
  JFK/UMass has 4 platforms (Ashmont + Braintree branches)
"""

import csv
import io
import os
import sys
import zipfile
from collections import defaultdict
from datetime import date as date_cls
from datetime import timedelta

SRC = "/tmp/mbta_20251224.zip"
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..",
                   "environment", "mbta-redline-extract.zip")


def active_services_for_date(d, calendars, calendar_dates, relevant_svc_ids):
    """Compute the set of service_ids active on date d using calendar + calendar_dates."""
    active = set()
    for svc_id in relevant_svc_ids:
        cal = calendars.get(svc_id)
        if cal is None:
            continue
        start = date_cls.fromisoformat(cal["start_date"])
        end = date_cls.fromisoformat(cal["end_date"])
        if start <= d <= end:
            wd = ["monday", "tuesday", "wednesday", "thursday",
                  "friday", "saturday", "sunday"][d.weekday()]
            if cal[wd] == "1":
                active.add(svc_id)
    ds = d.strftime("%Y%m%d")
    for cd in calendar_dates:
        if cd["date"] == ds and cd["service_id"] in relevant_svc_ids:
            if cd["exception_type"] == "1":
                active.add(cd["service_id"])
            elif cd["exception_type"] == "2":
                active.discard(cd["service_id"])
    return active


def main():
    if not os.path.exists(SRC):
        print(f"Source archive not found: {SRC}", file=sys.stderr)
        sys.exit(1)

    with zipfile.ZipFile(SRC) as z:
        reader = lambda name: list(csv.DictReader(
            io.TextIOWrapper(z.open(name))))

        all_trips = reader("trips.txt")
        all_routes = reader("routes.txt")
        all_stops = reader("stops.txt")
        all_stop_times = reader("stop_times.txt")
        calendars_dict = {c["service_id"]: c for c in reader("calendar.txt")}
        calendar_list = reader("calendar_dates.txt")

    # Filter to route_id = "Red"
    red_route = next(r for r in all_routes if r["route_id"] == "Red")
    routes = [red_route]

    red_trips = [t for t in all_trips if t["route_id"] == "Red"]
    red_trip_ids = {t["trip_id"] for t in red_trips}
    red_service_ids = set(t["service_id"] for t in red_trips)

    print(f"All Red trips: {len(red_trips)}")

    # Determine trips active on each of Dec 24-28
    date_range = [date_cls(2025, 12, 24) + timedelta(days=i) for i in range(5)]

    active_trip_ids: set[str] = set()
    trip_service_active: dict[str, str] = {}  # trip_id -> service_id active on
    per_day_counts: list[tuple] = []

    for d in date_range:
        active_svcs = active_services_for_date(
            d, calendars_dict, calendar_list, red_service_ids)
        day_trips = [t for t in red_trips if t["service_id"] in active_svcs]
        active_trip_ids.update(t["trip_id"] for t in day_trips)
        for t in day_trips:
            trip_service_active[t["trip_id"]] = t["service_id"]

        day_tids = {t["trip_id"] for t in day_trips}
        day_st = [st for st in all_stop_times if st["trip_id"] in day_tids]
        pm = [st for st in day_st
              if int(st["departure_time"].split(":")[0]) >= 24]
        per_day_counts.append((
            d, len(day_trips), len(day_st),
            len(set(st["trip_id"] for st in pm))))

    # Filter trips to those active on the date range
    active_trips = [t for t in red_trips if t["trip_id"] in active_trip_ids]
    active_tids = {t["trip_id"] for t in active_trips}

    # Filter stop_times to active trips
    active_stop_times = [st for st in all_stop_times
                         if st["trip_id"] in active_tids]
    used_stop_ids = set(st["stop_id"] for st in active_stop_times)

    # Filter stops
    active_stops = [s for s in all_stops if s["stop_id"] in used_stop_ids]

    # Calendar entries for active services (only the ones actually used)
    used_service_ids = set(t["service_id"] for t in active_trips)
    active_calendars = [
        c for c in calendars_dict.values()
        if c["service_id"] in used_service_ids
    ]

    # Calendar dates for active services
    active_calendar_dates = [
        cd for cd in calendar_list
        if cd["service_id"] in used_service_ids
    ]

    # Print coverage summary
    print(f"\nDate range: 2025-12-24 through 2025-12-28")
    total_trips = 0
    total_st = 0
    for d, nt, nst, npm in per_day_counts:
        total_trips += nt
        total_st += nst
        print(f"  {d} ({d.strftime('%A')}): {nt} trips, {nst} stop_times, "
              f"{npm} trips with post-midnight times")
    print(f"  Total: {total_trips} trip instances, {total_st} stop_times")

    print(f"\nActive services: {sorted(used_service_ids)}")
    print(f"Active trips: {len(active_trips)}")
    print(f"Active stop_times: {len(active_stop_times)}")
    print(f"Active stops: {len(active_stops)} (44 expected)")
    print(f"Active calendars: {len(active_calendars)} (9 expected)")
    print(f"Active calendar_dates: {len(active_calendar_dates)} (11 expected)")

    # Count post-midnight for each date explicitly
    for d in date_range:
        ds = d.strftime("%Y%m%d")
        active_svcs = active_services_for_date(
            d, calendars_dict, calendar_list, red_service_ids)
        d_tids = {
            t["trip_id"]
            for t in red_trips if t["service_id"] in active_svcs
        }
        pm_count = len({
            st["trip_id"]
            for st in active_stop_times
            if st["trip_id"] in d_tids
            and int(st["departure_time"].split(":")[0]) >= 24
        })
        print(f"  Post-midnight trips on {d}: {pm_count}")

    # Duplicate stop names
    stop_name_groups = defaultdict(list)
    for s in active_stops:
        stop_name_groups[s["stop_name"]].append(s["stop_id"])
    dup_names = {n: ids for n, ids in stop_name_groups.items() if len(ids) > 1}
    print(f"\nStops with duplicate names: {len(dup_names)}")
    for name, ids in sorted(dup_names.items()):
        print(f"  {name}: {ids}")

    # Write the fixture zip
    out_dir = os.path.dirname(OUT)
    if out_dir:
        os.makedirs(out_dir, exist_ok=True)

    with zipfile.ZipFile(OUT, "w", zipfile.ZIP_DEFLATED) as zout:
        def _write_csv(name, rows, fields):
            buf = io.StringIO()
            w = csv.DictWriter(buf, fieldnames=fields, extrasaction="ignore")
            w.writeheader()
            w.writerows(rows)
            zout.writestr(name, buf.getvalue())

        _write_csv("routes.txt", routes,
                   ["route_id", "agency_id", "route_short_name",
                    "route_long_name", "route_desc", "route_type", "route_url",
                    "route_color", "route_text_color", "route_sort_order",
                    "route_fare_class", "line_id", "listed_route", "network_id"])
        _write_csv("trips.txt", active_trips,
                   ["route_id", "service_id", "trip_id", "trip_headsign",
                    "direction_id", "block_id", "shape_id", "trip_sort_order",
                    "wheelchair_accessible", "bikes_allowed",
                    "trip_short_name", "trip_type", "continuous_pickup", "continuous_drop_off"])
        _write_csv("stop_times.txt", active_stop_times,
                   ["trip_id", "arrival_time", "departure_time", "stop_id",
                    "stop_sequence", "stop_headsign", "pickup_type",
                    "drop_off_type", "timepoint",
                    "continuous_pickup", "continuous_drop_off"])
        _write_csv("stops.txt", active_stops,
                   ["stop_id", "stop_code", "stop_name", "stop_desc",
                    "stop_lat", "stop_lon", "zone_id", "stop_url",
                    "location_type", "parent_station", "stop_timezone",
                    "wheelchair_boarding", "level_id", "platform_code"])
        _write_csv("calendar.txt", active_calendars,
                   ["service_id", "monday", "tuesday", "wednesday",
                    "thursday", "friday", "saturday", "sunday",
                    "start_date", "end_date"])
        _write_csv("calendar_dates.txt", active_calendar_dates,
                   ["service_id", "date", "exception_type", "holiday_name"])

    print(f"\nFixture written to: {OUT}")
    print(f"Size: {os.path.getsize(OUT)} bytes")

    # Verify roundtrip counts
    with zipfile.ZipFile(OUT) as vz:
        for name in ["routes.txt", "trips.txt", "stop_times.txt",
                     "stops.txt", "calendar.txt", "calendar_dates.txt"]:
            with vz.open(name) as f:
                count = sum(1 for _ in csv.reader(io.TextIOWrapper(f))) - 1
            print(f"  {name}: {count} rows")


if __name__ == "__main__":
    main()
