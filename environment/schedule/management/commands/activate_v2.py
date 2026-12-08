"""Activate v2: set the v2_active pointer in migration_state.

Requires backfill_complete, populated normalised tables, full
run-review register coverage, and completed fleet audit roster
covering all active (service_date, block_id) pairs from the GTFS.
After activation, the API and report commands use normalised tables.
"""

import csv
import io
import os
import sys
import zipfile
from datetime import date as date_cls, timedelta

from django.core.management.base import BaseCommand

from schedule.models import (
    BlockFleetRoster, Calendar, CalendarDate,
    LegacyLampEvent, MigrationState, RunReview, RunReviewTimeline, StopTime,
)

ZIP_PATH = os.path.join(
    os.path.dirname(__file__), "..", "..", "..", "mbta-redline-extract.zip"
)
WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday",
            "friday", "saturday", "sunday"]
DAYS = [date_cls(2025, 12, 24) + timedelta(days=i) for i in range(5)]


class Command(BaseCommand):
    help = "Activate v2 operation mode"

    def handle(self, **options):
        try:
            bf = MigrationState.objects.get(key="backfill_complete")
            if bf.value != "1":
                self.stderr.write(
                    "Backfill not complete. Run backfill first.")
                sys.exit(1)
        except MigrationState.DoesNotExist:
            self.stderr.write("Backfill not found. Run backfill first.")
            sys.exit(1)

        if StopTime.objects.count() < 1:
            self.stderr.write(
                "Normalised tables are empty. Run backfill first.")
            sys.exit(1)

        lamp_groups = set()
        for le in LegacyLampEvent.objects.all():
            sd = le.service_date
            if len(sd) == 8:
                sd = f"{sd[:4]}-{sd[4:6]}-{sd[6:]}"
            lamp_groups.add((sd, le.trip_id))

        review_groups = set()
        for rr in RunReview.objects.all():
            review_groups.add(
                (rr.service_date.isoformat(), rr.observed_trip_code))

        if review_groups != lamp_groups:
            missing = lamp_groups - review_groups
            extra = review_groups - lamp_groups
            msg = "Run review register does not match coverage. "
            if missing:
                msg += f"Missing {len(missing)} group(s). "
            if extra:
                msg += f"Extra {len(extra)} group(s). "
            msg += "Run run_review import first."
            self.stderr.write(msg)
            sys.exit(1)

        try:
            fa = MigrationState.objects.get(key="fleet_audit_complete")
            if fa.value != "1":
                self.stderr.write(
                    "Fleet audit not complete. Run fleet_audit import first.")
                sys.exit(1)
        except MigrationState.DoesNotExist:
            self.stderr.write(
                "Fleet audit not found. Run fleet_audit import first.")
            sys.exit(1)

        if BlockFleetRoster.objects.count() < 1:
            self.stderr.write(
                "Fleet roster is empty. Run fleet_audit import first.")
            sys.exit(1)

        roster_keys = set()
        for r in BlockFleetRoster.objects.all():
            roster_keys.add((r.service_date.isoformat(), r.block_id))

        active_block_pairs = self._active_block_pairs()
        if roster_keys != active_block_pairs:
            missing = active_block_pairs - roster_keys
            extra = roster_keys - active_block_pairs
            msg = "Fleet roster does not match active day/block coverage. "
            if missing:
                msg += f"Missing {len(missing)} pair(s). "
            if extra:
                msg += f"Extra {len(extra)} pair(s). "
            self.stderr.write(msg)
            sys.exit(1)

        timeline_groups = {
            (day.isoformat(), code)
            for day, code in RunReviewTimeline.objects.values_list(
                "service_date", "observed_trip_code").distinct()
        }
        if timeline_groups != review_groups:
            self.stderr.write("Import the trip decision history before activation.")
            sys.exit(1)

        try:
            state = MigrationState.objects.get(key="v2_active")
            if state.value == "1":
                self.stdout.write("v2 is already active.")
                return
            state.value = "1"
            state.save()
        except MigrationState.DoesNotExist:
            MigrationState.objects.create(key="v2_active", value="1")

        self.stdout.write(self.style.SUCCESS(
            "v2 activated. API and report now use normalised tables."))

    def _active_block_pairs(self):
        pairs = set()
        norm_cals = {c.service_id: c for c in Calendar.objects.all()}
        norm_cds = list(CalendarDate.objects.all())
        if not os.path.exists(ZIP_PATH):
            return pairs
        with zipfile.ZipFile(ZIP_PATH) as z:
            with z.open("trips.txt") as f:
                trips = list(csv.DictReader(io.TextIOWrapper(f)))
        trip_block = {t["trip_id"]: t.get("block_id", "")
                      for t in trips if t.get("block_id")}
        trip_svc = {t["trip_id"]: t["service_id"] for t in trips}

        for d in DAYS:
            a = set()
            for svc_id, cal in norm_cals.items():
                if cal.start_date <= d <= cal.end_date:
                    if getattr(cal, WEEKDAYS[d.weekday()]):
                        a.add(svc_id)
            for cd in norm_cds:
                if cd.date == d:
                    if cd.exception_type == 1:
                        a.add(cd.service_id)
                    elif cd.exception_type == 2:
                        a.discard(cd.service_id)
            for tid, bid in trip_block.items():
                if trip_svc.get(tid) in a:
                    pairs.add((d.isoformat(), bid))
        return pairs
