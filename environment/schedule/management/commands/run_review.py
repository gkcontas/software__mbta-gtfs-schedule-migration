"""Import operator run-review decisions from a CSV manifest and
replace the run_review register atomically.

CSV format (required header):
  service_date        -- YYYY-MM-DD (the LAMP service day)
  observed_trip_code  -- trip_id as observed in LAMP events
  status              -- one of: recorded, supported, review
  published_trip_id   -- matching published trip_id; empty for review

Contract enforced by the importer:
- Exactly one row per (service_date, observed_trip_code) known to
  legacy_lamp_event.  No duplicate keys, no fabricated keys, no
  missing keys.
- status must be one of {recorded, supported, review}.
- Rows with status 'recorded' or 'supported' must supply a non-empty
  published_trip_id that exists in schedule_trip.
- Rows with status 'recorded' must have published_trip_id equal to
  observed_trip_code.
- On each service day a published trip may be claimed at most once.
- The import is transactional: on any validation failure the existing
  register rows are preserved unchanged.
- Running the same manifest twice is a no-op.  Running a different
  valid manifest replaces all rows atomically.
"""

import csv
import sys

from collections import defaultdict

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from schedule.models import LegacyLampEvent, RunReview, Trip

VALID_STATUSES = {"recorded", "supported", "review"}
REQUIRED_COLS = {"service_date", "observed_trip_code",
                 "status", "published_trip_id"}


class Command(BaseCommand):
    help = __doc__

    def add_arguments(self, parser):
        parser.add_argument(
            "manifest_file",
            help="CSV with columns: "
                 "service_date,observed_trip_code,status,published_trip_id",
        )

    def handle(self, manifest_file, **options):
        rows = self._read_manifest(manifest_file)
        lamp_keys = self._lamp_key_set()
        existing_trips = set(Trip.objects.values_list("trip_id", flat=True))

        issues = self._validate(rows, lamp_keys, existing_trips)
        if issues:
            for iss in issues:
                self.stderr.write(iss)
            raise CommandError(
                f"Manifest validation failed: {len(issues)} issue(s). "
                f"Register unchanged.")

        self._apply(rows)

    # -----------------------------------------------------------------

    def _read_manifest(self, path):
        try:
            with open(path, newline="") as f:
                raw_lines = [l.rstrip("\n") for l in f]
        except (FileNotFoundError, OSError) as e:
            raise CommandError(f"Cannot read manifest: {e}")

        if not raw_lines:
            raise CommandError("Manifest is empty")
        if len(raw_lines) < 2:
            raise CommandError("Manifest must have a header and at least one row")

        raw_header = next(csv.reader([raw_lines[0]]))
        if len(raw_header) != 4:
            raise CommandError(
                f"Manifest header must have exactly 4 columns. "
                f"Got {len(raw_header)}: {','.join(raw_header)}")
        if len(set(raw_header)) != len(raw_header):
            raise CommandError(
                f"Manifest header has duplicate column names: "
                f"{','.join(raw_header)}")

        cols = set(raw_header)
        if not REQUIRED_COLS.issubset(cols):
            raise CommandError(
                "Manifest must have columns: "
                + ",".join(sorted(REQUIRED_COLS))
                + f". Got: {','.join(raw_header)}")
        extra = cols - REQUIRED_COLS
        if extra:
            raise CommandError(
                f"Unexpected columns: {','.join(sorted(extra))}")

        try:
            reader = csv.DictReader(raw_lines)
        except csv.Error as e:
            raise CommandError(f"Cannot parse manifest: {e}")

        rows = []
        for i, row in enumerate(reader, start=2):
            raw = next(csv.reader([raw_lines[i - 1]]))
            if len(raw) != 4:
                raise CommandError(
                    f"Line {i}: expected 4 fields, got {len(raw)}")
            rows.append({
                "service_date": (row.get("service_date") or "").strip(),
                "observed_trip_code": (row.get("observed_trip_code")
                                       or "").strip(),
                "status": (row.get("status") or "").strip(),
                "published_trip_id": (row.get("published_trip_id")
                                      or "").strip(),
                "_line": i,
            })
        if not rows:
            raise CommandError("Manifest has no data rows")
        return rows

    def _lamp_key_set(self):
        keys = set()
        for le in LegacyLampEvent.objects.all():
            sd = le.service_date
            if len(sd) == 8:
                sd = f"{sd[:4]}-{sd[4:6]}-{sd[6:]}"
            keys.add((sd, le.trip_id))
        return keys

    def _validate(self, rows, lamp_keys, existing_trips):
        issues = []

        duplicates = set()
        keys_seen = set()
        for r in rows:
            key = (r["service_date"], r["observed_trip_code"])
            if key in keys_seen:
                duplicates.add(key)
            keys_seen.add(key)
        for key in duplicates:
            lines = [str(r["_line"]) for r in rows
                     if (r["service_date"], r["observed_trip_code"]) == key]
            issues.append(
                f"Duplicate key {key} on lines {', '.join(lines)}")

        csv_keys = set(keys_seen)

        missing = sorted(lamp_keys - csv_keys)
        if missing:
            shown = missing[:5]
            msg = (f"Missing {len(missing)} LAMP (service_date, trip_id) "
                   f"pairs. First: {shown}")
            if len(missing) > 5:
                msg += f" ... and {len(missing) - 5} more"
            issues.append(msg)

        extra = sorted(csv_keys - lamp_keys)
        if extra:
            shown = extra[:5]
            msg = (f"{len(extra)} keys not in LAMP. First: {shown}")
            if len(extra) > 5:
                msg += f" ... and {len(extra) - 5} more"
            issues.append(msg)

        if len(csv_keys) != len(lamp_keys):
            issues.append(
                f"Count mismatch: manifest {len(csv_keys)} keys, "
                f"LAMP {len(lamp_keys)} keys")

        for r in rows:
            ln = r["_line"]
            st = r["status"]
            ptid = r["published_trip_id"]
            oc = r["observed_trip_code"]

            if st not in VALID_STATUSES:
                issues.append(
                    f"Line {ln}: invalid status '{st}' "
                    f"(allowed: {','.join(sorted(VALID_STATUSES))})")
                continue

            if st in ("recorded", "supported"):
                if not ptid:
                    issues.append(
                        f"Line {ln}: status '{st}' requires "
                        f"non-empty published_trip_id")
                    continue
                if ptid not in existing_trips:
                    issues.append(
                        f"Line {ln}: published_trip_id '{ptid}' "
                        f"does not exist in schedule_trip")

                if st == "recorded" and ptid != oc:
                    issues.append(
                        f"Line {ln}: status 'recorded' requires "
                        f"published_trip_id == observed_trip_code "
                        f"(got '{ptid}' vs '{oc}')")

            if st == "review":
                if ptid:
                    issues.append(
                        f"Line {ln}: status 'review' must have "
                        f"empty published_trip_id (got '{ptid}')")

        if issues:
            return issues

        assignment_counts = defaultdict(lambda: defaultdict(int))
        for r in rows:
            ptid = r["published_trip_id"]
            sd = r["service_date"]
            if ptid:
                assignment_counts[sd][ptid] += 1

        for sd, ptids in assignment_counts.items():
            for ptid, cnt in ptids.items():
                if cnt > 1:
                    lines = [str(r["_line"]) for r in rows
                             if r["service_date"] == sd
                             and r["published_trip_id"] == ptid]
                    issues.append(
                        f"Published trip '{ptid}' claimed {cnt} times "
                        f"on {sd} (lines {', '.join(lines)}). "
                        f"Each published trip may be claimed at most "
                        f"once per day.")

        return issues

    def _apply(self, rows):
        existing = {}
        if RunReview.objects.exists():
            for rr in RunReview.objects.all():
                existing[(rr.service_date.isoformat(),
                           rr.observed_trip_code)] = rr

        same = True
        for r in rows:
            key = (r["service_date"], r["observed_trip_code"])
            ptid = r["published_trip_id"]
            if key not in existing:
                same = False
                break
            rr = existing[key]
            if rr.status != r["status"]:
                same = False
                break
            if (rr.published_trip_id or "") != (ptid or ""):
                same = False
                break

        if same and len(existing) == len(rows):
            self.stdout.write(self.style.SUCCESS(
                "Register already matches manifest (idempotent)."))
            return

        with transaction.atomic():
            RunReview.objects.all().delete()
            objs = []
            for r in rows:
                objs.append(RunReview(
                    service_date=r["service_date"],
                    observed_trip_code=r["observed_trip_code"],
                    status=r["status"],
                    published_trip_id=(r["published_trip_id"] or None),
                ))
            RunReview.objects.bulk_create(objs, batch_size=1000)

        self.stdout.write(self.style.SUCCESS(
            f"Run review register replaced: "
            f"{RunReview.objects.count()} rows"))
