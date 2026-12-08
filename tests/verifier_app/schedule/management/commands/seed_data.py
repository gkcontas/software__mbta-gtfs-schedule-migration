"""Seed legacy schedule tables from the GTFS extract and LAMP events
from the bundled CSV.

Only touches legacy_* tables. Normalised tables and v2 state are managed
by the backfill/activate commands.

Idempotent: repeated runs produce identical legacy table contents.
"""

import csv
import gzip
import io
import os
import sys
import zipfile

from django.db import transaction
from django.core.management.base import BaseCommand, CommandError

from schedule.models import (
    LegacyCalendar, LegacyCalendarDate, LegacyScheduleRow,
    LegacyLampEvent,
)

EXTRACT_PATH = os.path.join(
    os.path.dirname(__file__), "..", "..", "..", "mbta-redline-extract.zip"
)
LAMP_PATH = os.path.join(
    os.path.dirname(__file__), "..", "..", "..", "lamp_events.csv.gz"
)


class Command(BaseCommand):
    help = "Load legacy schedule data and LAMP events from bundled assets"

    def add_arguments(self, parser):
        parser.add_argument("--skip-lamp", action="store_true",
                            help="Skip LAMP event loading (requires existing data)")

    def handle(self, skip_lamp=False, **options):
        with transaction.atomic():
            LegacyScheduleRow.objects.all().delete()
            LegacyCalendar.objects.all().delete()
            LegacyCalendarDate.objects.all().delete()
            if not skip_lamp:
                LegacyLampEvent.objects.all().delete()

            with zipfile.ZipFile(EXTRACT_PATH) as z:
                reader = lambda n: list(csv.DictReader(
                    io.TextIOWrapper(z.open(n))))

                trips = reader("trips.txt")
                routes = reader("routes.txt")
                stops = reader("stops.txt")
                cals = reader("calendar.txt")
                cds = reader("calendar_dates.txt")
                sts = reader("stop_times.txt")

                trips_map = {t["trip_id"]: t for t in trips}
                routes_map = {r["route_id"]: r for r in routes}
                stops_map = {s["stop_id"]: s for s in stops}

                legacy_rows = []
                for st in sts:
                    trip = trips_map[st["trip_id"]]
                    route = routes_map[trip["route_id"]]
                    stop = stops_map[st["stop_id"]]
                    legacy_rows.append(LegacyScheduleRow(
                        route_id=route["route_id"],
                        route_long_name=route["route_long_name"],
                        service_id=trip["service_id"],
                        trip_id=st["trip_id"],
                        trip_headsign=trip["trip_headsign"],
                        direction_id=trip["direction_id"],
                        stop_id=st["stop_id"],
                        stop_name=stop["stop_name"],
                        arrival_time=st["arrival_time"],
                        departure_time=st["departure_time"],
                        stop_sequence=int(st["stop_sequence"]),
                    ))

                LegacyScheduleRow.objects.bulk_create(legacy_rows)

                LegacyCalendar.objects.bulk_create(
                    LegacyCalendar(**row) for row in cals
                )

                LegacyCalendarDate.objects.bulk_create(
                    LegacyCalendarDate(**row) for row in cds
                )

            gtfs_msg = (
                f"{LegacyScheduleRow.objects.count()} schedule rows, "
                f"{LegacyCalendar.objects.count()} calendars, "
                f"{LegacyCalendarDate.objects.count()} exceptions"
            )

            if skip_lamp:
                if LegacyLampEvent.objects.count() == 0:
                    raise CommandError(
                        "--skip-lamp used but no existing LAMP events. "
                        "Provide lamp_events.csv.gz or re-run without --skip-lamp.")
                self.stdout.write(f"Seeded GTFS: {gtfs_msg}. LAMP skipped (existing data kept).")
                return

            if not os.path.exists(LAMP_PATH):
                raise CommandError(
                    f"LAMP fixture not found: {LAMP_PATH}. "
                    f"Run author/extract_lamp.py first to fetch the data.")

            with gzip.open(LAMP_PATH, "rt", encoding="utf-8") as f:
                lamp_rows = list(csv.DictReader(f))

            lamp_objs = []
            for row in lamp_rows:
                move = row.get("move_timestamp", "")
                stop_ts = row.get("stop_timestamp", "")
                sched = row.get("scheduled_departure_time", "")
                lamp_objs.append(LegacyLampEvent(
                    service_date=row["service_date"],
                    trip_id=row["trip_id"],
                    stop_id=row["stop_id"],
                    vehicle_id=row.get("vehicle_id", ""),
                    move_timestamp=int(move) if move else None,
                    stop_timestamp=int(stop_ts) if stop_ts else None,
                    scheduled_departure_time=int(sched) if sched else None,
                ))

            LegacyLampEvent.objects.bulk_create(lamp_objs, batch_size=2000)

            self.stdout.write(self.style.SUCCESS(
                f"Seeded: {gtfs_msg}, "
                f"{LegacyLampEvent.objects.count()} LAMP events. "
                f"Normalised tables are empty (run backfill to populate)."
            ))
