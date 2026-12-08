#!/bin/bash
set -euo pipefail
cd /app
manifest=$(mktemp)
review_csv=$(mktemp)
timeline_file=$(mktemp)
fleet_jsonl=$(mktemp)
trap 'rm -f "$timeline_file" "$manifest" "$review_csv" "$fleet_jsonl"' EXIT

python3 - "$manifest" <<'PY'
import csv
import sqlite3
import sys
from collections import defaultdict
from datetime import date, timedelta

WEEKDAYS = ("monday","tuesday","wednesday","thursday","friday","saturday","sunday")

with sqlite3.connect("file:/app/db.sqlite3?mode=ro", uri=True) as conn:
    cals = conn.execute("SELECT service_id,monday,tuesday,wednesday,thursday,"
                        "friday,saturday,sunday,start_date,end_date "
                        "FROM legacy_calendar").fetchall()
    cds = conn.execute("SELECT service_id,date,exception_type "
                      "FROM legacy_calendar_date").fetchall()
    lamps = conn.execute("SELECT service_date,trip_id,stop_id "
                         "FROM legacy_lamp_event ORDER BY 1,2,3").fetchall()
    sts = conn.execute("SELECT trip_id,stop_id,service_id,stop_sequence "
                       "FROM legacy_schedule").fetchall()

dates = [date(2025,12,24) + timedelta(days=i) for i in range(5)]
active_by_date = {}
for d in dates:
    ds = d.strftime("%Y%m%d")
    active = set()
    for svc_id,m,t,w,th,f,sa,su,start,end in cals:
        cal_start = date.fromisoformat(start)
        cal_end = date.fromisoformat(end)
        if cal_start <= d <= cal_end:
            wv = {"monday":m,"tuesday":t,"wednesday":w,"thursday":th,
                  "friday":f,"saturday":sa,"sunday":su}[WEEKDAYS[d.weekday()]]
            if wv == "1":
                active.add(svc_id)
    for svc_id,cd_date,etype in cds:
        if cd_date == ds:
            if etype == "1":
                active.add(svc_id)
            elif etype == "2":
                active.discard(svc_id)
    active_by_date[ds] = active

st_index = defaultdict(set)
for tid,sid,svc,seq in sts:
    st_index[(tid,sid)].add((svc,seq))

with open(sys.argv[1], "w", newline="") as f:
    w = csv.writer(f, lineterminator="\n")
    w.writerow(["service_date","trip_id","stop_id","stop_sequence"])
    for sd_int,tid,sid in lamps:
        sd_iso = f"{sd_int[:4]}-{sd_int[4:6]}-{sd_int[6:]}"
        active = active_by_date[sd_int]
        candidates = sorted({seq for svc,seq in st_index.get((tid,sid),[])
                            if svc in active})
        seq = str(candidates[0]) if len(candidates) == 1 else ""
        w.writerow([sd_iso,tid,sid,seq])
PY

python3 manage.py backfill "$manifest"

python3 - "$review_csv" <<'PY'
import csv
import sqlite3
import sys
from collections import defaultdict
from datetime import date, timedelta

WEEKDAYS = ("monday","tuesday","wednesday","thursday","friday","saturday","sunday")

def secs_to_hhmmss(secs):
    if secs is None:
        return None
    secs = int(secs)
    h = secs // 3600
    m = (secs % 3600) // 60
    s = secs % 60
    return f"{h:02d}:{m:02d}:{s:02d}"

with sqlite3.connect("file:/app/db.sqlite3?mode=ro", uri=True) as conn:
    cals = conn.execute(
        "SELECT service_id,monday,tuesday,wednesday,thursday,"
        "friday,saturday,sunday,start_date,end_date "
        "FROM legacy_calendar").fetchall()
    cds = conn.execute(
        "SELECT service_id,date,exception_type "
        "FROM legacy_calendar_date").fetchall()

    dates = [date(2025,12,24) + timedelta(days=i) for i in range(5)]
    active = {}
    for d in dates:
        ds = d.strftime("%Y%m%d")
        a = set()
        for svc_id,m,t,w,th,f,sa,su,start,end in cals:
            cal_start = date.fromisoformat(start)
            cal_end = date.fromisoformat(end)
            if cal_start <= d <= cal_end:
                wv = {"monday":m,"tuesday":t,"wednesday":w,"thursday":th,
                      "friday":f,"saturday":sa,"sunday":su}[WEEKDAYS[d.weekday()]]
                if wv == "1":
                    a.add(svc_id)
        for svc_id,cd_date,etype in cds:
            if cd_date == ds:
                if etype == "1":
                    a.add(svc_id)
                elif etype == "2":
                    a.discard(svc_id)
        active[ds] = a

    trips = conn.execute(
        "SELECT trip_id, service_id FROM schedule_trip").fetchall()
    trip_svc = {tid: svc for tid, svc in trips}

    st_rows = conn.execute(
        "SELECT trip_id, stop_id, departure_time FROM schedule_stop_time"
    ).fetchall()

    trip_stops = defaultdict(set)
    for tid, sid, dep in st_rows:
        trip_stops[tid].add((sid, dep))

    lamps_all = conn.execute(
        "SELECT service_date, trip_id, stop_id, scheduled_departure_time "
        "FROM legacy_lamp_event ORDER BY 1,2,3").fetchall()

    lamp_obs = defaultdict(lambda: defaultdict(list))
    for sd_int_, tid, sid, sdt in lamps_all:
        lamp_obs[sd_int_][tid].append((sid, sdt))

decisions = []

for sd_int in sorted(lamp_obs.keys()):
    sd_iso = f"{sd_int[:4]}-{sd_int[4:6]}-{sd_int[6:]}"
    obs_trips = dict(lamp_obs[sd_int])
    active_svcs = active[sd_int]

    active_pub_trips = {tid for tid in trip_svc
                        if trip_svc[tid] in active_svcs}

    result = {}
    claimed = set()

    for oc in obs_trips:
        if oc in active_pub_trips:
            result[oc] = ("recorded", oc)
            claimed.add(oc)

    remaining = {oc: obs_trips[oc] for oc in obs_trips if oc not in result}

    proposals = {}

    for oc, events in remaining.items():
        anchors = set()
        for sid, sdt in events:
            if sdt is not None:
                hhmmss = secs_to_hhmmss(sdt)
                if hhmmss:
                    anchors.add((sid, hhmmss))

        if not anchors:
            result[oc] = ("review", None)
            continue

        scores = {}
        for tid in active_pub_trips:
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

    for oc in sorted(obs_trips):
        status, ptid = result[oc]
        decisions.append((sd_iso, oc, status, ptid or ""))

with open(sys.argv[1], "w", newline="") as f:
    w = csv.writer(f, lineterminator="\n")
    w.writerow(["service_date", "observed_trip_code", "status",
                 "published_trip_id"])
    for row in decisions:
        w.writerow(row)

c = defaultdict(int)
for _, _, st, _ in decisions:
    c[st] += 1
print(f"Run review manifest: {len(decisions)} decisions")
for st in sorted(c):
    print(f"  {st}: {c[st]}")
PY

python3 manage.py run_review "$review_csv"

python3 /solution/fleet_oracle.py --output "$fleet_jsonl"
python3 manage.py fleet_audit "$fleet_jsonl"

python3 /solution/timeline_oracle.py --output "$timeline_file"
python3 manage.py timeline_import "$timeline_file"

python3 manage.py rebuild_cache
python3 /solution/desk_oracle.py
python3 manage.py activate_v2
python3 manage.py verify_state
python3 manage.py report 70068 2025-12-25 --basis service
python3 manage.py report 70068 2025-12-25 --basis civil
python3 manage.py report 70068 2025-12-25 --archive --basis service
python3 manage.py report 70068 2025-12-25 --archive --basis civil
python3 manage.py report --run-review --counts
python3 manage.py night_relief --prepare
python3 /solution/night_oracle.py
python3 manage.py dispatch_book --prepare
python3 /solution/dispatch_oracle.py
