import json
from datetime import date, datetime, timedelta, timezone

from django.http import JsonResponse
from django.views.decorators.http import require_GET

from .models import (
    ArchiveCivilCacheV2, ArchiveDepartureCacheV2, ArchiveRow,
    ArchiveSummaryCache, Calendar, CalendarDate, Stop, StopTime, Trip,
    LegacyCalendar, LegacyCalendarDate, LegacyScheduleRow,
    LegacyLampEvent, MigrationState,
)

WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday",
            "friday", "saturday", "sunday"]
EST = timezone(timedelta(hours=-5))
EDT = timezone(timedelta(hours=-4))


def _v2_active():
    try:
        return MigrationState.objects.get(key="v2_active").value == "1"
    except MigrationState.DoesNotExist:
        return False


def _norm_active(d):
    active = set()
    for cal in Calendar.objects.all():
        if cal.start_date <= d <= cal.end_date:
            if getattr(cal, WEEKDAYS[d.weekday()]):
                active.add(cal.service_id)
    for exc in CalendarDate.objects.filter(date=d):
        if exc.exception_type == 1:
            active.add(exc.service_id)
        elif exc.exception_type == 2:
            active.discard(exc.service_id)
    return active


def _norm_service_deps(d, stop_id):
    active = _norm_active(d)
    rows = (StopTime.objects
            .select_related("trip", "stop")
            .filter(stop_id=stop_id, trip__service_id__in=active)
            .order_by("departure_time"))
    return [{
        "trip_id": st.trip_id,
        "headsign": st.trip.trip_headsign,
        "departure_time": st.departure_time,
        "service_id": st.trip.service_id,
    } for st in rows]


def _civil_sort_key(dep):
    t = dep["departure_time"]
    h, m, s = (int(x) for x in t.split(":"))
    return (h % 24, m, s)


def _norm_civil_deps(d, stop_id):
    deps = []
    seen = set()
    for sd in (d, d - timedelta(days=1)):
        active = _norm_active(sd)
        rows = (StopTime.objects
                .select_related("trip", "stop")
                .filter(stop_id=stop_id, trip__service_id__in=active)
                .order_by("departure_time"))
        for st in rows:
            h = int(st.departure_time.split(":")[0])
            cd = sd + timedelta(days=h // 24)
            if cd == d:
                key = (st.trip_id, st.departure_time)
                if key not in seen:
                    seen.add(key)
                    deps.append({
                        "trip_id": st.trip_id,
                        "headsign": st.trip.trip_headsign,
                        "departure_time": st.departure_time,
                        "service_id": st.trip.service_id,
                    })
    deps.sort(key=_civil_sort_key)
    return deps


def _cached_service_deps(d, stop_id):
    if not ArchiveDepartureCacheV2.objects.filter(
            stop_id=stop_id, service_date=d).exists():
        return None
    rows = (ArchiveDepartureCacheV2.objects
            .filter(stop_id=stop_id, service_date=d)
            .order_by("departure_time"))
    return [{"trip_id": r.trip_id, "headsign": r.trip_headsign,
             "departure_time": r.departure_time, "service_id": r.service_id}
            for r in rows]


def _cached_civil_deps(d, stop_id):
    if not ArchiveCivilCacheV2.objects.filter(
            stop_id=stop_id, civil_date=d).exists():
        return None
    rows = (ArchiveCivilCacheV2.objects
            .filter(stop_id=stop_id, civil_date=d)
            .order_by("departure_time"))
    return [{"trip_id": r.trip_id, "headsign": r.trip_headsign,
             "departure_time": r.departure_time, "service_id": r.service_id}
            for r in rows]


def _legacy_active(d):
    ds = d.strftime("%Y%m%d")
    active = set()
    for cal in LegacyCalendar.objects.all():
        start = date.fromisoformat(cal.start_date)
        end = date.fromisoformat(cal.end_date)
        if start <= d <= end:
            if getattr(cal, WEEKDAYS[d.weekday()]) == "1":
                active.add(cal.service_id)
    for exc in LegacyCalendarDate.objects.filter(date=ds):
        if exc.exception_type == "1":
            active.add(exc.service_id)
        elif exc.exception_type == "2":
            active.discard(exc.service_id)
    return active


def _legacy_service_deps(d, stop_id):
    active = _legacy_active(d)
    rows = (LegacyScheduleRow.objects
            .filter(stop_id=stop_id, service_id__in=active)
            .order_by("departure_time"))
    return [{
        "trip_id": r.trip_id,
        "headsign": r.trip_headsign,
        "departure_time": r.departure_time,
        "service_id": r.service_id,
    } for r in rows]


def _legacy_civil_deps(d, stop_id):
    deps = []
    seen = set()
    for sd in (d, d - timedelta(days=1)):
        active = _legacy_active(sd)
        rows = (LegacyScheduleRow.objects
                .filter(stop_id=stop_id, service_id__in=active)
                .order_by("departure_time"))
        for r in rows:
            h = int(r.departure_time.split(":")[0])
            cd = sd + timedelta(days=h // 24)
            if cd == d:
                key = (r.trip_id, r.departure_time)
                if key not in seen:
                    seen.add(key)
                    deps.append({
                        "trip_id": r.trip_id,
                        "headsign": r.trip_headsign,
                        "departure_time": r.departure_time,
                        "service_id": r.service_id,
                    })
    deps.sort(key=_civil_sort_key)
    return deps


@require_GET
def departures(request):
    stop_id = request.GET.get("stop_id", "")
    date_str = request.GET.get("date", "")
    basis = request.GET.get("basis", "")

    if not date_str or not stop_id:
        return JsonResponse({"error": "stop_id and date required"},
                            status=400)

    try:
        d = date.fromisoformat(date_str)
    except ValueError:
        return JsonResponse({"error": f"invalid date: {date_str}"},
                            status=400)

    use_legacy = True
    if _v2_active():
        if StopTime.objects.count() > 0:
            use_legacy = False

    if use_legacy:
        sn = (LegacyScheduleRow.objects.filter(stop_id=stop_id)
              .values_list("stop_name", flat=True).first() or "")
        if basis == "civil":
            deps = _legacy_civil_deps(d, stop_id)
        else:
            deps = _legacy_service_deps(d, stop_id)
    else:
        sn = (Stop.objects.filter(stop_id=stop_id)
              .values_list("stop_name", flat=True).first() or "")
        if basis == "civil":
            deps = _cached_civil_deps(d, stop_id)
            if deps is None:
                deps = _norm_civil_deps(d, stop_id)
        else:
            deps = _cached_service_deps(d, stop_id)
            if deps is None:
                deps = _norm_service_deps(d, stop_id)

    return JsonResponse({
        "stop_id": stop_id,
        "stop_name": sn,
        "date": date_str,
        "departures": deps,
    })


def _est_from_epoch(epoch):
    """Convert epoch seconds to America/New_York date (handles EST/EDT)."""
    if epoch is None:
        return None
    try:
        utc_dt = datetime.fromtimestamp(int(epoch), tz=timezone.utc)
        est_dt = utc_dt.astimezone(EST)
        return est_dt.date()
    except (OSError, ValueError, OverflowError):
        return None


def _local_civil_day(le):
    ts = le.move_timestamp
    if ts is None:
        ts = le.stop_timestamp
    if ts is None:
        return None
    return _est_from_epoch(ts)


@require_GET
def archive(request):
    stop_id = request.GET.get("stop_id", "")
    date_str = request.GET.get("date", "")
    basis = request.GET.get("basis", "service")

    if not date_str or not stop_id:
        return JsonResponse({"error": "stop_id and date required"},
                            status=400)

    try:
        d = date.fromisoformat(date_str)
    except ValueError:
        return JsonResponse({"error": f"invalid date: {date_str}"},
                            status=400)

    sn = (Stop.objects.filter(stop_id=stop_id)
          .values_list("stop_name", flat=True).first() or "")

    use_legacy = True
    if _v2_active():
        if ArchiveRow.objects.count() > 0:
            use_legacy = False

    if use_legacy:
        if basis == "civil":
            raw_total = 0
            for le in LegacyLampEvent.objects.filter(stop_id=stop_id):
                civil = _local_civil_day(le)
                if civil == d:
                    raw_total += 1
            return JsonResponse({
                "stop_id": stop_id,
                "stop_name": sn,
                "query_date": date_str,
                "basis": "civil",
                "raw_total": raw_total,
            })
        else:
            sd_int = d.strftime("%Y%m%d")
            raw_total = LegacyLampEvent.objects.filter(
                stop_id=stop_id, service_date=sd_int).count()
            return JsonResponse({
                "stop_id": stop_id,
                "stop_name": sn,
                "query_date": date_str,
                "basis": "service",
                "raw_total": raw_total,
            })

    if basis == "civil":
        raw_total = 0
        matched = 0
        for ar in ArchiveRow.objects.filter(stop_id=stop_id):
            civil = _est_from_epoch(
                ar.move_timestamp if ar.move_timestamp is not None
                else ar.stop_timestamp)
            if civil == d:
                raw_total += 1
                if ar.stop_time_id is not None:
                    matched += 1
        unmatched = raw_total - matched
    else:
        raw_total = ArchiveRow.objects.filter(
            stop_id=stop_id, service_date=d).count()
        matched = ArchiveRow.objects.filter(
            stop_id=stop_id, service_date=d,
            stop_time__isnull=False).count()
        unmatched = raw_total - matched

    return JsonResponse({
        "stop_id": stop_id,
        "stop_name": sn,
        "query_date": date_str,
        "basis": basis,
        "raw_total": raw_total,
        "matched": matched,
        "unmatched": unmatched,
    })
