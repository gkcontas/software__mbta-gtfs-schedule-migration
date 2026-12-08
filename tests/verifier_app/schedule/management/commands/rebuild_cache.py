"""Rebuild v2 operational cache for Dec 25-28.

Populates:
  - archive_departure_cache_v2 (service-date schedule departures)
  - archive_civil_cache_v2 (civil-date schedule departures)
  - archive_summary_cache (observed event counts per stop per date,
    on both service and civil bases, from ArchiveRow data)

Departure caches use only scheduled stop IDs from StopTime.
Archive summary cache uses the union of scheduled stop IDs and
all LAMP source stop IDs present in the archive.

Requires backfill to be complete.
"""

import sys
from datetime import date, datetime, timedelta, timezone

from django.core.management.base import BaseCommand
from django.db import transaction

from schedule.models import (
    ArchiveCivilCacheV2, ArchiveDepartureCacheV2, ArchiveRow,
    ArchiveSummaryCache, Calendar, CalendarDate, MigrationState,
    StopTime,
)

WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday",
            "friday", "saturday", "sunday"]

CACHE_DATE_RANGE = [
    date(2025, 12, 25),
    date(2025, 12, 26),
    date(2025, 12, 27),
    date(2025, 12, 28),
]
EST = timezone(timedelta(hours=-5))


def _active(d):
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


def _est_from_epoch(epoch):
    if epoch is None:
        return None
    try:
        utc_dt = datetime.fromtimestamp(int(epoch), tz=timezone.utc)
        est_dt = utc_dt.astimezone(EST)
        return est_dt.date()
    except (OSError, ValueError, OverflowError):
        return None


class Command(BaseCommand):
    help = "Rebuild v2 departure and archive summary caches for Dec 25-28"

    def handle(self, **options):
        try:
            state = MigrationState.objects.get(key="backfill_complete")
            if state.value != "1":
                self.stderr.write("Backfill not complete.")
                sys.exit(1)
        except MigrationState.DoesNotExist:
            self.stderr.write("Backfill not complete.")
            sys.exit(1)

        if StopTime.objects.count() == 0:
            self.stderr.write("Normalised tables empty.")
            sys.exit(1)

        scheduled_stop_ids = sorted(
            StopTime.objects.values_list("stop_id", flat=True)
            .distinct())

        archive_stop_ids = sorted(
            ArchiveRow.objects.values_list("stop_id", flat=True)
            .distinct())

        all_archive_stop_ids = sorted(
            set(scheduled_stop_ids) | set(archive_stop_ids))

        with transaction.atomic():
            ArchiveDepartureCacheV2.objects.all().delete()
            ArchiveCivilCacheV2.objects.all().delete()
            ArchiveSummaryCache.objects.all().delete()

            for pid in scheduled_stop_ids:
                for d in CACHE_DATE_RANGE:
                    active = _active(d)
                    deps = (StopTime.objects
                            .select_related("trip")
                            .filter(stop_id=pid,
                                    trip__service_id__in=active)
                            .order_by("departure_time"))
                    for st in deps:
                        ArchiveDepartureCacheV2.objects.create(
                            stop_id=pid,
                            service_date=d,
                            departure_time=st.departure_time,
                            trip_id=st.trip_id,
                            trip_headsign=st.trip.trip_headsign,
                            service_id=st.trip.service_id,
                        )

                    civil_deps = self._civil_deps(d, pid)
                    for dep in civil_deps:
                        ArchiveCivilCacheV2.objects.create(
                            stop_id=pid,
                            civil_date=d,
                            departure_time=dep["departure_time"],
                            trip_id=dep["trip_id"],
                            trip_headsign=dep["headsign"],
                            service_id=dep["service_id"],
                            service_date=dep["service_date"],
                        )

            for pid in all_archive_stop_ids:
                all_rows_for_pid = list(ArchiveRow.objects.filter(
                    stop_id=pid))
                for d in CACHE_DATE_RANGE:
                    rows = [r for r in all_rows_for_pid
                            if r.service_date == d]
                    raw_total = len(rows)
                    matched = sum(
                        1 for r in rows
                        if r.stop_time_id is not None)
                    unmatched = raw_total - matched

                    ArchiveSummaryCache.objects.create(
                        stop_id=pid,
                        basis="service",
                        query_date=d,
                        raw_total=raw_total,
                        matched=matched,
                        unmatched=unmatched,
                    )

                    raw_total_civil = 0
                    matched_civil = 0
                    for ar in all_rows_for_pid:
                        civil = _est_from_epoch(
                            ar.move_timestamp if ar.move_timestamp is not None
                            else ar.stop_timestamp)
                        if civil == d:
                            raw_total_civil += 1
                            if ar.stop_time_id is not None:
                                matched_civil += 1
                    unmatched_civil = raw_total_civil - matched_civil

                    ArchiveSummaryCache.objects.create(
                        stop_id=pid,
                        basis="civil",
                        query_date=d,
                        raw_total=raw_total_civil,
                        matched=matched_civil,
                        unmatched=unmatched_civil,
                    )

        self.stdout.write(self.style.SUCCESS(
            f"Cache rebuilt: "
            f"{ArchiveDepartureCacheV2.objects.count()} service-date rows, "
            f"{ArchiveCivilCacheV2.objects.count()} civil-date rows, "
            f"{ArchiveSummaryCache.objects.count()} summary rows"))

    def _civil_deps(self, cd, pid):
        deps = []
        seen = set()
        for sd in (cd, cd - timedelta(days=1)):
            active = _active(sd)
            rows = (StopTime.objects
                    .select_related("trip")
                    .filter(stop_id=pid, trip__service_id__in=active)
                    .order_by("departure_time"))
            for st in rows:
                h = int(st.departure_time.split(":")[0])
                cd2 = sd + timedelta(days=h // 24)
                if cd2 == cd:
                    key = (st.trip_id, st.departure_time)
                    if key not in seen:
                        seen.add(key)
                        deps.append({
                            "trip_id": st.trip_id,
                            "headsign": st.trip.trip_headsign,
                            "departure_time": st.departure_time,
                            "service_id": st.trip.service_id,
                            "service_date": sd,
                        })
        deps.sort(key=lambda d: (
            int(d["departure_time"].split(":")[0]) % 24,
            int(d["departure_time"].split(":")[1]),
            int(d["departure_time"].split(":")[2]),
        ))
        return deps
