"""Build an operational departure report for a stop and date."""

import json
import sys
from collections import Counter
from datetime import date as date_cls, datetime, timedelta, timezone

from django.core.management.base import BaseCommand

from schedule.models import (
    ArchiveRow, Calendar, CalendarDate, RunReview, StopTime,
    LegacyCalendar, LegacyCalendarDate, LegacyScheduleRow,
    LegacyLampEvent, MigrationState,
)

WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday",
            "friday", "saturday", "sunday"]
EST = timezone(timedelta(hours=-5))


class Command(BaseCommand):
    help = ("Export departure report: stop_id date [--basis civil|service] "
            "[--format json|csv] [--archive]\n"
            "Run-review report: --run-review [--date DATE] [--counts] "
            "[--format json|csv]")

    def add_arguments(self, parser):
        parser.add_argument("stop_id", nargs="?",
                            help="Stop identifier (required for departure/archive)")
        parser.add_argument("query_date", nargs="?",
                            help="Query date YYYY-MM-DD (required for departure/archive)")
        parser.add_argument("--basis", default="service",
                            choices=["service", "civil"])
        parser.add_argument("--format", default="json",
                            choices=["json", "csv"])
        parser.add_argument("--archive", action="store_true",
                            help="Show archive observed counts")
        parser.add_argument("--run-review", action="store_true",
                            help="Show run-review register decisions")
        parser.add_argument("--date",
                            help="Date filter for run-review (YYYY-MM-DD)")
        parser.add_argument("--counts", action="store_true",
                            help="Show counts grouped by date and status "
                                 "(with --run-review)")

    def handle(self, stop_id, query_date, basis, format, archive, run_review,
               date, counts, **options):
        if run_review:
            review_date = date or query_date
            self._run_review_report(format, review_date, counts)
            return

        if not stop_id or not query_date:
            self.stderr.write(
                "stop_id and query_date are required for departure/archive "
                "reporting. Use --run-review for the review register.")
            sys.exit(1)

        if archive:
            self._archive_report(stop_id, query_date, basis, format)
            return

        try:
            pd = date_cls.fromisoformat(query_date)
        except ValueError:
            self.stderr.write(f"Invalid date: {query_date}")
            sys.exit(1)

        use_legacy = True
        try:
            if MigrationState.objects.get(key="v2_active").value == "1":
                if StopTime.objects.count() > 0:
                    use_legacy = False
        except MigrationState.DoesNotExist:
            pass

        if use_legacy:
            if basis == "civil":
                deps = self._legacy_civil(pd, stop_id)
            else:
                deps = self._legacy_service(pd, stop_id)
        else:
            if basis == "civil":
                deps = self._civil(pd, stop_id)
            else:
                deps = self._service(pd, stop_id)

        if format == "json":
            self.stdout.write(json.dumps({
                "stop_id": stop_id,
                "date": query_date,
                "count": len(deps),
                "departures": deps,
            }, indent=2))
        else:
            self.stdout.write("trip_id,headsign,departure,service_id")
            for d in deps:
                self.stdout.write(
                    f"{d['trip_id']},{d['headsign']},"
                    f"{d['departure']},{d['service_id']}")

    def _run_review_report(self, format, review_date, counts):
        qs = RunReview.objects.all()
        if review_date:
            try:
                qd = date_cls.fromisoformat(review_date)
            except ValueError:
                self.stderr.write(f"Invalid date: {review_date}")
                sys.exit(1)
            qs = qs.filter(service_date=qd)

        qs = qs.order_by("service_date", "observed_trip_code")

        if counts:
            c = Counter()
            for rr in qs:
                c[(rr.service_date.isoformat(), rr.status)] += 1
            if format == "json":
                result = []
                for (sd, st), n in sorted(c.items()):
                    result.append({"service_date": sd, "status": st,
                                    "count": n})
                self.stdout.write(json.dumps({"run_review_counts": result},
                                              indent=2))
            else:
                self.stdout.write("service_date,status,count")
                for (sd, st), n in sorted(c.items()):
                    self.stdout.write(f"{sd},{st},{n}")
        else:
            if format == "json":
                decisions = []
                for rr in qs:
                    decisions.append({
                        "service_date": rr.service_date.isoformat(),
                        "observed_trip_code": rr.observed_trip_code,
                        "status": rr.status,
                        "published_trip_id": rr.published_trip_id,
                    })
                self.stdout.write(json.dumps({"run_review": decisions},
                                              indent=2))
            else:
                self.stdout.write(
                    "service_date,observed_trip_code,status,published_trip_id")
                for rr in qs:
                    self.stdout.write(
                        f"{rr.service_date.isoformat()},"
                        f"{rr.observed_trip_code},{rr.status},"
                        f"{rr.published_trip_id or ''}")

    def _est_from_epoch(self, epoch):
        if epoch is None:
            return None
        try:
            utc_dt = datetime.fromtimestamp(int(epoch), tz=timezone.utc)
            return utc_dt.astimezone(EST).date()
        except (OSError, ValueError, OverflowError):
            return None

    def _archive_report(self, stop_id, query_date, basis, format):
        try:
            pd = date_cls.fromisoformat(query_date)
        except ValueError:
            self.stderr.write(f"Invalid date: {query_date}")
            sys.exit(1)

        use_legacy = True
        try:
            if MigrationState.objects.get(key="v2_active").value == "1":
                if ArchiveRow.objects.count() > 0:
                    use_legacy = False
        except MigrationState.DoesNotExist:
            pass

        if use_legacy:
            if basis == "civil":
                raw_total = 0
                for le in LegacyLampEvent.objects.filter(
                        stop_id=stop_id):
                    ts = le.move_timestamp
                    if ts is None:
                        ts = le.stop_timestamp
                    if ts is not None:
                        civil = self._est_from_epoch(ts)
                        if civil == pd:
                            raw_total += 1
                if format == "json":
                    self.stdout.write(json.dumps({
                        "stop_id": stop_id,
                        "query_date": query_date,
                        "basis": "civil",
                        "raw_total": raw_total,
                    }, indent=2))
                else:
                    self.stdout.write(
                        "stop_id,query_date,basis,raw_total")
                    self.stdout.write(
                        f"{stop_id},{query_date},civil,{raw_total}")
            else:
                sd_int = pd.strftime("%Y%m%d")
                raw_total = LegacyLampEvent.objects.filter(
                    stop_id=stop_id, service_date=sd_int).count()
                if format == "json":
                    self.stdout.write(json.dumps({
                        "stop_id": stop_id,
                        "query_date": query_date,
                        "basis": "service",
                        "raw_total": raw_total,
                    }, indent=2))
                else:
                    self.stdout.write(
                        "stop_id,query_date,basis,raw_total")
                    self.stdout.write(
                        f"{stop_id},{query_date},service,{raw_total}")
            return

        if basis == "civil":
            raw_total = 0
            matched = 0
            for ar in ArchiveRow.objects.filter(stop_id=stop_id):
                ts = ar.move_timestamp
                if ts is None:
                    ts = ar.stop_timestamp
                if ts is not None:
                    civil = self._est_from_epoch(ts)
                    if civil == pd:
                        raw_total += 1
                        if ar.stop_time_id is not None:
                            matched += 1
            unmatched = raw_total - matched
        else:
            raw_total = ArchiveRow.objects.filter(
                stop_id=stop_id, service_date=pd).count()
            matched = ArchiveRow.objects.filter(
                stop_id=stop_id, service_date=pd,
                stop_time__isnull=False).count()
            unmatched = raw_total - matched

        if format == "json":
            self.stdout.write(json.dumps({
                "stop_id": stop_id,
                "query_date": query_date,
                "basis": basis,
                "raw_total": raw_total,
                "matched": matched,
                "unmatched": unmatched,
            }, indent=2))
        else:
            self.stdout.write(
                "stop_id,query_date,basis,raw_total,matched,unmatched")
            self.stdout.write(
                f"{stop_id},{query_date},{basis},{raw_total},"
                f"{matched},{unmatched}")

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

    def _civil_sort(self, d):
        t = d["departure"]
        h, m, s = (int(x) for x in t.split(":"))
        return (h % 24, m, s)

    def _service(self, sd, sid):
        a = self._active(sd)
        rows = (StopTime.objects
                .select_related("trip")
                .filter(stop_id=sid, trip__service_id__in=a)
                .order_by("departure_time"))
        return [{
            "trip_id": r.trip_id,
            "headsign": r.trip.trip_headsign,
            "departure": r.departure_time,
            "service_id": r.trip.service_id,
        } for r in rows]

    def _civil(self, cd, sid):
        ds = []
        seen = set()
        for sd in (cd, cd - timedelta(days=1)):
            a = self._active(sd)
            rows = (StopTime.objects
                    .select_related("trip")
                    .filter(stop_id=sid, trip__service_id__in=a)
                    .order_by("departure_time"))
            for r in rows:
                h = int(r.departure_time.split(":")[0])
                cd2 = sd + timedelta(days=h // 24)
                if cd2 == cd:
                    k = (r.trip_id, r.departure_time)
                    if k not in seen:
                        seen.add(k)
                        ds.append({
                            "trip_id": r.trip_id,
                            "headsign": r.trip.trip_headsign,
                            "departure": r.departure_time,
                            "service_id": r.trip.service_id,
                        })
        ds.sort(key=self._civil_sort)
        return ds

    def _legacy_active(self, d):
        ds = d.strftime("%Y%m%d")
        a = set()
        for c in LegacyCalendar.objects.all():
            start = date_cls.fromisoformat(c.start_date)
            end = date_cls.fromisoformat(c.end_date)
            if start <= d <= end:
                if getattr(c, WEEKDAYS[d.weekday()]) == "1":
                    a.add(c.service_id)
        for e in LegacyCalendarDate.objects.filter(date=ds):
            if e.exception_type == "1":
                a.add(e.service_id)
            elif e.exception_type == "2":
                a.discard(e.service_id)
        return a

    def _legacy_service(self, sd, sid):
        a = self._legacy_active(sd)
        rows = (LegacyScheduleRow.objects
                .filter(stop_id=sid, service_id__in=a)
                .order_by("departure_time"))
        return [{
            "trip_id": r.trip_id,
            "headsign": r.trip_headsign,
            "departure": r.departure_time,
            "service_id": r.service_id,
        } for r in rows]

    def _legacy_civil(self, cd, sid):
        ds = []
        seen = set()
        for sd in (cd, cd - timedelta(days=1)):
            a = self._legacy_active(sd)
            rows = (LegacyScheduleRow.objects
                    .filter(stop_id=sid, service_id__in=a)
                    .order_by("departure_time"))
            for r in rows:
                h = int(r.departure_time.split(":")[0])
                cd2 = sd + timedelta(days=h // 24)
                if cd2 == cd:
                    k = (r.trip_id, r.departure_time)
                    if k not in seen:
                        seen.add(k)
                        ds.append({
                            "trip_id": r.trip_id,
                            "headsign": r.trip_headsign,
                            "departure": r.departure_time,
                            "service_id": r.service_id,
                        })
        ds.sort(key=self._civil_sort)
        return ds
