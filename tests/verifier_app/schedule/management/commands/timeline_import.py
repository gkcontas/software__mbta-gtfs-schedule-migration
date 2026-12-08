"""Import point-in-time timeline manifest and replace timeline tables
atomically.

Manifest format (JSON lines, one object per line):

  Run state rows:
    {"type": "run_state", "service_date": "2025-12-24",
     "minute_epoch": 1735078500, "observed_trip_code": "73930489",
     "status": "recorded", "published_trip_id": "73930489"}

  Block state rows:
    {"type": "block_state", "service_date": "2025-12-24",
     "minute_epoch": 1735078500, "block_id": "S931_-1",
     "vehicles": ["V1","V2"], "vacancy_possible": true}

minute_epoch is the floored UTC epoch of observations revealed at that
minute. Use -1 for the final post-midnight close period introducing
observations that lack both move_timestamp and stop_timestamp.

A block absent from the manifest before a given minute is implicitly
vacant with no vehicles (the as-of report supplies this default).
A run absent from the manifest before a given minute is unknown.

Contract:
- No duplicate (service_date, minute_epoch, run/block) keys.
- Every run known to legacy_lamp_event must appear at its first
  observed minute with its complete state.
- status must be one of {recorded, supported, review}.
- published_trip_id is empty for review; non-empty for recorded and
  supported and must reference an existing schedule_trip.
- Import is transactional; on failure prior rows are preserved.
- Re-running the same manifest is idempotent.
"""

import json
import os
from datetime import date as date_cls

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from schedule.models import (
    LegacyLampEvent, RunReviewTimeline,
    FleetRosterTimeline, Trip,
)

VALID_STATUSES = {"recorded", "supported", "review"}


class Command(BaseCommand):
    help = __doc__

    def add_arguments(self, parser):
        parser.add_argument("manifest_file",
                            help="JSON lines timeline manifest")

    def handle(self, manifest_file, **options):
        (run_rows, block_rows) = self._read_manifest(manifest_file)
        self._validate(run_rows, block_rows)
        self._apply(run_rows, block_rows)

    def _read_manifest(self, path):
        required_run = {"service_date", "minute_epoch",
                        "observed_trip_code", "status",
                        "published_trip_id"}
        required_block = {"service_date", "minute_epoch",
                          "block_id", "vehicles", "vacancy_possible"}

        run_rows = []
        block_rows = []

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
                    if rtype == "run_state":
                        if not required_run.issubset(obj.keys()):
                            raise CommandError(
                                f"Line {lineno}: run_state row missing fields; "
                                f"need {sorted(required_run)}")
                        run_rows.append((
                            obj["service_date"],
                            int(obj["minute_epoch"]),
                            obj["observed_trip_code"],
                            obj["status"],
                            obj.get("published_trip_id") or None,
                            lineno,
                        ))
                    elif rtype == "block_state":
                        if not required_block.issubset(obj.keys()):
                            raise CommandError(
                                f"Line {lineno}: block_state row missing "
                                f"fields; need {sorted(required_block)}")
                        block_rows.append((
                            obj["service_date"],
                            int(obj["minute_epoch"]),
                            obj["block_id"],
                            json.dumps(sorted(obj["vehicles"])),
                            bool(obj["vacancy_possible"]),
                            lineno,
                        ))
                    else:
                        raise CommandError(
                            f"Line {lineno}: unknown type '{rtype}'; "
                            f"must be 'run_state' or 'block_state'")
        except (FileNotFoundError, OSError) as e:
            raise CommandError(f"Cannot read manifest: {e}")

        if not run_rows and not block_rows:
            raise CommandError("Manifest has no rows")

        return run_rows, block_rows

    def _validate(self, run_rows, block_rows):
        issues = []

        run_keys_seen = {}
        for r in run_rows:
            k = (r[0], r[1], r[2])
            if k in run_keys_seen:
                issues.append(
                    f"Duplicate run_state key: {k} "
                    f"(lines {run_keys_seen[k]}, {r[5]})")
            run_keys_seen[k] = r[5]

        block_keys_seen = {}
        for r in block_rows:
            k = (r[0], r[1], r[2])
            if k in block_keys_seen:
                issues.append(
                    f"Duplicate block_state key: {k} "
                    f"(lines {block_keys_seen[k]}, {r[5]})")
            block_keys_seen[k] = r[5]

        lamp_groups = set()
        for le in LegacyLampEvent.objects.all():
            sd = le.service_date
            if len(sd) == 8:
                sd = f"{sd[:4]}-{sd[4:6]}-{sd[6:]}"
            lamp_groups.add((sd, le.trip_id))

        existing_trips = set(Trip.objects.values_list("trip_id", flat=True))

        run_seen_obs = set()
        for r in run_rows:
            sd, me, oc, st, ptid, ln = r
            run_seen_obs.add((sd, oc))
            if st not in VALID_STATUSES:
                issues.append(
                    f"Line {ln}: invalid status '{st}'")
            if st in ("recorded", "supported"):
                if not ptid:
                    issues.append(
                        f"Line {ln}: status '{st}' requires "
                        f"published_trip_id")
                elif ptid not in existing_trips:
                    issues.append(
                        f"Line {ln}: published_trip_id '{ptid}' "
                        f"not in schedule_trip")
            if st == "review" and ptid:
                issues.append(
                    f"Line {ln}: status 'review' must have "
                    f"empty published_trip_id")

        missing_obs = lamp_groups - run_seen_obs
        if missing_obs:
            issues.append(
                f"Missing {len(missing_obs)} observed trip "
                f"codes from run_state. First: "
                f"{sorted(missing_obs)[:5]}")

        if issues:
            for iss in issues:
                self.stderr.write(iss)
            raise CommandError(
                f"Timeline manifest validation failed: "
                f"{len(issues)} issue(s).")

    def _apply(self, run_rows, block_rows):
        existing_runs = {}
        existing_blocks = {}
        if RunReviewTimeline.objects.exists():
            for rr in RunReviewTimeline.objects.all():
                existing_runs[(rr.service_date.isoformat(),
                                rr.minute_epoch,
                                rr.observed_trip_code)] = rr
        if FleetRosterTimeline.objects.exists():
            for fr in FleetRosterTimeline.objects.all():
                existing_blocks[(fr.service_date.isoformat(),
                                  fr.minute_epoch,
                                  fr.block_id)] = fr

        same = True
        for r in run_rows:
            k = (r[0], r[1], r[2])
            if k not in existing_runs:
                same = False
                break
            rr = existing_runs[k]
            if rr.status != r[3] or \
               (rr.published_trip_id or None) != (r[4] or None):
                same = False
                break
        if same:
            for r in block_rows:
                k = (r[0], r[1], r[2])
                if k not in existing_blocks:
                    same = False
                    break
                fr = existing_blocks[k]
                if fr.vehicles != r[3] or \
                   fr.vacancy_possible != r[4]:
                    same = False
                    break
        if same and \
           len(existing_runs) == len(run_rows) and \
           len(existing_blocks) == len(block_rows):
            self.stdout.write(self.style.SUCCESS(
                "Timeline already matches manifest (idempotent)."))
            return

        with transaction.atomic():
            RunReviewTimeline.objects.all().delete()
            FleetRosterTimeline.objects.all().delete()

            RunReviewTimeline.objects.bulk_create([
                RunReviewTimeline(
                    service_date=date_cls.fromisoformat(sd),
                    minute_epoch=me,
                    observed_trip_code=oc,
                    status=st,
                    published_trip_id=ptid,
                )
                for sd, me, oc, st, ptid, _ln in run_rows
            ], batch_size=2000)

            FleetRosterTimeline.objects.bulk_create([
                FleetRosterTimeline(
                    service_date=date_cls.fromisoformat(sd),
                    minute_epoch=me,
                    block_id=bid,
                    vehicles=vehs,
                    vacancy_possible=vac,
                )
                for sd, me, bid, vehs, vac, _ln in block_rows
            ], batch_size=2000)

        self.stdout.write(self.style.SUCCESS(
            f"Timeline imported: {len(run_rows)} run_state rows, "
            f"{len(block_rows)} block_state rows"))
