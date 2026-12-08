"""Independent verifier for MBTA GTFS schedule migration task.

Uses only trusted /app files (verifier-owned Python sources, bundled GTFS zip,
and LAMP CSV). Overlays the candidate's db.sqlite3 only.
Derives expected values independently from source assets; no bundled answer file.
"""

import csv
import gzip
import io
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import zipfile
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone

import numpy as np
import pytest

from scipy.optimize import linear_sum_assignment

APP = os.environ.get("APP_DIR", "/app")
DB = os.path.join(APP, "db.sqlite3")
DAYS = tuple(date(2025, 12, 24) + timedelta(days=i) for i in range(5))
REPORT_DAYS = DAYS[1:]
WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday",
            "friday", "saturday", "sunday")
EST = timezone(timedelta(hours = -5))
REPORT_TIMEOUT_SECONDS = 180


def sql(query, database=DB, params=None):
    with sqlite3.connect(f"file:{database}?mode=ro", uri=True) as c:
        if params:
            return c.execute(query, params).fetchall()
        return c.execute(query).fetchall()


def _est_date_from_epoch(epoch):
    if epoch is None:
        return None
    try:
        utc_dt = datetime.fromtimestamp(int(epoch), tz=timezone.utc)
        return utc_dt.astimezone(EST).date()
    except (OSError, ValueError, OverflowError):
        return None


def _secs_to_hhmmss(secs):
    if secs is None:
        return None
    secs = int(secs)
    h = secs // 3600
    m = (secs % 3600) // 60
    s = secs % 60
    return f"{h:02d}:{m:02d}:{s:02d}"


@pytest.fixture(scope="module")
def reference():
    """Compute all expected values independently from bundled assets."""
    with zipfile.ZipFile(os.path.join(APP, "mbta-redline-extract.zip")) as z:
        def _records(name):
            with z.open(name + ".txt") as f:
                return list(csv.DictReader(io.TextIOWrapper(f, encoding="utf-8-sig")))
        routes = {r["route_id"]: r["route_long_name"] for r in _records("routes")}
        names = {s["stop_id"]: s["stop_name"] for s in _records("stops")}
        trips_map = {t["trip_id"]: t for t in _records("trips")}
        calendars = {c["service_id"]: c for c in _records("calendar")}
        exceptions = _records("calendar_dates")
        stop_times = _records("stop_times")

    overrides = {(e["service_id"], date.fromisoformat(e["date"])):
                 e["exception_type"] for e in exceptions}
    def is_active(service, day):
        d = overrides.get((service, day))
        if d is not None:
            return d == "1"
        base = calendars.get(service)
        return bool(base and date.fromisoformat(base["start_date"]) <= day <=
                    date.fromisoformat(base["end_date"]) and
                    base[WEEKDAYS[day.weekday()]] == "1")

    active_by_date = {}
    for d in DAYS:
        a = set()
        for svc_id, cal in calendars.items():
            s = date.fromisoformat(cal["start_date"])
            e = date.fromisoformat(cal["end_date"])
            if s <= d <= e and cal[WEEKDAYS[d.weekday()]] == "1":
                a.add(svc_id)
        for ex in exceptions:
            ed = date.fromisoformat(ex["date"])
            if ed == d:
                if ex["exception_type"] == "1":
                    a.add(ex["service_id"])
                elif ex["exception_type"] == "2":
                    a.discard(ex["service_id"])
        active_by_date[d] = a

    flat_schedule = Counter()
    by_stop = defaultdict(list)
    for row in stop_times:
        trip = trips_map[row["trip_id"]]
        flat_schedule[(
            routes[trip["route_id"]], trip["route_id"], trip["trip_headsign"],
            trip["direction_id"], row["stop_id"], names[row["stop_id"]],
            trip["service_id"], row["trip_id"],
            row["arrival_time"], row["departure_time"],
            int(row["stop_sequence"]),
        )] += 1
        by_stop[row["stop_id"]].append(
            (row["trip_id"], trip["trip_headsign"], row["departure_time"],
             trip["service_id"], int(row["stop_sequence"])))

    weekly = Counter(
        (c["service_id"],
         *(int(c[k]) for k in WEEKDAYS),
         date.fromisoformat(c["start_date"]).isoformat(),
         date.fromisoformat(c["end_date"]).isoformat())
        for c in calendars.values()
    )
    exceptions_set = Counter(
        (e["service_id"], date.fromisoformat(e["date"]).isoformat(),
         int(e["exception_type"]), e.get("holiday_name", ""))
        for e in exceptions
    )

    lamp_rows = []
    lamp_path = os.path.join(APP, "lamp_events.csv.gz")
    with gzip.open(lamp_path, "rt", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            lamp_rows.append(row)

    lamp_per_date = Counter()
    lamp_by_key = {}
    lamp_vehicles = set()
    lamp_csv_rows = set()
    lamp_stop_ids = set()
    for le in lamp_rows:
        sd_raw = le["service_date"]
        sd_iso = f"{sd_raw[:4]}-{sd_raw[4:6]}-{sd_raw[6:]}"
        sd_date = date.fromisoformat(sd_iso)
        lamp_per_date[sd_iso] += 1
        key = (sd_iso, le["trip_id"], le["stop_id"])
        lamp_by_key[key] = le
        vid = le.get("vehicle_id", "")
        if vid:
            lamp_vehicles.add(vid)
        lamp_stop_ids.add(le["stop_id"])
        lamp_csv_rows.add((
            sd_raw, le["trip_id"], le["stop_id"],
            vid,
            int(le["move_timestamp"]) if le.get("move_timestamp") else None,
            int(le["stop_timestamp"]) if le.get("stop_timestamp") else None,
            int(le["scheduled_departure_time"]) if le.get("scheduled_departure_time") else None,
        ))

    st_index = {}
    for row in stop_times:
        trip = trips_map[row["trip_id"]]
        st_index.setdefault(
            (trip["service_id"], row["trip_id"], row["stop_id"]),
            []).append(int(row["stop_sequence"]))

    expected_matches = {}
    expected_matched = 0
    expected_unmatched = 0
    for (sd_iso, trip_id, stop_id), le in sorted(lamp_by_key.items()):
        sd_date = date.fromisoformat(sd_iso)
        active = active_by_date[sd_date]
        candidates = set()
        for svc_id in active:
            key2 = (svc_id, trip_id, stop_id)
            if key2 in st_index:
                candidates.update(st_index[key2])
        if len(candidates) == 1:
            expected_matches[(sd_iso, trip_id, stop_id)] = candidates.pop()
            expected_matched += 1
        else:
            expected_matches[(sd_iso, trip_id, stop_id)] = None
            expected_unmatched += 1

    service_cache = Counter()
    civil_cache = Counter()
    for pid in names:
        for tid, headsign, dep, svc_id, seq in by_stop[pid]:
            hours = int(dep.split(":")[0])
            for sd in DAYS:
                if not is_active(svc_id, sd):
                    continue
                cd = sd + timedelta(days=hours // 24)
                if sd in REPORT_DAYS:
                    service_cache[(pid, sd.isoformat(), dep, tid, headsign, svc_id)] += 1
                if cd in REPORT_DAYS:
                    civil_cache[(pid, cd.isoformat(), dep, tid, headsign, svc_id,
                                 sd.isoformat())] += 1

    all_summary_stop_ids = set(names.keys()) | lamp_stop_ids

    summary_raw = defaultdict(lambda: defaultdict(lambda: [0, 0]))
    summary_civil_raw = defaultdict(lambda: defaultdict(lambda: [0, 0]))

    for (sd_iso, tid, sid), seq in expected_matches.items():
        sd_date = date.fromisoformat(sd_iso)
        is_match = seq is not None
        if sd_date in REPORT_DAYS:
            summary_raw[sid][sd_iso][int(is_match)] += 1
        le = lamp_by_key[(sd_iso, tid, sid)]
        ts = le.get("move_timestamp")
        if not ts:
            ts = le.get("stop_timestamp")
        if ts:
            civil = _est_date_from_epoch(int(ts))
            if civil and civil in REPORT_DAYS:
                summary_civil_raw[sid][civil.isoformat()][int(is_match)] += 1

    summary = Counter()
    for sid in sorted(all_summary_stop_ids):
        for qd in REPORT_DAYS:
            qds = qd.isoformat()
            svc_counts = summary_raw.get(sid, {}).get(qds, [0, 0])
            raw_svc = svc_counts[0] + svc_counts[1]
            matched_svc = svc_counts[1]
            summary[(sid, "service", qds, raw_svc, matched_svc, raw_svc - matched_svc)] += 1

            civ_counts = summary_civil_raw.get(sid, {}).get(qds, [0, 0])
            raw_civ = civ_counts[0] + civ_counts[1]
            matched_civ = civ_counts[1]
            summary[(sid, "civil", qds, raw_civ, matched_civ, raw_civ - matched_civ)] += 1

    christmas_civil_raw = 0
    christmas_civil_from_24 = 0
    for (sd_iso, tid, sid), seq in expected_matches.items():
        le = lamp_by_key[(sd_iso, tid, sid)]
        ts = le.get("move_timestamp")
        if not ts:
            ts = le.get("stop_timestamp")
        if ts:
            civil = _est_date_from_epoch(int(ts))
            if civil == date(2025, 12, 25):
                christmas_civil_raw += 1
                if sd_iso == "2025-12-24":
                    christmas_civil_from_24 += 1

    trip_svc = {t["trip_id"]: t["service_id"]
                for t in trips_map.values()}
    trip_stops = defaultdict(set)
    for row in stop_times:
        trip_stops[row["trip_id"]].add((row["stop_id"],
                                         row["departure_time"]))

    expected_review = set()
    for sd_date in DAYS:
        sd_int = sd_date.strftime("%Y%m%d")
        active_svcs = active_by_date[sd_date]
        active_pub = {tid for tid, svc in trip_svc.items()
                      if svc in active_svcs}

        sd_lamp_groups = defaultdict(list)
        for sd_iso_, tid, sid in expected_matches:
            if sd_iso_ != sd_date.isoformat():
                continue
            le = lamp_by_key[(sd_iso_, tid, sid)]
            sdt = le.get("scheduled_departure_time")
            sd_lamp_groups[tid].append((sid, int(sdt) if sdt else None))

        result = {}
        claimed = set()

        for oc in sd_lamp_groups:
            if oc in active_pub:
                result[oc] = ("recorded", oc)
                claimed.add(oc)

        remaining = {oc: events
                     for oc, events in sd_lamp_groups.items()
                     if oc not in result}

        proposals = {}

        for oc, events in remaining.items():
            anchors = set()
            for sid, sdt in events:
                hhmmss = _secs_to_hhmmss(sdt)
                if hhmmss:
                    anchors.add((sid, hhmmss))

            if not anchors:
                result[oc] = ("review", None)
                continue

            scores = {}
            for tid in active_pub:
                t_stops = trip_stops.get(tid, set())
                match_count = sum(1 for a in anchors if a in t_stops)
                if match_count >= 2:
                    scores[tid] = match_count

            if not scores:
                result[oc] = ("review", None)
                continue

            max_sc = max(scores.values())
            top = [tid for tid, sc in scores.items() if sc == max_sc]

            if len(top) > 1:
                result[oc] = ("review", None)
                continue

            best = top[0]

            if best in claimed:
                result[oc] = ("review", None)
                continue

            proposals.setdefault(best, {})[oc] = max_sc
            result[oc] = None

        free_awards = {}
        for ptid, claimants in proposals.items():
            if ptid in claimed:
                continue
            max_sc = max(claimants.values())
            top_cs = [oc for oc, sc in claimants.items() if sc == max_sc]
            if len(top_cs) == 1:
                free_awards[top_cs[0]] = ("supported", ptid)
            else:
                for oc in top_cs:
                    free_awards[oc] = ("review", None)

        for oc in remaining:
            if result.get(oc) is None:
                result[oc] = free_awards.get(oc, ("review", None))

        for oc in sorted(sd_lamp_groups):
            status, ptid = result[oc]
            expected_review.add(
                (sd_date.isoformat(), oc, status, ptid or None))

    review_counts = Counter(status for _, _, status, _ in expected_review)

    trip_block = {t["trip_id"]: t.get("block_id", "")
                  for t in trips_map.values() if t.get("block_id")}
    trip_svc = {t["trip_id"]: t["service_id"]
                for t in trips_map.values()}

    active_blocks_per_day = {}
    for d in DAYS:
        blocks = set()
        for tid, bid in trip_block.items():
            if is_active(trip_svc[tid], d):
                blocks.add(bid)
        active_blocks_per_day[d] = blocks

    observed_runs = defaultdict(dict)
    for sd_iso, oc, st, ptid in expected_review:
        if st in ("recorded", "supported"):
            observed_runs[date.fromisoformat(sd_iso)][oc] = ptid

    raw_votes = defaultdict(lambda: defaultdict(lambda: defaultdict(set)))
    for le in lamp_rows:
        sd_iso = f"{le['service_date'][:4]}-{le['service_date'][4:6]}-{le['service_date'][6:]}"
        sd_date = date.fromisoformat(sd_iso)
        oc = le["trip_id"]
        vid = le.get("vehicle_id", "").strip()
        if not vid:
            continue
        if sd_date not in observed_runs or oc not in observed_runs[sd_date]:
            continue
        raw_votes[sd_date][oc][vid].add(le["stop_id"])

    vote_matrix_per_day = {}
    vehicles_per_day = defaultdict(set)
    run_vote_keys = {}

    for sd_date in raw_votes:
        sd_votes = {}
        for oc in raw_votes[sd_date]:
            ptid = observed_runs[sd_date][oc]
            bid = trip_block.get(ptid, "")
            if not bid:
                continue
            edge_keys = []
            for vid, stops in raw_votes[sd_date][oc].items():
                if len(stops) >= 2:
                    sd_votes[(bid, vid)] = sd_votes.get((bid, vid), 0) + 1
                    vehicles_per_day[sd_date].add(vid)
                    edge_keys.append((bid, vid))
            if edge_keys:
                run_vote_keys[(sd_date, oc)] = frozenset(edge_keys)
        if sd_votes:
            vote_matrix_per_day[sd_date] = sd_votes

    expected_roster = {}
    expected_exceptions = {}

    for sd_date in DAYS:
        blocks = sorted(active_blocks_per_day.get(sd_date, set()))
        vehicles = sorted(vehicles_per_day.get(sd_date, set()))
        veh_idx = {v: i for i, v in enumerate(vehicles)}

        cost = _fleet_cost_matrix(
            blocks, veh_idx,
            vote_matrix_per_day.get(sd_date, {}), None)

        base_opt, base_sol = _fleet_solve(cost)
        n_blocks = len(blocks)
        n_veh = len(vehicles)
        base_best_raw = _fleet_all_best(
            cost, n_blocks, n_veh, base_opt, base_sol)
        base_vac = _fleet_vacancy(cost, n_blocks, base_opt)

        for bid in blocks:
            bi = blocks.index(bid)
            expected_roster[(sd_date.isoformat(), bid)] = {
                "vehicles": sorted(
                    vehicles[j] for j in base_best_raw.get(bi, set())
                    if j < n_veh),
                "vacancy_possible": base_vac.get(bi, True),
            }

        sd_runs = [(oc, ek) for (s, oc), ek in run_vote_keys.items()
                    if s == sd_date]
        withdrawal_cache = {}

        for oc, rv_sig in sd_runs:
            if rv_sig in withdrawal_cache:
                alt_best_raw, alt_vac = withdrawal_cache[rv_sig]
            else:
                cost_alt = _fleet_cost_matrix(
                    blocks, veh_idx,
                    vote_matrix_per_day.get(sd_date, {}), rv_sig)
                alt_opt, alt_sol = _fleet_solve(cost_alt)
                alt_best_raw = _fleet_all_best(
                    cost_alt, n_blocks, n_veh, alt_opt, alt_sol)
                alt_vac = _fleet_vacancy(cost_alt, n_blocks, alt_opt)
                withdrawal_cache[rv_sig] = (alt_best_raw, alt_vac)

            for bid in blocks:
                bi = blocks.index(bid)
                nv = sorted(
                    vehicles[j] for j in alt_best_raw.get(bi, set())
                    if j < n_veh)
                nv_base = sorted(
                    vehicles[j] for j in base_best_raw.get(bi, set())
                    if j < n_veh)
                nvac = alt_vac.get(bi, True)
                nvac_base = base_vac.get(bi, True)
                if nv != nv_base or nvac != nvac_base:
                    key = (sd_date.isoformat(), bid, oc)
                    expected_exceptions[key] = {
                        "alternative_vehicles": nv,
                        "vacancy_possible": nvac,
                    }

    # --- Timeline expected data ---
    timeline_lamp_per_run = defaultdict(list)
    for le in lamp_rows:
        sd_raw = le["service_date"]
        sd_iso = f"{sd_raw[:4]}-{sd_raw[4:6]}-{sd_raw[6:]}"
        oc = le["trip_id"]
        move_ts = le.get("move_timestamp")
        stop_ts = le.get("stop_timestamp")
        ts_val = None
        if move_ts:
            ts_val = int(move_ts)
        elif stop_ts:
            ts_val = int(stop_ts)
        floored = (ts_val // 60) * 60 if ts_val is not None else -1
        timeline_lamp_per_run[(sd_iso, oc)].append(floored)

    timeline_first_minute = {}
    for (sd, oc), epochs in timeline_lamp_per_run.items():
        timeline_first_minute[(sd, oc)] = min(epochs)

    return {
        "desk_assets": (trips_map, active_by_date, stop_times, lamp_rows),
        "flat_schedule": flat_schedule,
        "weekly": weekly,
        "exceptions": exceptions_set,
        "names": names,
        "lamp_csv_rows": lamp_csv_rows,
        "lamp_per_date": lamp_per_date,
        "lamp_vehicles": lamp_vehicles,
        "lamp_stop_ids": lamp_stop_ids,
        "expected_matches": expected_matches,
        "expected_matched": expected_matched,
        "expected_unmatched": expected_unmatched,
        "service_cache": service_cache,
        "civil_cache": civil_cache,
        "summary": summary,
        "christmas_civil_raw": christmas_civil_raw,
        "christmas_civil_from_24": christmas_civil_from_24,
        "expected_review": expected_review,
        "review_counts": review_counts,
        "expected_roster": expected_roster,
        "expected_exceptions": expected_exceptions,
        "timeline_expected": {
            "first_minute": timeline_first_minute,
            "active_blocks": active_blocks_per_day,
            "lamp_per_run": dict(timeline_lamp_per_run),
        },
    }


def test_schedule_conservation(reference):
    """Legacy rows and normalised JOIN result both match the source GTFS exactly."""
    ref = reference
    flat = ref["flat_schedule"]
    assert len(flat) == 34050

    assert Counter(sql(
        "SELECT route_long_name, route_id, trip_headsign, direction_id, "
        "stop_id, stop_name, service_id, trip_id, arrival_time, "
        "departure_time, stop_sequence FROM legacy_schedule"
    )) == flat

    assert Counter(sql(
        "SELECT r.route_long_name, r.route_id, t.trip_headsign, "
        "t.direction_id, st.stop_id, s.stop_name, t.service_id, "
        "t.trip_id, st.arrival_time, st.departure_time, st.stop_sequence "
        "FROM schedule_stop_time st "
        "JOIN schedule_trip t ON st.trip_id=t.trip_id "
        "JOIN schedule_route r ON t.route_id=r.route_id "
        "JOIN schedule_stop s ON st.stop_id=s.stop_id"
    )) == flat

    wd = ",".join(WEEKDAYS)
    for table in ("legacy_calendar", "schedule_calendar"):
        vals = sql(f"SELECT service_id,{wd},start_date,end_date FROM {table}")
        assert Counter((v[0], *(int(x) for x in v[1:8]),
                        *(date.fromisoformat(x).isoformat() for x in v[8:]))
                       for v in vals) == ref["weekly"]
    for table in ("legacy_calendar_date", "schedule_calendar_date"):
        vals = sql(f"SELECT service_id,date,exception_type,holiday_name FROM {table}")
        assert Counter((s, date.fromisoformat(d).isoformat(), int(t), n)
                       for s, d, t, n in vals) == ref["exceptions"]
    assert sql("PRAGMA foreign_key_check") == []


def test_legacy_lamp_field_level(reference):
    """Every legacy LAMP event row matches the trusted CSV field-for-field."""
    ref = reference
    assert sql("SELECT COUNT(*) FROM legacy_lamp_event")[0][0] == len(ref["lamp_csv_rows"])
    legacy_rows = set()
    for r in sql("SELECT service_date,trip_id,stop_id,vehicle_id,"
                 "move_timestamp,stop_timestamp,scheduled_departure_time "
                 "FROM legacy_lamp_event"):
        legacy_rows.add((
            r[0], r[1], r[2], r[3] or "",
            r[4], r[5], r[6],
        ))
    assert legacy_rows == ref["lamp_csv_rows"]


def test_normalised_counts(reference):
    """Normalised GTFS table counts match expectations."""
    assert sql("SELECT COUNT(*) FROM schedule_route")[0][0] == 1
    assert sql("SELECT COUNT(*) FROM schedule_stop")[0][0] == 44
    assert sql("SELECT COUNT(*) FROM schedule_calendar")[0][0] == 5
    assert sql("SELECT COUNT(*) FROM schedule_calendar_date")[0][0] == 8
    assert sql("SELECT COUNT(*) FROM schedule_trip")[0][0] == 1946
    assert sql("SELECT COUNT(*) FROM schedule_stop_time")[0][0] == 34050


def test_per_day_coverage(reference):
    """Per-day schedule trip counts and post-midnight preservation."""
    exp_trips = [446, 342, 454, 362, 342]
    exp_st = [7804, 5984, 7944, 6334, 5984]
    exp_pm = [22, 21, 30, 27, 21]
    wd = WEEKDAYS
    for i, d in enumerate(DAYS):
        wd_name = wd[d.weekday()]
        active = set()
        for r in sql(
            f"SELECT service_id FROM schedule_calendar WHERE "
            f"start_date<=? AND end_date>=? AND {wd_name}=1",
            params=(d.isoformat(), d.isoformat())):
            active.add(r[0])
        for r in sql(
            "SELECT service_id,exception_type FROM schedule_calendar_date "
            "WHERE date=? AND exception_type IN (1,2)",
            params=(d.isoformat(),)):
            if r[1] == 1:
                active.add(r[0])
            elif r[1] == 2:
                active.discard(r[0])
        tids = set()
        for row in sql(
            "SELECT trip_id FROM schedule_trip WHERE service_id IN "
            "({})".format(",".join("?" * len(active))),
            params=tuple(active)):
            tids.add(row[0])
        n_trips = len(tids)
        n_st = sql(
            "SELECT COUNT(*) FROM schedule_stop_time WHERE trip_id IN "
            "({})".format(",".join("?" * len(tids))),
            params=tuple(tids))[0][0]
        pm = {r[0] for r in sql(
            "SELECT trip_id FROM schedule_stop_time WHERE trip_id IN "
            "({}) AND departure_time >= '24'".format(",".join("?" * len(tids))),
            params=tuple(tids))}
        assert n_trips == exp_trips[i], f"{d}: trips {n_trips}!={exp_trips[i]}"
        assert n_st == exp_st[i], f"{d}: st {n_st}!={exp_st[i]}"
        assert len(pm) == exp_pm[i], f"{d}: pm {len(pm)}!={exp_pm[i]}"


def test_christmas_exception(reference):
    """Christmas Day calendar exception is applied correctly."""
    add = sql("SELECT service_id FROM schedule_calendar_date WHERE "
              "date='2025-12-25' AND exception_type=1")
    assert any("ChristmasDay" in r[0] or "NewYearsDay" in r[0] for r in add)
    rem = sql("SELECT service_id FROM schedule_calendar_date WHERE "
              "date='2025-12-25' AND exception_type=2")
    assert any("Weekday" in r[0] for r in rem)


def test_archive_row_field_level(reference):
    """Archive rows match LAMP source field-for-field with correct StopTime FKs."""
    ref = reference

    db_rows = sql(
        "SELECT ar.service_date, ar.trip_id, ar.stop_id, ar.vehicle_id, "
        "ar.move_timestamp, ar.stop_timestamp, ar.scheduled_departure_time, "
        "st.trip_id, st.stop_id, st.stop_sequence "
        "FROM schedule_archive_row ar "
        "LEFT JOIN schedule_stop_time st ON ar.stop_time_id = st.id")

    db_counter = Counter()
    for r in db_rows:
        svc_date = r[0]
        tid = r[1]
        sid = r[2]
        veh = r[3] or ""
        move_ts = r[4]
        stop_ts = r[5]
        sched_dep = r[6]
        st_tid = r[7]
        st_sid = r[8]
        st_seq = r[9]
        db_counter[(svc_date, tid, sid, veh, move_ts, stop_ts,
                     sched_dep, st_tid, st_sid, st_seq)] += 1

    expected_counter = Counter()
    for (sd_raw, tid, sid, veh, move_ts, stop_ts, sched_dep) in ref["lamp_csv_rows"]:
        sd_iso = f"{sd_raw[:4]}-{sd_raw[4:6]}-{sd_raw[6:]}"
        d_obj = date.fromisoformat(sd_iso)
        svc_date = d_obj.isoformat()
        seq = ref["expected_matches"].get((sd_iso, tid, sid))
        if seq is None:
            expected_counter[(svc_date, tid, sid, veh, move_ts, stop_ts,
                              sched_dep, None, None, None)] += 1
        else:
            expected_counter[(svc_date, tid, sid, veh, move_ts, stop_ts,
                              sched_dep, tid, sid, seq)] += 1

    assert db_counter == expected_counter

    total = sql("SELECT COUNT(*) FROM schedule_archive_row")[0][0]
    assert total == 31998
    matched = sql(
        "SELECT COUNT(*) FROM schedule_archive_row WHERE stop_time_id IS NOT NULL"
    )[0][0]
    assert matched == ref["expected_matched"]
    unmatched = total - matched
    assert unmatched == ref["expected_unmatched"]

    veh_ids = {r[0] for r in sql("SELECT vehicle_id FROM schedule_vehicle")}
    assert veh_ids == ref["lamp_vehicles"]
    used_veh = {r[0] for r in sql(
        "SELECT DISTINCT vehicle_id FROM schedule_archive_row")}
    assert used_veh.issubset(veh_ids)


def test_archive_unique_and_vehicles(reference):
    """Archive keys are unique; vehicle count is 77 trusted IDs."""
    dups = sql(
        "SELECT service_date,trip_id,stop_id,COUNT(*) FROM schedule_archive_row "
        "GROUP BY 1,2,3 HAVING COUNT(*)>1")
    assert len(dups) == 0
    n_veh = sql("SELECT COUNT(*) FROM schedule_vehicle")[0][0]
    assert n_veh == 77


def test_migration_state(reference):
    """Migration state reflects completed backfill and v2 activation."""
    assert sql("SELECT value FROM migration_state WHERE key='backfill_complete'") == [("1",)]
    assert sql("SELECT value FROM migration_state WHERE key='v2_active'") == [("1",)]


SERVICE_QUERY = (
    "SELECT stop_id,service_date,departure_time,trip_id,trip_headsign,service_id "
    "FROM archive_departure_cache_v2")
CIVIL_QUERY = (
    "SELECT stop_id,civil_date,departure_time,trip_id,trip_headsign,service_id,service_date "
    "FROM archive_civil_cache_v2")
SUMMARY_QUERY = (
    "SELECT stop_id,basis,query_date,raw_total,matched,unmatched "
    "FROM archive_summary_cache")


def test_departure_cache(reference):
    """Departure caches match independently computed expected rows."""
    ref = reference
    assert Counter(sql(SERVICE_QUERY)) == ref["service_cache"]
    assert Counter(sql(CIVIL_QUERY)) == ref["civil_cache"]
    for day in REPORT_DAYS:
        rows = [r for r in sql(CIVIL_QUERY) if r[1] == day.isoformat()]
        assert sum(r[1] != r[6] for r in rows) > 0, f"No spillover on {day}"
        assert any(r[1] == r[6] for r in rows), f"No same-day on {day}"


def test_archive_summary_cache(reference):
    """Archive summary cache matches independently computed per-stop per-date counts."""
    ref = reference
    db_summary = Counter()
    for r in sql(SUMMARY_QUERY):
        db_summary[(r[0], r[1], r[2], r[3], r[4], r[5])] += 1

    assert db_summary == ref["summary"], \
        f"Expected {len(ref['summary'])} rows, got {len(db_summary)} rows"

    civil_christmas_raw = sum(
        r[3] for r in sql(SUMMARY_QUERY)
        if r[1] == "civil" and r[2] == "2025-12-25")
    assert civil_christmas_raw == ref["christmas_civil_raw"], \
        f"Christmas civil raw: {civil_christmas_raw} != {ref['christmas_civil_raw']}"

    assert ref["christmas_civil_from_24"] == 237, \
        f"Christmas rollover from Dec 24: {ref['christmas_civil_from_24']} != 237"


def test_departures_api_and_report_parity(reference):
    """Django Client and report command parity on both bases, including Dec 24."""
    ref = reference
    stop_ids = sorted(ref["names"].keys())
    pid = stop_ids[0]
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "schedule_service.settings")
    sys.path.insert(0, APP)
    import django
    from django.test import Client
    django.setup()
    client = Client(HTTP_HOST="localhost")

    for qday in (REPORT_DAYS[0].isoformat(), DAYS[0].isoformat()):
        for mode in ("service", "civil"):
            resp = client.get("/departures", {
                "stop_id": pid, "date": qday, "basis": mode})
            assert resp.status_code == 200, f"{qday}/{mode}: {resp.status_code}"

            report = subprocess.run(
                [sys.executable, "manage.py", "report", pid, qday, "--basis", mode],
                cwd=APP, text=True, capture_output=True, timeout=REPORT_TIMEOUT_SECONDS)
            assert report.returncode == 0, report.stderr

            api_data = resp.json()
            rpt_data = json.loads(report.stdout)

            if not api_data.get("departures"):
                assert api_data["departures"] == rpt_data.get("departures", [])
                continue

            api_trips = Counter(
                (d["trip_id"], d["headsign"], d["departure_time"], d["service_id"])
                for d in api_data["departures"])
            rpt_trips = Counter(
                (d["trip_id"], d["headsign"], d["departure"], d["service_id"])
                for d in rpt_data["departures"])
            assert api_trips == rpt_trips, f"Parity fail: {qday}/{mode}"


def test_archive_endpoint_and_report(reference):
    """Archive endpoint and --archive report agree on raw_total for a sample stop."""
    ref = reference
    stop_ids = sorted(ref["names"].keys())
    pid = stop_ids[0]
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "schedule_service.settings")
    sys.path.insert(0, APP)
    import django
    from django.test import Client
    django.setup()
    client = Client(HTTP_HOST="localhost")

    for qday in (REPORT_DAYS[0].isoformat(),):
        for basis in ("service", "civil"):
            resp = client.get("/archive", {
                "stop_id": pid, "date": qday, "basis": basis})
            assert resp.status_code == 200, f"archive {qday}/{basis}: {resp.status_code}"

            report = subprocess.run(
                [sys.executable, "manage.py", "report", pid, qday,
                 "--archive", "--basis", basis],
                cwd=APP, text=True, capture_output=True, timeout=REPORT_TIMEOUT_SECONDS)
            assert report.returncode == 0, report.stderr

            api_data = resp.json()
            rpt_data = json.loads(report.stdout)
            if "raw_total" in api_data and "raw_total" in rpt_data:
                assert api_data["raw_total"] == rpt_data["raw_total"], \
                    f"API/report mismatch for {qday}/{basis}"


def test_operational_retry_is_stable(tmp_path, reference):
    """Backfill, rebuild_cache, and activate_v2 are idempotent on a scratch copy."""
    ref = reference
    test_app = tmp_path / "app"
    shutil.copytree(APP, test_app, ignore=shutil.ignore_patterns(
        "db.sqlite3", "__pycache__"))
    db = test_app / "db.sqlite3"
    with sqlite3.connect(f"file:{DB}?mode=ro", uri=True) as src, \
         sqlite3.connect(str(db)) as dst:
        src.backup(dst)

    manifest = test_app / "manifest.csv"
    with open(manifest, "w", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(["service_date", "trip_id", "stop_id", "stop_sequence"])
        for (sd_iso, tid, sid), seq in sorted(ref["expected_matches"].items()):
            w.writerow([sd_iso, tid, sid,
                        str(seq) if seq is not None else ""])

    for cmd in (("backfill", str(manifest)), ("rebuild_cache",), ("activate_v2",)):
        result = subprocess.run(
            [sys.executable, "manage.py"] + list(cmd),
            cwd=str(test_app), text=True, capture_output=True, timeout=REPORT_TIMEOUT_SECONDS)
        assert result.returncode == 0, f"cmd={cmd}: {result.stdout} {result.stderr}"

    assert Counter(sql(SERVICE_QUERY, str(db))) == ref["service_cache"]
    assert Counter(sql(CIVIL_QUERY, str(db))) == ref["civil_cache"]

    scratch_summary = Counter()
    for r in sql(SUMMARY_QUERY, str(db)):
        scratch_summary[(r[0], r[1], r[2], r[3], r[4], r[5])] += 1
    assert scratch_summary == ref["summary"]

    total = sql("SELECT COUNT(*) FROM schedule_archive_row", str(db))[0][0]
    matched = sql(
        "SELECT COUNT(*) FROM schedule_archive_row "
        "WHERE stop_time_id IS NOT NULL", str(db))[0][0]
    assert total == 31998
    assert matched == ref["expected_matched"]
    assert sql("SELECT value FROM migration_state WHERE key='v2_active'",
               str(db)) == [("1",)]


def test_run_review_coverage(reference):
    """Run review register covers exactly 2,103 observed trip groups."""
    ref = reference
    total = sql("SELECT COUNT(*) FROM run_review")[0][0]
    assert total == len(ref["expected_review"]), \
        f"Register has {total} rows, expected {len(ref['expected_review'])}"

    by_status = dict(ref["review_counts"])
    for st in ("recorded", "supported", "review"):
        db_count = sql(
            "SELECT COUNT(*) FROM run_review WHERE status=?",
            params=(st,))[0][0]
        assert db_count == by_status.get(st, 0), \
            f"Status '{st}': got {db_count}, expected {by_status.get(st, 0)}"

    dups = sql(
        "SELECT service_date,observed_trip_code,COUNT(*) FROM run_review "
        "GROUP BY 1,2 HAVING COUNT(*)>1")
    assert len(dups) == 0, f"Duplicate run_review keys: {dups}"


def test_run_review_decisions(reference):
    """Every run review decision matches independently derived ground truth."""
    ref = reference
    db_decisions = set()
    for r in sql(
        "SELECT service_date, observed_trip_code, status, published_trip_id "
        "FROM run_review ORDER BY 1,2"):
        sd, oc, st, ptid = r
        ptid = ptid if ptid else None
        db_decisions.add((sd, oc, st, ptid))

    missing = ref["expected_review"] - db_decisions
    extra = db_decisions - ref["expected_review"]

    assert not missing, \
        f"Missing decisions: {list(missing)[:10]}"
    assert not extra, \
        f"Extra decisions: {list(extra)[:10]}"

    db_recorded = {r for r in db_decisions if r[2] == "recorded"}
    exp_recorded = {r for r in ref["expected_review"] if r[2] == "recorded"}
    assert db_recorded == exp_recorded, \
        f"Recorded mismatch: db={len(db_recorded)}, exp={len(exp_recorded)}"

    db_supported = {r for r in db_decisions if r[2] == "supported"}
    exp_supported = {r for r in ref["expected_review"] if r[2] == "supported"}
    assert db_supported == exp_supported, \
        f"Supported mismatch: db={len(db_supported)}, exp={len(exp_supported)}"

    db_review = {r for r in db_decisions if r[2] == "review"}
    exp_review = {r for r in ref["expected_review"] if r[2] == "review"}
    assert db_review == exp_review, \
        f"Review mismatch: db={len(db_review)}, exp={len(exp_review)}"

    exp_counts = dict(ref["review_counts"])
    for st in ("recorded", "supported", "review"):
        db_c = sum(1 for r in db_decisions if r[2] == st)
        assert db_c == exp_counts.get(st, 0), \
            f"{st}: {db_c} != {exp_counts.get(st, 0)}"


def test_run_review_daily_reporting(reference):
    """The --run-review reporting flag produces correct output at two dates."""
    ref = reference
    for qday in ("2025-12-25", "2025-12-26"):
        result = subprocess.run(
            [sys.executable, "manage.py", "report",
             "--run-review", "--date", qday, "--counts", "--format", "json"],
            cwd=APP, text=True, capture_output=True, timeout=REPORT_TIMEOUT_SECONDS)
        assert result.returncode == 0, f"report --run-review failed: {result.stderr}"
        data = json.loads(result.stdout)
        items = data.get("run_review_counts", [])
        assert len(items) > 0, f"No counts for {qday}"

        exp_by_status = Counter(
            st for sd, oc, st, ptid in ref["expected_review"]
            if sd == qday)
        db_by_status = Counter()
        for entry in items:
            assert entry["service_date"] == qday, \
                f"Count entry has wrong date {entry['service_date']}"
            db_by_status[entry["status"]] += entry["count"]
        for st in ("recorded", "supported", "review"):
            assert db_by_status.get(st, 0) == exp_by_status.get(st, 0), \
                f"{qday}/{st}: report={db_by_status.get(st, 0)}, expected={exp_by_status.get(st, 0)}"

        full_result = subprocess.run(
            [sys.executable, "manage.py", "report",
             "--run-review", "--date", qday, "--format", "csv"],
            cwd=APP, text=True, capture_output=True, timeout=REPORT_TIMEOUT_SECONDS)
        assert full_result.returncode == 0
        content = full_result.stdout.strip()
        assert content, f"No CSV output for {qday}"
        reader = csv.DictReader(content.split("\n"))
        csv_decisions = set()
        for row in reader:
            csv_decisions.add((
                row["service_date"],
                row["observed_trip_code"],
                row["status"],
                row["published_trip_id"] or None,
            ))
        exp_for_day = {(sd, oc, st, ptid)
                        for sd, oc, st, ptid in ref["expected_review"]
                        if sd == qday}
        assert csv_decisions == exp_for_day, \
            f"CSV decisions mismatch for {qday}"


def test_run_review_import_retry(tmp_path, reference):
    """Run review import is idempotent on a scratch copy; reporting survives."""
    ref = reference
    test_app = tmp_path / "app"
    shutil.copytree(APP, test_app, ignore=shutil.ignore_patterns(
        "db.sqlite3", "__pycache__"))
    db = test_app / "db.sqlite3"
    with sqlite3.connect(f"file:{DB}?mode=ro", uri=True) as src, \
         sqlite3.connect(str(db)) as dst:
        src.backup(dst)

    manifest = test_app / "review_manifest.csv"
    with open(manifest, "w", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(["service_date", "observed_trip_code", "status",
                      "published_trip_id"])
        for sd, oc, st, ptid in sorted(ref["expected_review"]):
            w.writerow([sd, oc, st, ptid or ""])

    for _ in range(3):
        result = subprocess.run(
            [sys.executable, "manage.py", "run_review", str(manifest)],
            cwd=str(test_app), text=True, capture_output=True, timeout=REPORT_TIMEOUT_SECONDS)
        assert result.returncode == 0, \
            f"run_review import failed: {result.stderr}"

    db_decisions = set()
    for r in sql(
        "SELECT service_date, observed_trip_code, status, published_trip_id "
        "FROM run_review ORDER BY 1,2", str(db)):
        sd, oc, st, ptid = r
        db_decisions.add((sd, oc, st, ptid if ptid else None))
    assert db_decisions == ref["expected_review"], \
        "Scratch register does not match ground truth after retry"

    result = subprocess.run(
        [sys.executable, "manage.py", "report",
         "--run-review", "--counts", "--format", "json"],
        cwd=str(test_app), text=True, capture_output=True, timeout=REPORT_TIMEOUT_SECONDS)
    assert result.returncode == 0, f"Retry reporting failed: {result.stderr}"
    data = json.loads(result.stdout)
    counts = data.get("run_review_counts", [])
    assert counts, "No retry count data"

    alt_manifest = test_app / "review_alt.csv"
    with open(alt_manifest, "w", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(["service_date", "observed_trip_code", "status",
                      "published_trip_id"])
        rows = sorted(ref["expected_review"])
        for sd, oc, st, ptid in rows:
            w.writerow([sd, oc, st, ptid or ""])
        modified = False
        for sd, oc, st, ptid in rows:
            if st == "review" and not modified:
                w.writerow(["should_not_match", "should_not_match",
                            "review", ""])
                modified = True
    if modified:
        alt_result = subprocess.run(
            [sys.executable, "manage.py", "run_review", str(alt_manifest)],
            cwd=str(test_app), text=True, capture_output=True, timeout=REPORT_TIMEOUT_SECONDS)
        assert alt_result.returncode != 0, \
            "Alt manifest with extra row should be rejected"

    db_decisions2 = set()
    for r in sql(
        "SELECT service_date, observed_trip_code, status, published_trip_id "
        "FROM run_review ORDER BY 1,2", str(db)):
        sd, oc, st, ptid = r
        db_decisions2.add((sd, oc, st, ptid if ptid else None))
    assert db_decisions2 == ref["expected_review"], \
        "Register changed after invalid manifest"


# ---------------------------------------------------------------------------
# Fleet audit helper functions — dense |B|+|V| square cost matrix.
# Rows 0..n_blocks-1 = real blocks; cols 0..n_veh-1 = real vehicles.
# Cost = -votes for positive edges, 0 for dummy rows/cols.
# Exclusion decrements one vote per key instead of deleting entire edge.
# ---------------------------------------------------------------------------

def _fleet_cost_matrix(blocks, veh_idx, vote_dict, exclude_sig):
    n_blocks = len(blocks)
    n_veh = len(veh_idx)
    n = n_blocks + n_veh
    cost = np.zeros((n, n), dtype=np.float64)
    for (bid, vid), count in vote_dict.items():
        if bid not in blocks or vid not in veh_idx:
            continue
        bi = blocks.index(bid)
        vi = veh_idx[vid]
        cnt = count
        if exclude_sig is not None and (bid, vid) in exclude_sig:
            cnt = count - 1
        if cnt > 0:
            cost[bi, vi] = -float(cnt)
    return cost


def _fleet_solve(cost):
    ri, ci = linear_sum_assignment(cost)
    total = 0.0
    edges = set()
    for i, j in zip(ri, ci):
        if cost[i, j] < 0:
            total += float(-cost[i, j])
            edges.add((i, j))
    return float(total), edges


def _fleet_all_best(cost, n_blocks, n_veh, base_opt, base_sol):
    if n_blocks == 0 or n_veh == 0:
        return {}
    result = defaultdict(set)
    for i, j in base_sol:
        if i < n_blocks and j < n_veh and cost[i, j] < 0:
            result[i].add(j)
    for i in range(n_blocks):
        for j in range(n_veh):
            w = cost[i, j]
            if w >= 0:
                continue
            if (i, j) in base_sol:
                continue
            red = _drop_row_col(cost, i, j)
            if red is None:
                continue
            red_opt, _ = _fleet_solve(red)
            if abs(red_opt + (-w) - base_opt) < 1e-6:
                result[i].add(j)
    return dict(result)


def _fleet_vacancy(cost, n_blocks, base_opt):
    result = {}
    for i in range(n_blocks):
        red = _drop_row(cost, i)
        if red is None:
            result[i] = True
            continue
        red_opt, _ = _fleet_solve(red)
        result[i] = bool(abs(red_opt - base_opt) < 1e-6)
    return result


def _drop_row_col(cost, r, c):
    n = cost.shape[0]
    kr = [i for i in range(n) if i != r]
    kc = [j for j in range(n) if j != c]
    return _pad_square(cost[np.ix_(kr, kc)])


def _drop_row(cost, r):
    n = cost.shape[0]
    kr = [i for i in range(n) if i != r]
    return _pad_square(cost[np.ix_(kr, list(range(n)))])


def _pad_square(sub):
    m, k = sub.shape
    if m == 0 or k == 0:
        return None
    pad = max(m, k)
    if pad == m and pad == k:
        return sub
    out = np.zeros((pad, pad), dtype=np.float64)
    out[:m, :k] = sub[:m, :k]
    return out


# ---------------------------------------------------------------------------
# Fleet audit tests
# ---------------------------------------------------------------------------

def test_fleet_audit_tables_exist():
    """Fleet audit tables exist in the candidate database."""
    tables = {r[0] for r in sql(
        "SELECT name FROM sqlite_master WHERE type='table'")}
    assert "block_fleet_roster" in tables, "Missing block_fleet_roster table"
    assert "fleet_roster_exception" in tables, \
        "Missing fleet_roster_exception table"


def test_fleet_audit_complete_state():
    """Migration state records fleet audit completion."""
    assert sql(
        "SELECT value FROM migration_state WHERE key='fleet_audit_complete'"
    ) == [("1",)]


def test_fleet_roster_coverage(reference):
    """Every active block per day has a roster row."""
    ref = reference
    db_roster = set()
    for r in sql(
        "SELECT service_date, block_id FROM block_fleet_roster"
    ):
        db_roster.add((r[0], r[1]))
    expected_keys = set(ref["expected_roster"].keys())
    exp_set = set()
    for sd, bid in expected_keys:
        exp_set.add((sd, bid))
    assert db_roster == exp_set, \
        f"Roster key mismatch: db has {len(db_roster)}, expected {len(exp_set)}"


def test_fleet_roster_content(reference):
    """Every block roster row matches independently derived vehicles and vacancy."""
    ref = reference
    for r in sql(
        "SELECT service_date, block_id, vehicles, vacancy_possible "
        "FROM block_fleet_roster"
    ):
        sd, bid, vehs_json, vac = r
        key = (sd, bid)
        assert key in ref["expected_roster"], \
            f"Unexpected roster key: {key}"
        exp = ref["expected_roster"][key]
        db_veh = sorted(json.loads(vehs_json))
        assert db_veh == exp["vehicles"], \
            f"Roster {key}: vehicles db={db_veh} exp={exp['vehicles']}"
        assert bool(vac) == exp["vacancy_possible"], \
            f"Roster {key}: vacancy db={vac} exp={exp['vacancy_possible']}"


def test_fleet_exceptions_content(reference):
    """Every exception row matches independently derived alternatives."""
    ref = reference
    db_exc = {}
    for r in sql(
        "SELECT service_date, block_id, withdrawn_observed_code, "
        "alternative_vehicles, vacancy_possible "
        "FROM fleet_roster_exception"
    ):
        sd, bid, woc, vehs_json, vac = r
        key = (sd, bid, woc)
        db_exc[key] = {
            "alternative_vehicles": sorted(json.loads(vehs_json)),
            "vacancy_possible": bool(vac),
        }
    for key, exp_val in ref["expected_exceptions"].items():
        assert key in db_exc, \
            f"Missing exception: {key}"
        db_val = db_exc[key]
        assert db_val["alternative_vehicles"] == exp_val["alternative_vehicles"], \
            f"Exception {key}: vehicles db={db_val['alternative_vehicles']} " \
            f"exp={exp_val['alternative_vehicles']}"
        assert db_val["vacancy_possible"] == exp_val["vacancy_possible"], \
            f"Exception {key}: vacancy db={db_val['vacancy_possible']} " \
            f"exp={exp_val['vacancy_possible']}"
    for key in db_exc:
        assert key in ref["expected_exceptions"], \
            f"Unexpected exception: {key}"


def test_fleet_exception_no_extra(reference):
    """No unexpected exception rows exist."""
    ref = reference
    db_keys = set()
    for r in sql(
        "SELECT service_date, block_id, withdrawn_observed_code "
        "FROM fleet_roster_exception"
    ):
        db_keys.add((r[0], r[1], r[2]))
    exp_keys = set(ref["expected_exceptions"].keys())
    extra = db_keys - exp_keys
    assert not extra, f"Unexpected exceptions: {list(extra)[:10]}"


def test_fleet_audit_reporting(reference):
    """Fleet audit report commands produce sensible output."""
    for mode in ("--run-roster", "--withdrawal-report"):
        for fmt in ("json", "csv"):
            result = subprocess.run(
                [sys.executable, "manage.py", "fleet_audit",
                 mode, "--format", fmt, "--counts"],
                cwd=APP, text=True, capture_output=True, timeout=REPORT_TIMEOUT_SECONDS)
            assert result.returncode == 0, \
                f"fleet_audit {mode} --format {fmt} --counts failed: {result.stderr}"
            if fmt == "json":
                data = json.loads(result.stdout)
                assert "fleet_audit_counts" in data


def test_fleet_audit_import_retry(tmp_path, reference):
    """Fleet audit import is idempotent on a scratch copy."""
    ref = reference
    test_app = tmp_path / "app"
    shutil.copytree(APP, test_app, ignore=shutil.ignore_patterns(
        "db.sqlite3", "__pycache__"))
    db = test_app / "db.sqlite3"
    with sqlite3.connect(f"file:{DB}?mode=ro", uri=True) as src, \
         sqlite3.connect(str(db)) as dst:
        src.backup(dst)

    fleet_manifest = test_app / "fleet_manifest.jsonl"
    rows = []
    for (sd, bid), val in sorted(ref["expected_roster"].items()):
        rows.append(json.dumps({
            "type": "roster",
            "service_date": sd,
            "block_id": bid,
            "vehicles": val["vehicles"],
            "vacancy_possible": val["vacancy_possible"],
        }))
    for (sd, bid, woc), val in sorted(ref["expected_exceptions"].items()):
        rows.append(json.dumps({
            "type": "exception",
            "service_date": sd,
            "block_id": bid,
            "withdrawn_observed_code": woc,
            "alternative_vehicles": val["alternative_vehicles"],
            "vacancy_possible": val["vacancy_possible"],
        }))
    with open(fleet_manifest, "w") as f:
        f.write("\n".join(rows) + "\n")

    for _ in range(3):
        result = subprocess.run(
            [sys.executable, "manage.py", "fleet_audit", str(fleet_manifest)],
            cwd=str(test_app), text=True, capture_output=True, timeout=REPORT_TIMEOUT_SECONDS)
        assert result.returncode == 0, \
            f"fleet_audit import failed: {result.stderr}"

    for r in sql(
        "SELECT service_date, block_id, vehicles, vacancy_possible "
        "FROM block_fleet_roster", str(db)):
        sd, bid, vehs_json, vac = r
        key = (sd, bid)
        assert key in ref["expected_roster"], f"Missing roster key after retry: {key}"
        db_veh = sorted(json.loads(vehs_json))
        assert db_veh == ref["expected_roster"][key]["vehicles"]

    for r in sql(
        "SELECT service_date, block_id, withdrawn_observed_code, "
        "alternative_vehicles, vacancy_possible "
        "FROM fleet_roster_exception", str(db)):
        sd, bid, woc, vehs_json, vac = r
        key = (sd, bid, woc)
        assert key in ref["expected_exceptions"], \
            f"Missing exception key after retry: {key}"
        assert sorted(json.loads(vehs_json)) == \
            ref["expected_exceptions"][key]["alternative_vehicles"]


# The replay verdict uses raw source records and the verifier-owned application.
from timeline_reference import compute_timeline


@pytest.fixture(scope="module")
def timeline_ref():
    result = compute_timeline(APP)
    runs = {(d, t, code): (status, trip) for d, t, _, code, status, trip in result["run_deltas"]}
    blocks = {(d, t, block): (tuple(vs), vacancy) for d, t, _, block, vs, vacancy in result["block_deltas"]}
    keys = {(date.isoformat(), b) for date, ids in result["active_blocks"].items() for b in ids}
    return runs, blocks, keys


def assert_same_entries(actual, expected):
    assert actual.keys() == expected.keys(), (
        f"Missing {len(expected.keys() - actual.keys())}, extra {len(actual.keys() - expected.keys())}. "
        f"First missing: {next(iter(expected.keys() - actual.keys()), None)!r}. "
        f"First extra: {next(iter(actual.keys() - expected.keys()), None)!r}."
    )
    for key, value in expected.items():
        assert actual[key] == value, (key, actual[key], value)


def test_run_changes_at_every_minute(timeline_ref):
    """Every observed trip retains each dated change of its operational decision."""
    expected, _, _ = timeline_ref
    rows = sql("SELECT service_date, minute_epoch, observed_trip_code, status, published_trip_id FROM run_review_timeline")
    actual = {(day, minute, code): (status, trip or None) for day, minute, code, status, trip in rows}
    assert len(actual) == len(rows)
    assert_same_entries(actual, expected)


def test_fleet_changes_at_every_minute(timeline_ref):
    """Every block retains the full set of eligible representatives at each change."""
    _, expected, _ = timeline_ref
    rows = sql("SELECT service_date, minute_epoch, block_id, vehicles, vacancy_possible FROM fleet_roster_timeline")
    actual = {(day, minute, bid): (tuple(sorted(json.loads(vehicles))), bool(vacancy))
              for day, minute, bid, vehicles, vacancy in rows}
    assert len(actual) == len(rows)
    assert_same_entries(actual, expected)


def test_handoff_reports_as_of(timeline_ref):
    """Reports reproduce both registers before service, during service and at final close."""
    runs, blocks, pairs = timeline_ref
    for day in sorted({day for day, _ in pairs}):
        changes = sorted({minute for d, minute, _ in runs if day == d and minute >= 0})
        for cutoff in (0, changes[len(changes) // 2], -1):
            def current(history):
                result = {}
                for (d, t, key), val in sorted(history.items(), key=lambda row: (row[0][1] == -1, row[0][1])):
                    if d == day and (cutoff == -1 or 0 <= t <= cutoff):
                        result[key] = val
                return result
            report = subprocess.run(
                [sys.executable, "manage.py", "timeline_report", "--run-review", "--fleet-roster",
                 "--service-date", day, "--as-of", str(cutoff)], cwd=APP,
                capture_output=True, text=True, check=True, timeout=REPORT_TIMEOUT_SECONDS)
            actual_runs, actual_blocks = {}, {}
            for item in json.loads(report.stdout):
                assert item["service_date"] == day
                if item["type"] == "run_state":
                    actual_runs[item["observed_trip_code"]] = item["status"], item["published_trip_id"] or None
                else:
                    actual_blocks[item["block_id"]] = tuple(sorted(item["vehicles"])), item["vacancy_possible"]
            assert_same_entries(actual_runs, current(runs))
            expected_blocks = {b: ((), True) for d, b in pairs if day == d}
            expected_blocks.update(current(blocks))
            assert_same_entries(actual_blocks, expected_blocks)


def test_timeline_reimport_restores_sparse_history(tmp_path, timeline_ref):
    """Reimport restores missing decisions, removes stale rows and remains repeatable."""
    runs, blocks, _ = timeline_ref
    sandbox = tmp_path / "service"
    shutil.copytree(APP, sandbox, ignore=shutil.ignore_patterns("db.sqlite3", "__pycache__"))
    db = sandbox / "db.sqlite3"
    with sqlite3.connect(f"file:{DB}?mode=ro", uri=True) as src, sqlite3.connect(db) as dst:
        src.backup(dst)
        dst.execute("DELETE FROM run_review_timeline WHERE minute_epoch=(SELECT MIN(minute_epoch) FROM run_review_timeline)")
        dst.execute("INSERT INTO fleet_roster_timeline(service_date,minute_epoch,block_id,vehicles,vacancy_possible) "
                    "SELECT service_date,1,block_id,'[]',1 FROM fleet_roster_timeline LIMIT 1")
    manifest = tmp_path / "replay.jsonl"
    with manifest.open("w") as out:
        for (d, t, code), (status, trip) in runs.items():
            print(json.dumps(dict(type="run_state", service_date=d, minute_epoch=t,
                                 observed_trip_code=code, status=status, published_trip_id=trip)), file=out)
        for (d, t, block), (vehicles, vacant) in blocks.items():
            print(json.dumps(dict(type="block_state", service_date=d, minute_epoch=t,
                                 block_id=block, vehicles=vehicles, vacancy_possible=vacant)), file=out)
    for _ in range(2):
        subprocess.run([sys.executable, "manage.py", "timeline_import", str(manifest)],
                       cwd=sandbox, capture_output=True, text=True, check=True, timeout=REPORT_TIMEOUT_SECONDS)
        run_rows = sql("SELECT service_date, minute_epoch, observed_trip_code, status, published_trip_id FROM run_review_timeline", str(db))
        block_rows = sql("SELECT service_date, minute_epoch, block_id, vehicles, vacancy_possible FROM fleet_roster_timeline", str(db))
        assert_same_entries({(d,t,c): (s,trip or None) for d,t,c,s,trip in run_rows}, runs)
        assert_same_entries({(d,t,b): (tuple(sorted(json.loads(v))),bool(a)) for d,t,b,v,a in block_rows}, blocks)


def _desk_expected(observations, active_trips, platforms):
    """Resolve published claims and count the platforms for each qualifying vehicle."""
    codes = defaultdict(set)
    vehicle_stops = defaultdict(set)
    anchors = defaultdict(Counter)
    for day, code, stop, vehicle, _, _, planned in observations:
        codes[day].add(code)
        if vehicle.strip():
            vehicle_stops[(day, code, vehicle)].add(stop)
        if planned is not None:
            for published in platforms.get((day, stop, planned), ()):
                anchors[day, code][published] += 1

    runs = {}
    witnesses = {}
    for day, seen in codes.items():
        published = active_trips[day]
        reservations = published.keys() & seen
        claims = defaultdict(list)
        iso = date.fromisoformat(day).isoformat()
        for code in seen:
            if code in reservations:
                runs[iso, code] = ("recorded", code)
                continue
            runs[iso, code] = ("review", None)
            ranking = anchors[day, code].most_common(2)
            if not ranking:
                continue
            trip, count = ranking[0]
            if count < 2 or trip in reservations or (len(ranking) == 2 and ranking[1][1] == count):
                continue
            claims[trip].append((count, code))
        for trip, choices in claims.items():
            choices.sort(reverse=True)
            if len(choices) == 1 or choices[0][0] > choices[1][0]:
                runs[iso, choices[0][1]] = ("supported", trip)
    for (day, code, vehicle), stops in vehicle_stops.items():
        iso = date.fromisoformat(day).isoformat()
        _, trip = runs[iso, code]
        if trip is not None and len(stops) >= 2:
            witnesses[iso, active_trips[day][trip], vehicle, code] = trip, len(stops)
    return runs, witnesses


@pytest.fixture(scope="module")
def desk_inputs(reference):
    trips, services, schedule, raw = reference["desk_assets"]
    platforms = defaultdict(set)
    active = {}
    for day, service_ids in services.items():
        ds = day.strftime("%Y%m%d")
        active[ds] = {trip: row["block_id"] for trip, row in trips.items() if row["service_id"] in service_ids}
        for row in schedule:
            trip = row["trip_id"]
            if trip in active[ds]:
                h, m, s = map(int, row["departure_time"].split(":"))
                platforms[ds, row["stop_id"], h*3600 + m*60 + s].add(trip)
    def number(field):
        return int(field) if field not in (None, "") else None
    original = [(r["service_date"], r["trip_id"], r["stop_id"], r["vehicle_id"], number(r["move_timestamp"]),
                 number(r["stop_timestamp"]), number(r["scheduled_departure_time"])) for r in raw]
    return original, active, platforms


def test_read_only_desk_follows_incoming_corrections(tmp_path, desk_inputs):
    """Both registers follow partial delivery, withdrawal and restoration without rebuilding the archive."""
    original, active, platforms = desk_inputs
    day_times = defaultdict(list)
    for d, _, _, _, move, stop, _ in original:
        if move is not None or stop is not None:
            day_times[d].append(move if move is not None else stop)
    cutoff = {day: sorted(ts)[len(ts)//3] for day, ts in day_times.items()}
    partial = [row for row in original if (row[4] or row[5] or float("inf")) <= cutoff[row[0]]]
    # Play back distinct real subsets, including the loss of whole vehicles and missing planned times.
    absent = set(sorted({row[3] for row in original})[::4])
    amended = [row if i % 3 else (*row[:-1], None) for i, row in enumerate(original) if row[3] not in absent]
    db_path = tmp_path / "desk.sqlite3"
    with sqlite3.connect(f"file:{DB}?mode=ro", uri=True) as src, sqlite3.connect(db_path) as writer:
        src.backup(writer)
        writer.execute("PRAGMA trusted_schema=OFF")
        names = set(writer.execute("SELECT name FROM sqlite_master WHERE type='view'").fetchall())
        for name in ("desk_run_review","desk_block_witness"):
            assert (name,) in names, f"Missing duty desk view {name}"
        baseline = writer.execute("SELECT * FROM run_review ORDER BY service_date,observed_trip_code").fetchall()
        with sqlite3.connect(db_path.as_uri() + "?mode=ro",uri=True) as desk:
            desk.execute("PRAGMA trusted_schema=OFF")
            for index, evidence in enumerate((original, partial, amended, [], original)):
                if index:
                    writer.execute("DELETE FROM legacy_lamp_event")
                    writer.executemany("INSERT INTO legacy_lamp_event(service_date,trip_id,stop_id,vehicle_id,"
                                       "move_timestamp,stop_timestamp,scheduled_departure_time) VALUES (?,?,?,?,?,?,?)", evidence)
                    writer.commit()
                expected_runs, expected_witnesses = _desk_expected(evidence, active, platforms)
                rr = desk.execute("SELECT service_date,observed_trip_code,status,published_trip_id FROM desk_run_review").fetchall()
                ww = desk.execute("SELECT service_date,block_id,vehicle_id,observed_trip_code,published_trip_id,platform_count "
                                  "FROM desk_block_witness").fetchall()
                assert len(rr) == len(expected_runs) and len(ww) == len(expected_witnesses)
                assert_same_entries({(d,c):(st,t) for d,c,st,t in rr}, expected_runs)
                assert_same_entries({(d,b,v,c):(t,n) for d,b,v,c,t,n in ww}, expected_witnesses)
        assert writer.execute("SELECT * FROM run_review ORDER BY service_date,observed_trip_code").fetchall() == baseline


def test_dated_desk_answers_and_work(tmp_path, desk_inputs):
    """Other service dates cannot double the work of a live daily lookup, including after corrections."""
    sys.path.insert(0, APP)
    from schedule.management.commands.desk_report import read_register

    originals, active, platforms = desk_inputs
    many, single = tmp_path / "five.sqlite3", tmp_path / "one.sqlite3"
    with sqlite3.connect(f"file:{DB}?mode=ro", uri=True) as source:
        for target in (many, single):
            with sqlite3.connect(target) as dest:
                source.backup(dest)

    def deliver(path, batch):
        with sqlite3.connect(path) as writer:
            writer.execute("PRAGMA trusted_schema=OFF")
            writer.execute("DELETE FROM legacy_lamp_event")
            writer.executemany(
                "INSERT INTO legacy_lamp_event(service_date,trip_id,stop_id,vehicle_id,move_timestamp,"
                "stop_timestamp,scheduled_departure_time) VALUES (?,?,?,?,?,?,?)", batch)

    # A second real delivery omits some incoming rows and some planned times.
    corrected = [r if i % 5 else (*r[:-1], None) for i,r in enumerate(originals) if i % 3]
    for batch in (originals, corrected):
        deliver(many, batch)
        expected_runs, expected_witnesses = _desk_expected(batch, active, platforms)
        for ds in sorted(active):
            iso = date.fromisoformat(ds).isoformat()
            deliver(single, [r for r in batch if r[0] == ds])
            for register, expected in (("runs", expected_runs), ("witnesses", expected_witnesses)):
                rows, full_cost = read_register(many, register, iso)
                subset, single_cost = read_register(single, register, iso)
                assert rows == subset, (register, iso, "unrelated service days changed the answer")
                if register == "runs":
                    actual = {(r["service_date"],r["observed_trip_code"]):
                              (r["status"],r["published_trip_id"]) for r in rows}
                else:
                    actual = {(r["service_date"],r["block_id"],r["vehicle_id"],r["observed_trip_code"]):
                              (r["published_trip_id"],r["platform_count"]) for r in rows}
                assert len(rows) == len(actual)
                assert_same_entries(actual, {k:v for k,v in expected.items() if k[0] == iso})
                assert full_cost <= 2 * single_cost, (
                    f"{register} on {iso}: {full_cost} work units with five days, "
                    f"{single_cost} with one day; limit {2*single_cost}")

from night_reference import expected as expected_relief


@pytest.fixture(scope="module")
def relief(reference):
    return expected_relief(reference, APP)


def relief_rows(query, option_rows=False):
    data = {}
    for row in sql(query):
        if option_rows:
            key = row[:-2]
            listed = json.loads(row[-2])
            assert isinstance(listed, list) and len(listed) == len(set(listed)), key
            assert row[-1] in (0, 1), key
            value = tuple(sorted(listed)), bool(row[-1])
        else:
            key, value = row[:-3], row[-3:]
        assert key not in data, key
        data[key] = value
    return data


def test_relief_shift_figures(relief):
    """Every ordinary and stand-down shift has the exact three dispatch figures."""
    actual = relief_rows("SELECT night,station,withdrawn,covered,same_vehicle,longest FROM relief_shift")
    assert_same_entries(actual, relief[0])


def test_relief_all_ordinary_choices(relief):
    """Every departure includes exactly the optimal incoming runs and spare status."""
    actual = relief_rows("SELECT night,station,departure,arrivals,spare FROM relief_departure", True)
    assert_same_entries(actual, relief[1])


def test_relief_every_stand_down(relief):
    """Only changed departures appear, with the complete revised choices."""
    actual = relief_rows("SELECT night,station,withdrawn,departure,arrivals,spare FROM relief_change", True)
    assert_same_entries(actual, relief[2])


def test_relief_desk_restores_ordinary_plan(relief):
    """The installed reader switches scenarios and recovers the unchanged ordinary plan."""
    summaries, ordinary, changes = relief
    # Take a scenario where the best assignments of several other runs change.
    night, station, withdrawn = Counter(key[:3] for key in changes).most_common(1)[0][0]
    for key in ("", withdrawn, ""):
        args = [sys.executable, "manage.py", "night_relief", night, station]
        if key:
            args.extend(["--stand-down", key])
        display = json.loads(subprocess.check_output(args, cwd=APP, text=True))
        assert (display["covered"], display["same_vehicle"], display["longest"]) == summaries[night, station, key]
        options = {d: changes.get((n, s, key, d), base)
                   for (n, s, d), base in ordinary.items() if (n, s) == (night, station)}
        expected = {d: {"arrivals": list(a), "spare": vacancy} for d, (a, vacancy) in options.items()}
        assert display["departures"] == expected

from dispatch_reference import notices, profiles, reference_desks


@pytest.fixture(scope="module")
def dispatch_inputs(reference, relief):
    return reference_desks(reference, relief, APP)


def keyed_rows(statement, key_size):
    result = {}
    for row in sql(statement):
        key = row[:key_size]
        assert key not in result, ("duplicate register entry", key)
        result[key] = row[key_size:]
    return result


@pytest.fixture(scope="module")
def advance(dispatch_inputs):
    rows = keyed_rows("SELECT night,station,departure,arrival FROM dispatch_base", 3)
    expected = {(n, s, d) for n, desks in dispatch_inputs.items() for s, desk in desks.items() for d in desk.names}
    assert set(rows) == expected, ("advance book coverage", len(rows), len(expected))
    plans = {}
    for n, desks in dispatch_inputs.items():
        for s, desk in desks.items():
            p = tuple(rows[n, s, d][0] for d in desk.names)
            assert p in desk.plans, ("individually possible turns do not form an optimal ordinary plan", n, s)
            plans[n, s] = p
    return plans


@pytest.fixture(scope="module")
def recall_book(dispatch_inputs, advance):
    schedule = {k: t for n, desks in dispatch_inputs.items() for k, t in notices(n, desks).items()}
    cards = keyed_rows("SELECT night,briefing,vehicle,spares,unconfirmed,changed FROM dispatch_score", 3)
    assert cards.keys() == schedule.keys(), ("missing or extra hourly recalls", len(cards), len(schedule))
    delta = keyed_rows("SELECT night,briefing,vehicle,station,departure,arrival FROM dispatch_change", 5)
    patches = defaultdict(dict)
    for (n, clock, v, s, d), (a,) in delta.items():
        assert (n, clock, v) in schedule and s in dispatch_inputs[n], ("unknown recall or desk", n, clock, v, s)
        desk = dispatch_inputs[n][s]
        assert d in desk.outgoing, ("unknown departing run", d)
        i = desk.names.index(d)
        assert a != advance[n, s][i], ("redundant notice", n, clock, v, d)
        patches[n, clock, v, s][d] = a
    return schedule, cards, patches


def test_dispatch_advance_is_jointly_executable(advance, dispatch_inputs):
    """Each preannounced assignment belongs to a complete ordinary optimum for its terminal."""
    assert len(advance) == sum(len(desks) for desks in dispatch_inputs.values())


def test_dispatch_recall_repairs(dispatch_inputs, advance, recall_book):
    """Every rehearsal respects the actual briefing, vehicle recall, local objectives and minimum edit count."""
    schedule, cards, patches = recall_book
    for case, cut in schedule.items():
        n, clock, v = case
        pieces = []
        for s, desk in dispatch_inputs[n].items():
            base = advance[n, s]
            edits = patches.get((*case, s), {})
            plan = tuple(edits.get(d, a) for d, a in zip(desk.names, base))
            issued, banned = desk.restrictions(cut, v)
            assert plan[:issued] == base[:issued], ("already issued", case, s)
            assert all(a is None or not desk.bits.get(a, 0) & banned for a in plan), ("recalled arrival", case, s)
            covered, same, longest = desk.measure(plan)
            actual = (covered, same, longest, len(edits))
            optimal = desk.repair(base, issued, banned)
            assert actual == optimal, (case, s, actual, optimal)
            pieces.append((len(plan) - covered, covered - same, len(edits)))
        total = tuple(map(sum, zip(*pieces)))
        assert cards[case] == total, ("regional card", case, cards[case], total)


def test_dispatch_advance_minimizes_all_regional_recalls(dispatch_inputs, advance):
    """The published book has the best worst-to-best profile across all three terminals."""
    for n, desks in dispatch_inputs.items():
        published = tuple(advance[n, s] for s in sorted(desks))
        chosen = best = None
        for candidate, profile in profiles(desks, notices(n, desks)):
            if best is None or profile < best:
                best = profile
            if candidate == published:
                chosen = profile
        assert chosen is not None
        if chosen != best:
            rank = next(i for i, pair in enumerate(zip(chosen, best), start=1) if pair[0] != pair[1])
            pytest.fail(f"{n}: at regional recall rank {rank}, {chosen[rank-1]} is worse than {best[rank-1]}")


def test_dispatch_report_switches_rehearsals(dispatch_inputs, advance, recall_book):
    """The installed read-only report reconstructs a regional recall and reopens the original book."""
    _, cards, patches = recall_book
    n, clock, v = max(cards, key=lambda case: cards[case][2])
    for scenario in (False, True, False):
        args = [sys.executable, "manage.py", "dispatch_book", n]
        if scenario:
            args += ["--briefing", clock, "--vehicle", v]
        result = json.loads(subprocess.check_output(args, cwd=APP, text=True, timeout=REPORT_TIMEOUT_SECONDS))
        expected = []
        for s, desk in dispatch_inputs[n].items():
            overlay = patches.get((n, clock, v, s), {}) if scenario else {}
            expected.extend([s, d, overlay.get(d, a)] for d, a in zip(desk.names, advance[n, s]))
        assert result["instructions"] == sorted(expected, key=lambda row: (row[0], row[1]))
        assert result["score"] == (list(cards[n, clock, v]) if scenario else None)
