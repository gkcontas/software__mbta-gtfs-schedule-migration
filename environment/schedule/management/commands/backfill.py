"""Operational backfill: consume a solver-produced CSV link manifest
and populate normalised tables from legacy data plus the LAMP archive.

Manifest CSV columns:
  service_date  -- YYYY-MM-DD
  trip_id       -- GTFS trip_id from the LAMP event
  stop_id       -- GTFS stop_id from the LAMP event
  stop_sequence -- GTFS stop_sequence for the matched StopTime, or blank

Contract:
- 1 row per original LAMP observation
- Every legacy_lamp_event row must appear exactly once
- No duplicate (service_date, trip_id, stop_id) keys
- stop_sequence must identify the single StopTime whose trip is active
  on the given service_date per calendar/date-exception logic
- If no unique active StopTime candidate exists, stop_sequence must be
  blank (not zero, not any number, not the wrong sequence)
- Rejects fabricated, duplicate, missing, or inactive matches

The command:
1. Validates the manifest against legacy LAMP events
2. Validates every match/blank against calendar logic
3. Copies GTFS schedule to normalised tables (idempotent)
4. Creates Vehicle entries from distinct LAMP vehicle_ids
5. Creates ArchiveRow entries with optional stop_time FK from the manifest
6. Records backfill_complete in migration_state

Repeat runs detect already-complete state and check consistency.
Does NOT activate v2 -- use activate_v2 separately.
"""

import csv
import sys
from datetime import date as date_cls

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from schedule.models import (
    ArchiveRow, Calendar, CalendarDate,
    LegacyCalendar, LegacyCalendarDate, LegacyLampEvent,
    LegacyScheduleRow, MigrationState, Route, Stop, StopTime, Trip,
    Vehicle,
)

WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday",
            "friday", "saturday", "sunday"]


class Command(BaseCommand):
    help = "Run operational backfill from a solver-produced CSV link manifest"

    def add_arguments(self, parser):
        parser.add_argument("manifest_file",
                            help="CSV with columns: service_date,trip_id,stop_id,stop_sequence")

    def handle(self, manifest_file, **options):
        manifest = self._load_manifest(manifest_file)
        self._validate_manifest(manifest)
        self._apply(manifest)

    def _load_manifest(self, path):
        manifest = {}
        required = {"service_date", "trip_id", "stop_id", "stop_sequence"}
        try:
            with open(path, newline="") as f:
                reader = csv.DictReader(f)
                cols = set(reader.fieldnames or [])
                if not required.issubset(cols):
                    raise CommandError(
                        "Manifest must have columns: "
                        "service_date,trip_id,stop_id,stop_sequence. "
                        f"Got: {','.join(reader.fieldnames or [])}")
                extra = cols - required
                if extra:
                    raise CommandError(
                        f"Unexpected columns in manifest: {','.join(sorted(extra))}")
                for row in reader:
                    key = (row["service_date"], row["trip_id"], row["stop_id"])
                    seq = row.get("stop_sequence", "").strip()
                    if key in manifest:
                        raise CommandError(
                            f"Duplicate key in manifest: {key}")
                    manifest[key] = seq
        except (FileNotFoundError, csv.Error, OSError) as e:
            raise CommandError(f"Cannot read manifest: {e}")
        if not manifest:
            raise CommandError("Manifest is empty")
        return manifest

    def _validate_manifest(self, manifest):
        lamp_rows = LegacyLampEvent.objects.all()
        if not lamp_rows.exists():
            raise CommandError("No LAMP events. Run seed_data first.")

        lamp_keys = set()
        lamp_data = {}
        for le in lamp_rows:
            sd = le.service_date
            if len(sd) == 8:
                sd = f"{sd[:4]}-{sd[4:6]}-{sd[6:]}"
            key = (sd, le.trip_id, le.stop_id)
            lamp_keys.add(key)
            lamp_data[key] = le

        manifest_keys = set(manifest.keys())

        missing = sorted(lamp_keys - manifest_keys)
        if missing:
            raise CommandError(
                f"Manifest missing {len(missing)} LAMP events. "
                f"First 5: {missing[:5]}")

        extra = sorted(manifest_keys - lamp_keys)
        if extra:
            raise CommandError(
                f"Manifest contains {len(extra)} fabricated keys. "
                f"First 5: {extra[:5]}")

        if len(manifest_keys) != len(lamp_keys):
            raise CommandError(
                f"Count mismatch: manifest={len(manifest_keys)}, "
                f"lamp={len(lamp_keys)}")

        self._validate_matches(manifest, lamp_data)

    def _validate_matches(self, manifest, lamp_data):
        norm_calendars = {}
        for c in LegacyCalendar.objects.all():
            norm_calendars[c.service_id] = c

        norm_calendar_dates = list(LegacyCalendarDate.objects.all())

        schedule_map = {}
        st_rows = LegacyScheduleRow.objects.values(
            "trip_id", "stop_id", "service_id", "stop_sequence"
        )
        for st in st_rows:
            schedule_map.setdefault(
                (st["trip_id"], st["stop_id"]), []
            ).append({
                "stop_sequence": st["stop_sequence"],
                "service_id": st["service_id"],
            })

        unique_dates = sorted({sd for sd, _, _ in manifest.keys()})
        active_by_date = {}
        for sd_str in unique_dates:
            try:
                sd_date = date_cls.fromisoformat(sd_str)
            except ValueError:
                raise CommandError(f"Invalid service_date in manifest: {sd_str}")
            ds = sd_date.strftime("%Y%m%d")
            active = set()
            for cal in norm_calendars.values():
                start = date_cls.fromisoformat(cal.start_date)
                end = date_cls.fromisoformat(cal.end_date)
                if start <= sd_date <= end:
                    if getattr(cal, WEEKDAYS[sd_date.weekday()]) == "1":
                        active.add(cal.service_id)
            for cd in norm_calendar_dates:
                if cd.date == ds:
                    if cd.exception_type == "1":
                        active.add(cd.service_id)
                    elif cd.exception_type == "2":
                        active.discard(cd.service_id)
            active_by_date[sd_str] = active

        issues = []
        for (sd_str, trip_id, stop_id), seq_str in sorted(manifest.items()):
            if sd_str not in active_by_date:
                issues.append(f"({sd_str}, {trip_id}, {stop_id}): "
                              f"unrecognised date")
                continue

            active = active_by_date[sd_str]
            candidates = schedule_map.get((trip_id, stop_id), [])
            active_candidates = sorted(
                {c["stop_sequence"] for c in candidates
                 if c["service_id"] in active})

            if not seq_str:
                if len(active_candidates) == 1:
                    issues.append(
                        f"({sd_str}, {trip_id}, {stop_id}): "
                        f"stop_sequence is blank but exactly 1 active "
                        f"candidate exists: stop_sequence="
                        f"{active_candidates[0]}")
                elif len(active_candidates) > 1 and not active_candidates:
                    pass
                continue

            try:
                seq = int(seq_str)
            except ValueError:
                issues.append(
                    f"({sd_str}, {trip_id}, {stop_id}): "
                    f"invalid stop_sequence '{seq_str}'")
                continue

            if sequence_len := len(active_candidates) == 0:
                issues.append(
                    f"({sd_str}, {trip_id}, {stop_id}): "
                    f"stop_sequence={seq} but trip not active on "
                    f"this service date")
            elif len(active_candidates) == 1:
                if seq != active_candidates[0]:
                    issues.append(
                        f"({sd_str}, {trip_id}, {stop_id}): "
                        f"stop_sequence={seq} but the single active "
                        f"candidate is stop_sequence="
                        f"{active_candidates[0]}")
            else:
                issues.append(
                    f"({sd_str}, {trip_id}, {stop_id}): "
                    f"stop_sequence={seq} but {len(active_candidates)} "
                    f"active candidates: {active_candidates}")

        if len(issues) > 10:
            shown = issues[:10]
            shown.append(f"... and {len(issues) - 10} more issues")
            issues = shown

        if issues:
            for iss in issues:
                self.stderr.write(iss)
            raise CommandError(
                f"Manifest validation failed: {len(issues)} issue(s)")

        matched = sum(1 for v in manifest.values() if v)
        unmatched = sum(1 for v in manifest.values() if not v)
        self.stdout.write(
            f"Manifest validated: {len(manifest)} entries, "
            f"matched={matched}, unmatched={unmatched}")

    def _apply(self, manifest):
        state, _ = MigrationState.objects.get_or_create(
            key="backfill_complete", defaults={"value": ""})

        if state.value == "1":
            existing_count = ArchiveRow.objects.count()
            lamp_count = LegacyLampEvent.objects.count()
            if existing_count != lamp_count:
                raise CommandError(
                    f"backfill_complete but archive={existing_count} != "
                    f"lamp={lamp_count}")
            if StopTime.objects.count() < 1:
                raise CommandError(
                    "backfill_complete but normalised empty")
            self.stdout.write(self.style.SUCCESS(
                "Backfill already complete and consistent."))
            return

        with transaction.atomic():
            Route.objects.all().delete()
            route_rows = LegacyScheduleRow.objects.values(
                "route_id", "route_long_name").distinct()
            Route.objects.bulk_create(
                Route(route_id=r["route_id"],
                      route_long_name=r["route_long_name"])
                for r in route_rows)

            Stop.objects.all().delete()
            stop_rows = LegacyScheduleRow.objects.values(
                "stop_id", "stop_name").distinct()
            Stop.objects.bulk_create(
                Stop(stop_id=s["stop_id"], stop_name=s["stop_name"])
                for s in stop_rows)

            Calendar.objects.all().delete()
            for lc in LegacyCalendar.objects.all():
                Calendar.objects.create(
                    service_id=lc.service_id,
                    monday=lc.monday == "1",
                    tuesday=lc.tuesday == "1",
                    wednesday=lc.wednesday == "1",
                    thursday=lc.thursday == "1",
                    friday=lc.friday == "1",
                    saturday=lc.saturday == "1",
                    sunday=lc.sunday == "1",
                    start_date=date_cls.fromisoformat(lc.start_date),
                    end_date=date_cls.fromisoformat(lc.end_date),
                )

            CalendarDate.objects.all().delete()
            for lcd in LegacyCalendarDate.objects.all():
                CalendarDate.objects.create(
                    service_id=lcd.service_id,
                    date=date_cls.fromisoformat(lcd.date),
                    exception_type=int(lcd.exception_type),
                    holiday_name=lcd.holiday_name,
                )

            Trip.objects.all().delete()
            trip_rows = (
                LegacyScheduleRow.objects
                .values("trip_id", "route_id", "service_id",
                        "trip_headsign", "direction_id")
                .distinct()
            )
            Trip.objects.bulk_create(
                Trip(trip_id=t["trip_id"],
                     route_id=t["route_id"],
                     service_id=t["service_id"],
                     trip_headsign=t["trip_headsign"],
                     direction_id=t["direction_id"])
                for t in trip_rows
            )

            StopTime.objects.all().delete()
            st_rows = []
            for row in LegacyScheduleRow.objects.all():
                st_rows.append(StopTime(
                    trip_id=row.trip_id,
                    stop_id=row.stop_id,
                    arrival_time=row.arrival_time,
                    departure_time=row.departure_time,
                    stop_sequence=row.stop_sequence,
                ))
            StopTime.objects.bulk_create(st_rows, batch_size=2000)

            Vehicle.objects.all().delete()
            vehicle_ids = set()
            lamp_data = {}
            for le in LegacyLampEvent.objects.all():
                vid = le.vehicle_id.strip()
                if vid:
                    vehicle_ids.add(vid)
                elif vid == "" and "__unknown__" not in vehicle_ids:
                    pass
                sd = le.service_date
                if len(sd) == 8:
                    sd = f"{sd[:4]}-{sd[4:6]}-{sd[6:]}"
                lamp_data[(sd, le.trip_id, le.stop_id)] = le
            # Ensure __unknown__ exists for blank vehicle_ids
            if any(not le.vehicle_id.strip() for le in LegacyLampEvent.objects.all()):
                vehicle_ids.add("__unknown__")
            Vehicle.objects.bulk_create(
                Vehicle(vehicle_id=v) for v in sorted(vehicle_ids)
            )

            stime_index = {}
            for st in StopTime.objects.select_related("trip").all():
                stime_index[(st.trip_id, st.trip.service_id,
                             st.stop_id, st.stop_sequence)] = st

            ArchiveRow.objects.all().delete()

            norm_calendars = {}
            for c in Calendar.objects.all():
                norm_calendars[c.service_id] = c
            norm_calendar_dates = list(CalendarDate.objects.all())

            archive_rows = []
            for (sd_str, trip_id, stop_id), seq_str in sorted(manifest.items()):
                le = lamp_data.get((sd_str, trip_id, stop_id))
                if not le:
                    continue

                vid = le.vehicle_id.strip() or "__unknown__"

                st_fk = None
                if seq_str:
                    seq = int(seq_str)
                    sd_date = date_cls.fromisoformat(sd_str)
                    ds = sd_date.strftime("%Y%m%d")
                    active = set()
                    for cal in norm_calendars.values():
                        start = cal.start_date
                        end = cal.end_date
                        if start <= sd_date <= end:
                            wd = WEEKDAYS[sd_date.weekday()]
                            if getattr(cal, wd):
                                active.add(cal.service_id)
                    for cd in norm_calendar_dates:
                        if cd.date == sd_date:
                            if cd.exception_type == 1:
                                active.add(cd.service_id)
                            elif cd.exception_type == 2:
                                active.discard(cd.service_id)

                    for svc_id in active:
                        key = (trip_id, svc_id, stop_id, seq)
                        if key in stime_index:
                            st_fk = stime_index[key]
                            break

                archive_rows.append(ArchiveRow(
                    service_date=date_cls.fromisoformat(sd_str),
                    trip_id=trip_id,
                    stop_id=stop_id,
                    vehicle_id=vid,
                    move_timestamp=le.move_timestamp,
                    stop_timestamp=le.stop_timestamp,
                    scheduled_departure_time=le.scheduled_departure_time,
                    stop_time=st_fk,
                ))

            ArchiveRow.objects.bulk_create(archive_rows, batch_size=2000)

            MigrationState.objects.update_or_create(
                key="backfill_complete", defaults={"value": "1"})

        matched = ArchiveRow.objects.filter(
            stop_time__isnull=False).count()
        total = ArchiveRow.objects.count()
        self.stdout.write(self.style.SUCCESS(
            f"Backfill complete: {Route.objects.count()} routes, "
            f"{Stop.objects.count()} stops, "
            f"{Calendar.objects.count()} calendars, "
            f"{CalendarDate.objects.count()} exceptions, "
            f"{Trip.objects.count()} trips, "
            f"{StopTime.objects.count()} stop_times, "
            f"{Vehicle.objects.count()} vehicles, "
            f"{total} archive rows ({matched} matched, "
            f"{total - matched} unmatched)"))
