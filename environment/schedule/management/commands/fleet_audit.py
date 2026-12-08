"""Import fleet audit roster and exceptions registers from a
candidate-supplied JSON lines manifest, and report stored results.

The command is rerunnable: each import replaces all rows atomically.

Manifest format (JSON lines, one object per line):
  {"type": "roster", "service_date": "2025-12-24", "block_id": "S931_-1",
   "vehicles": ["V1","V2"], "vacancy_possible": true}
  {"type": "exception", "service_date": "2025-12-24",
   "block_id": "S931_-1", "withdrawn_observed_code": "73930489",
   "alternative_vehicles": ["V1"], "vacancy_possible": false}

Report mode (--run-roster, --withdrawal-report, --format json|csv)
lists the stored audit rows.
"""

import json
import sys
from datetime import date as date_cls
from collections import Counter

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from schedule.models import (
    BlockFleetRoster, FleetRosterException, MigrationState,
)


class Command(BaseCommand):
    help = __doc__

    def add_arguments(self, parser):
        parser.add_argument(
            "manifest_file", nargs="?",
            help="JSON lines manifest with roster and exception rows",
        )
        parser.add_argument(
            "--run-roster", action="store_true",
            help="Report block fleet roster rows",
        )
        parser.add_argument(
            "--withdrawal-report", action="store_true",
            help="Report fleet roster exception rows",
        )
        parser.add_argument(
            "--date", help="Filter by service date (YYYY-MM-DD)",
        )
        parser.add_argument(
            "--block", help="Filter by block_id",
        )
        parser.add_argument(
            "--format", default="json", choices=["json", "csv"],
        )
        parser.add_argument(
            "--counts", action="store_true",
            help="Show summary counts only",
        )

    def handle(self, manifest_file=None, run_roster=False,
               withdrawal_report=False, date=None, block=None,
               format="json", counts=False, **options):

        if run_roster or withdrawal_report:
            self._report(run_roster, withdrawal_report,
                         date, block, format, counts)
            return

        if not manifest_file:
            self.stderr.write(
                "Provide a manifest file, or use --run-roster / "
                "--withdrawal-report to view stored results.")
            sys.exit(1)

        records = self._read_manifest(manifest_file)
        self._apply(records)

    def _read_manifest(self, path):
        required_roster = {"service_date", "block_id", "vehicles",
                            "vacancy_possible"}
        required_exception = {"service_date", "block_id",
                               "withdrawn_observed_code",
                               "alternative_vehicles", "vacancy_possible"}

        roster_rows = []
        exception_rows = []

        try:
            with open(path) as f:
                for lineno, line in enumerate(f, 1):
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        obj = json.loads(line)
                    except json.JSONDecodeError as e:
                        raise CommandError(
                            f"Line {lineno}: invalid JSON: {e}")

                    rtype = obj.get("type", "")
                    if rtype == "roster":
                        if not required_roster.issubset(obj.keys()):
                            raise CommandError(
                                f"Line {lineno}: roster row missing fields; "
                                f"need {sorted(required_roster)}")
                        roster_rows.append((
                            obj["service_date"],
                            obj["block_id"],
                            json.dumps(sorted(obj["vehicles"])),
                            bool(obj["vacancy_possible"]),
                            lineno,
                        ))
                    elif rtype == "exception":
                        if not required_exception.issubset(obj.keys()):
                            raise CommandError(
                                f"Line {lineno}: exception row missing fields; "
                                f"need {sorted(required_exception)}")
                        exception_rows.append((
                            obj["service_date"],
                            obj["block_id"],
                            obj["withdrawn_observed_code"],
                            json.dumps(sorted(obj["alternative_vehicles"])),
                            bool(obj["vacancy_possible"]),
                            lineno,
                        ))
                    else:
                        raise CommandError(
                            f"Line {lineno}: unknown type '{rtype}'; "
                            f"must be 'roster' or 'exception'")
        except (FileNotFoundError, OSError) as e:
            raise CommandError(f"Cannot read manifest: {e}")

        if not roster_rows:
            raise CommandError("Manifest has no roster rows")

        roster_keys = {(r[0], r[1]) for r in roster_rows}
        if len(roster_keys) != len(roster_rows):
            dups = Counter((r[0], r[1]) for r in roster_rows)
            dup_keys = [k for k, v in dups.items() if v > 1]
            raise CommandError(
                f"Duplicate roster keys: {dup_keys[:5]}")

        exception_keys = set()
        for r in exception_rows:
            k = (r[0], r[1], r[2])
            if k in exception_keys:
                raise CommandError(
                    f"Duplicate exception key: {k}")
            exception_keys.add(k)

        self._roster_count = len(roster_rows)
        self._exception_count = len(exception_rows)
        return (roster_rows, exception_rows)

    def _apply(self, records):
        roster_rows, exception_rows = records

        with transaction.atomic():
            BlockFleetRoster.objects.all().delete()
            FleetRosterException.objects.all().delete()

            BlockFleetRoster.objects.bulk_create(
                BlockFleetRoster(
                    service_date=date_cls.fromisoformat(sd),
                    block_id=bid,
                    vehicles=vehs,
                    vacancy_possible=vac,
                )
                for sd, bid, vehs, vac, _ln in roster_rows
            )

            FleetRosterException.objects.bulk_create(
                FleetRosterException(
                    service_date=date_cls.fromisoformat(sd),
                    block_id=bid,
                    withdrawn_observed_code=woc,
                    alternative_vehicles=vehs,
                    vacancy_possible=vac,
                )
                for sd, bid, woc, vehs, vac, _ln in exception_rows
            )

            MigrationState.objects.update_or_create(
                key="fleet_audit_complete", defaults={"value": "1"})

        self.stdout.write(self.style.SUCCESS(
            f"Fleet audit imported: {self._roster_count} roster rows, "
            f"{self._exception_count} exception rows"))

    def _report(self, run_roster, withdrawal_report,
                date_str, block_str, format, counts):
        if counts:
            self._report_counts(run_roster, withdrawal_report, format)
            return

        rows = []
        if run_roster:
            qs = BlockFleetRoster.objects.all().order_by(
                "service_date", "block_id")
            if date_str:
                qs = qs.filter(service_date=date_cls.fromisoformat(date_str))
            if block_str:
                qs = qs.filter(block_id=block_str)
            for r in qs:
                rows.append({
                    "type": "roster",
                    "service_date": r.service_date.isoformat(),
                    "block_id": r.block_id,
                    "vehicles": json.loads(r.vehicles),
                    "vacancy_possible": r.vacancy_possible,
                })

        if withdrawal_report:
            qs = FleetRosterException.objects.all().order_by(
                "service_date", "block_id", "withdrawn_observed_code")
            if date_str:
                qs = qs.filter(service_date=date_cls.fromisoformat(date_str))
            if block_str:
                qs = qs.filter(block_id=block_str)
            for r in qs:
                rows.append({
                    "type": "exception",
                    "service_date": r.service_date.isoformat(),
                    "block_id": r.block_id,
                    "withdrawn_observed_code": r.withdrawn_observed_code,
                    "alternative_vehicles": json.loads(
                        r.alternative_vehicles),
                    "vacancy_possible": r.vacancy_possible,
                })

        if format == "json":
            self.stdout.write(json.dumps(rows, indent=2))
        else:
            if run_roster and withdrawal_report:
                raise CommandError(
                    "CSV output only supported for one report type at a time")
            if not rows:
                return
            if run_roster:
                self.stdout.write(
                    "service_date,block_id,vehicles,vacancy_possible")
                for r in rows:
                    veh_str = ";".join(r["vehicles"])
                    self.stdout.write(
                        f"{r['service_date']},{r['block_id']},"
                        f"{veh_str},{r['vacancy_possible']}")
            else:
                self.stdout.write(
                    "service_date,block_id,withdrawn_observed_code,"
                    "alternative_vehicles,vacancy_possible")
                for r in rows:
                    veh_str = ";".join(r["alternative_vehicles"])
                    self.stdout.write(
                        f"{r['service_date']},{r['block_id']},"
                        f"{r['withdrawn_observed_code']},"
                        f"{veh_str},{r['vacancy_possible']}")

    def _report_counts(self, run_roster, withdrawal_report, format):
        items = []
        if run_roster:
            c = Counter()
            for r in BlockFleetRoster.objects.all():
                c[(r.service_date.isoformat(), "roster")] += 1
            for (sd, t), n in sorted(c.items()):
                items.append({
                    "service_date": sd, "type": t, "count": n})
        if withdrawal_report:
            c = Counter()
            for r in FleetRosterException.objects.all():
                c[(r.service_date.isoformat(), "exception")] += 1
            for (sd, t), n in sorted(c.items()):
                items.append({
                    "service_date": sd, "type": t, "count": n})
        if format == "json":
            self.stdout.write(json.dumps(
                {"fleet_audit_counts": items}, indent=2))
        else:
            self.stdout.write("service_date,type,count")
            for item in items:
                self.stdout.write(
                    f"{item['service_date']},{item['type']},"
                    f"{item['count']}")
