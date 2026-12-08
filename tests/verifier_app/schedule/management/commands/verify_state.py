"""Verify operational state: legacy row integrity, normalised coverage,
LAMP archive completeness, FK integrity, v2 activation status, and
matched/unmatched counts.
"""

import json
import sys
from datetime import date as date_cls, timedelta

from django.core.management.base import BaseCommand
from django.db import models

from schedule.models import (
    ArchiveRow, Calendar, CalendarDate,
    LegacyCalendar, LegacyCalendarDate, LegacyScheduleRow,
    LegacyLampEvent, MigrationState, Route, Stop, StopTime, Trip, Vehicle,
)

WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday",
            "friday", "saturday", "sunday"]


class Command(BaseCommand):
    help = "Read-only verification of operational state"

    def add_arguments(self, parser):
        parser.add_argument("--json", action="store_true")

    def handle(self, json, **options):
        issues = []
        checks = {}
        passed = True

        ls = LegacyScheduleRow.objects.count()
        lc = LegacyCalendar.objects.count()
        lcd = LegacyCalendarDate.objects.count()
        lle = LegacyLampEvent.objects.count()
        checks["legacy_schedule_rows"] = ls
        checks["legacy_calendars"] = lc
        checks["legacy_calendar_dates"] = lcd
        checks["legacy_lamp_events"] = lle

        if ls != 34050:
            issues.append(f"Legacy schedule: expected 34050, got {ls}")
            passed = False
        if lc != 5:
            issues.append(f"Legacy calendar: expected 5, got {lc}")
            passed = False
        if lcd != 8:
            issues.append(f"Legacy calendar_date: expected 8, got {lcd}")
            passed = False
        if lle != 31998:
            issues.append(f"Legacy LAMP events: expected 31998, got {lle}")
            passed = False

        nr = Route.objects.count()
        ns = Stop.objects.count()
        nc = Calendar.objects.count()
        ncd = CalendarDate.objects.count()
        nt = Trip.objects.count()
        nst = StopTime.objects.count()
        nv = Vehicle.objects.count()
        na = ArchiveRow.objects.count()
        checks["norm_routes"] = nr
        checks["norm_stops"] = ns
        checks["norm_calendars"] = nc
        checks["norm_calendar_dates"] = ncd
        checks["norm_trips"] = nt
        checks["norm_stop_times"] = nst
        checks["norm_vehicles"] = nv
        checks["norm_archive_rows"] = na

        if nr != 1:
            issues.append(f"Normalised routes: expected 1, got {nr}")
            passed = False
        if ns != 44:
            issues.append(f"Normalised stops: expected 44, got {ns}")
            passed = False
        if nc != 5:
            issues.append(f"Normalised calendars: expected 5, got {nc}")
            passed = False
        if ncd != 8:
            issues.append(f"Normalised calendar_dates: expected 8, got {ncd}")
            passed = False
        if nt != 1946:
            issues.append(f"Normalised trips: expected 1946, got {nt}")
            passed = False
        if nst != 34050:
            issues.append(f"Normalised stop_times: expected 34050, got {nst}")
            passed = False
        if na != 31998:
            issues.append(f"Archive rows: expected 31998, got {na}")
            passed = False
        if nv < 1:
            issues.append("No vehicles in normalised vehicle table")
            passed = False

        DATE_RANGE = [date_cls(2025, 12, 24) + timedelta(days=i) for i in range(5)]
        exp_trips = [446, 342, 454, 362, 342]
        exp_st = [7804, 5984, 7944, 6334, 5984]
        exp_pm = [22, 21, 30, 27, 21]
        checks["per_day"] = {}
        for i, d in enumerate(DATE_RANGE):
            active = self._active(d)
            dt_ids = set(Trip.objects.filter(
                service_id__in=active).values_list("trip_id", flat=True))
            n_trips = len(dt_ids)
            n_st = StopTime.objects.filter(trip_id__in=dt_ids).count()
            pm_trip_ids = set(StopTime.objects.filter(
                trip_id__in=dt_ids,
                departure_time__gte="24",
            ).values_list("trip_id", flat=True))
            checks["per_day"][d.isoformat()] = {
                "trips": n_trips, "stop_times": n_st,
                "post_midnight_trips": len(pm_trip_ids),
            }
            if n_trips != exp_trips[i]:
                issues.append(
                    f"{d}: expected {exp_trips[i]} trips, got {n_trips}")
                passed = False
            if n_st != exp_st[i]:
                issues.append(
                    f"{d}: expected {exp_st[i]} stop_times, got {n_st}")
                passed = False
            if len(pm_trip_ids) != exp_pm[i]:
                issues.append(
                    f"{d}: expected {exp_pm[i]} post-midnight trips, "
                    f"got {len(pm_trip_ids)}")
                passed = False

        exp_lamp = [7153, 5874, 7618, 5733, 5620]
        checks["lamp_per_day"] = {}
        for i, d in enumerate(DATE_RANGE):
            n = LegacyLampEvent.objects.filter(
                service_date=d.strftime("%Y%m%d")).count()
            checks["lamp_per_day"][d.isoformat()] = n
            if n != exp_lamp[i]:
                issues.append(
                    f"LAMP {d}: expected {exp_lamp[i]}, got {n}")
                passed = False

        xmas_add = CalendarDate.objects.filter(
            date="2025-12-25", exception_type=1).first()
        xmas_rem = CalendarDate.objects.filter(
            date="2025-12-25", exception_type=2).first()
        checks["xmas_add"] = xmas_add.service_id if xmas_add else None
        checks["xmas_rem"] = xmas_rem.service_id if xmas_rem else None
        if not xmas_add or not xmas_rem:
            issues.append("Missing Christmas Day calendar exception")
            passed = False

        pm_count = StopTime.objects.filter(
            departure_time__gte="24").count()
        checks["post_midnight_total"] = pm_count
        if pm_count < 1:
            issues.append("No post-midnight stop times preserved")
            passed = False

        bad_tr = Trip.objects.exclude(
            route_id__in=Route.objects.values("route_id")).count()
        bad_st_tr = StopTime.objects.exclude(
            trip_id__in=Trip.objects.values("trip_id")).count()
        bad_st_s = StopTime.objects.exclude(
            stop_id__in=Stop.objects.values("stop_id")).count()
        bad_veh = ArchiveRow.objects.exclude(
            vehicle_id__in=Vehicle.objects.values("vehicle_id")).count()
        checks["bad_trip_route_fk"] = bad_tr
        checks["bad_stop_trip_fk"] = bad_st_tr
        checks["bad_stop_stop_fk"] = bad_st_s
        checks["bad_archive_vehicle_fk"] = bad_veh
        if bad_tr or bad_st_tr or bad_st_s or bad_veh:
            issues.append("Broken foreign key references")
            passed = False

        n_matched = ArchiveRow.objects.filter(
            stop_time__isnull=False).count()
        n_unmatched = ArchiveRow.objects.filter(
            stop_time__isnull=True).count()
        checks["archive_matched"] = n_matched
        checks["archive_unmatched"] = n_unmatched
        if n_matched != 24153:
            issues.append(
                f"Archive matched: expected 24153, got {n_matched}")
            passed = False
        if n_unmatched != 7845:
            issues.append(
                f"Archive unmatched: expected 7845, got {n_unmatched}")
            passed = False

        try:
            v2_active = MigrationState.objects.get(
                key="v2_active").value == "1"
        except MigrationState.DoesNotExist:
            v2_active = False
        try:
            bf_done = MigrationState.objects.get(
                key="backfill_complete").value == "1"
        except MigrationState.DoesNotExist:
            bf_done = False
        checks["v2_active"] = v2_active
        checks["backfill_complete"] = bf_done

        dup_st = StopTime.objects.values(
            "trip_id", "stop_sequence").annotate(
            c=models.Count("id")).filter(c__gt=1).count()
        dup_le = LegacyLampEvent.objects.values(
            "service_date", "trip_id", "stop_id").annotate(
            c=models.Count("id")).filter(c__gt=1).count()
        checks["duplicate_stoptimes"] = dup_st
        checks["duplicate_lamp_events"] = dup_le
        if dup_st:
            issues.append(f"{dup_st} duplicate (trip, stop_sequence) pairs")
            passed = False
        if dup_le:
            issues.append(f"{dup_le} duplicate LAMP event keys")
            passed = False

        result = {"valid": passed, "issues": issues, "checks": checks}
        if json:
            import json as _json
            self.stdout.write(_json.dumps(result, indent=2))
        else:
            if passed:
                self.stdout.write(self.style.SUCCESS(
                    "All verification checks passed"))
            else:
                self.stderr.write("VERIFICATION FAILED:")
                for iss in issues:
                    self.stderr.write(f"  - {iss}")
                sys.exit(1)

    def _active(self, d):
        a = set()
        for c in Calendar.objects.all():
            if c.start_date <= d <= c.end_date:
                if getattr(c, WEEKDAYS[d.weekday()]):
                    a.add(c.service_id)
        for e in CalendarDate.objects.filter(date=d):
            if e.exception_type == 1:
                a.add(e.service_id)
            elif e.exception_type == 2:
                a.discard(e.service_id)
        return a
