"""Report point-in-time run-review and fleet-roster timeline data.

Modes:
  --run-review      Show run review timeline rows
  --fleet-roster    Show fleet roster timeline rows
  --as-of MINUTE    Snapshot state as of a specific minute epoch
  --service-date YYYY-MM-DD  Filter by service date
  --block BLOCK_ID  Filter by block id
  --format json|csv
  --counts          Show summary counts only

When using --as-of, blocks with no recorded change at or before that
minute default to vacant with empty vehicles. Runs with no recorded
change before that minute are not reported (unknown).
"""

import csv
import io
import json
import zipfile
import os
import sys
from collections import Counter, defaultdict
from datetime import date as date_cls, timedelta

from django.core.management.base import BaseCommand, CommandError

from schedule.models import (
    Calendar, CalendarDate, FleetRosterTimeline, RunReviewTimeline,
)

WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday",
            "friday", "saturday", "sunday"]
DAYS = [date_cls(2025, 12, 24) + timedelta(days=i) for i in range(5)]
ZIP_PATH = os.path.join(os.path.dirname(__file__), "..", "..", "..",
                        "mbta-redline-extract.zip")


class Command(BaseCommand):
    help = __doc__

    def add_arguments(self, parser):
        parser.add_argument(
            "--run-review", action="store_true",
            help="Show run review timeline rows",
        )
        parser.add_argument(
            "--fleet-roster", action="store_true",
            help="Show fleet roster timeline rows",
        )
        parser.add_argument(
            "--service-date",
            help="Filter by service date (YYYY-MM-DD)",
        )
        parser.add_argument(
            "--as-of", type=int,
            help="Snapshot state as of this minute epoch "
                 "(latest state at or before this minute)",
        )
        parser.add_argument(
            "--block",
            help="Filter by block_id",
        )
        parser.add_argument(
            "--format", default="json", choices=["json", "csv"],
        )
        parser.add_argument(
            "--counts", action="store_true",
            help="Show summary counts only",
        )

    def handle(self, run_review=False, fleet_roster=False,
               service_date=None, as_of=None, block=None,
               format="json", counts=False, **options):
        if not run_review and not fleet_roster:
            self.stderr.write(
                "Use --run-review and/or --fleet-roster to "
                "select output mode.")
            sys.exit(1)

        if counts:
            self._counts_report(run_review, fleet_roster,
                                service_date, format)
            return

        if as_of is not None:
            self._as_of_report(run_review, fleet_roster,
                               service_date, as_of, block, format)
            return

        self._full_report(run_review, fleet_roster,
                          service_date, block, format)

    def _full_report(self, run_review, fleet_roster,
                     service_date, block, format):
        rows = []

        if run_review:
            qs = RunReviewTimeline.objects.all().order_by(
                "service_date", "minute_epoch", "observed_trip_code")
            if service_date:
                qs = qs.filter(service_date=service_date)
            for r in qs:
                rows.append({
                    "type": "run_state",
                    "service_date": r.service_date.isoformat(),
                    "minute_epoch": r.minute_epoch,
                    "observed_trip_code": r.observed_trip_code,
                    "status": r.status,
                    "published_trip_id": r.published_trip_id,
                })

        if fleet_roster:
            qs = FleetRosterTimeline.objects.all().order_by(
                "service_date", "minute_epoch", "block_id")
            if service_date:
                qs = qs.filter(service_date=service_date)
            if block:
                qs = qs.filter(block_id=block)
            for r in qs:
                rows.append({
                    "type": "block_state",
                    "service_date": r.service_date.isoformat(),
                    "minute_epoch": r.minute_epoch,
                    "block_id": r.block_id,
                    "vehicles": json.loads(r.vehicles),
                    "vacancy_possible": r.vacancy_possible,
                })

        if format == "json":
            self.stdout.write(json.dumps(rows, indent=2))
        else:
            if run_review and fleet_roster:
                self.stderr.write(
                    "CSV only supports one report type. "
                    "Use separate invocations.")
                sys.exit(1)
            if not rows:
                return
            if run_review:
                self.stdout.write(
                    "service_date,minute_epoch,observed_trip_code,"
                    "status,published_trip_id")
                for r in rows:
                    self.stdout.write(
                        f"{r['service_date']},{r['minute_epoch']},"
                        f"{r['observed_trip_code']},{r['status']},"
                        f"{r['published_trip_id'] or ''}")
            else:
                self.stdout.write(
                    "service_date,minute_epoch,block_id,"
                    "vehicles,vacancy_possible")
                for r in rows:
                    veh_str = ";".join(r["vehicles"])
                    self.stdout.write(
                        f"{r['service_date']},{r['minute_epoch']},"
                        f"{r['block_id']},{veh_str},"
                        f"{r['vacancy_possible']}")

    def _as_of_report(self, run_review, fleet_roster,
                      service_date, as_of, block, format):
        """Return the last known decision, including undated reports only at close."""
        rows = []

        def latest(model, key):
            items = model.objects.all()
            if service_date:
                items = items.filter(service_date=service_date)
            if block and model is FleetRosterTimeline:
                items = items.filter(block_id=block)
            if as_of != -1:
                items = items.filter(minute_epoch__gte=0, minute_epoch__lte=as_of)
            result = {}
            for item in items:
                label = (item.service_date.isoformat(), getattr(item, key))
                before = result.get(label)
                # Undated observations are admitted after all dated observations.
                instant = (item.minute_epoch == -1, item.minute_epoch)
                if before is None or instant > (before.minute_epoch == -1, before.minute_epoch):
                    result[label] = item
            return result

        if run_review:
            for (day, code), item in sorted(latest(RunReviewTimeline, "observed_trip_code").items()):
                rows.append({"type": "run_state", "service_date": day,
                             "minute_epoch": item.minute_epoch, "observed_trip_code": code,
                             "status": item.status, "published_trip_id": item.published_trip_id})
        if fleet_roster:
            snapshot = latest(FleetRosterTimeline, "block_id")
            for day, bid in sorted(self._active_block_pairs()):
                if service_date and service_date != day or block and block != bid:
                    continue
                item = snapshot.get((day, bid))
                rows.append({"type": "block_state", "service_date": day, "block_id": bid,
                             "minute_epoch": item.minute_epoch if item else as_of,
                             "vehicles": json.loads(item.vehicles) if item else [],
                             "vacancy_possible": item.vacancy_possible if item else True})

        if format == "json":
            self.stdout.write(json.dumps(rows, indent=2))
        else:
            if run_review and fleet_roster:
                self.stderr.write(
                    "CSV only supports one report type. "
                    "Use separate invocations.")
                sys.exit(1)
            if not rows:
                return
            if run_review:
                self.stdout.write(
                    "service_date,minute_epoch,observed_trip_code,"
                    "status,published_trip_id")
                for r in rows:
                    self.stdout.write(
                        f"{r['service_date']},{r['minute_epoch']},"
                        f"{r['observed_trip_code']},{r['status']},"
                        f"{r['published_trip_id'] or ''}")
            else:
                self.stdout.write(
                    "service_date,minute_epoch,block_id,"
                    "vehicles,vacancy_possible")
                for r in rows:
                    veh_str = ";".join(r["vehicles"])
                    self.stdout.write(
                        f"{r['service_date']},{r['minute_epoch']},"
                        f"{r['block_id']},{veh_str},"
                        f"{r['vacancy_possible']}")

    def _counts_report(self, run_review, fleet_roster,
                       service_date, format):
        items = []
        if run_review:
            c = Counter()
            qs = RunReviewTimeline.objects.all()
            if service_date:
                qs = qs.filter(service_date=service_date)
            for r in qs:
                c[(r.service_date.isoformat(), "run_state")] += 1
            for (sd, t), n in sorted(c.items()):
                items.append({
                    "service_date": sd, "type": t, "count": n})
        if fleet_roster:
            c = Counter()
            qs = FleetRosterTimeline.objects.all()
            if service_date:
                qs = qs.filter(service_date=service_date)
            for r in qs:
                c[(r.service_date.isoformat(), "block_state")] += 1
            for (sd, t), n in sorted(c.items()):
                items.append({
                    "service_date": sd, "type": t, "count": n})
        if format == "json":
            self.stdout.write(json.dumps(
                {"timeline_counts": items}, indent=2))
        else:
            self.stdout.write("service_date,type,count")
            for item in items:
                self.stdout.write(
                    f"{item['service_date']},{item['type']},"
                    f"{item['count']}")

    def _active_block_pairs(self):
        pairs = set()
        if not os.path.exists(ZIP_PATH):
            return pairs
        norm_cals = {c.service_id: c for c in Calendar.objects.all()}
        norm_cds = list(CalendarDate.objects.all())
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
