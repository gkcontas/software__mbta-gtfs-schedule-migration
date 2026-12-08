"""Independent timeline reference: derives every run-state and block-state
transition from raw GTFS zip and LAMP CSV.  Returns maps used by verifier
tests; no sys.argv, no scratch writes, no hard-coded answers.

Usage (from test_outputs.py):
    from timeline_reference import compute_timeline
    ref = compute_timeline(APP)  # APP is /app
"""

import csv
import collections as col
import datetime as dt
import gzip
import io
import zipfile

import numpy as np
from scipy.optimize import linear_sum_assignment

WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday",
            "friday", "saturday", "sunday")
DAYS = [dt.date(2025, 12, 24) + dt.timedelta(days=i) for i in range(5)]
UNDATED_SENTINEL = -1


def compute_timeline(app_dir):
    """Return dict with run_deltas, block_deltas, and active_blocks.

    run_deltas: list of [service_date_iso, minute_epoch, "run",
                         observed_trip_code, status, published_trip_id]
    block_deltas: list of [service_date_iso, minute_epoch, "block",
                           block_id, [vehicles], vacancy_possible]
    active_blocks: {dt.date: set of block_id}
    """
    zip_path = f"{app_dir}/mbta-redline-extract.zip"
    lamp_path = f"{app_dir}/lamp_events.csv.gz"

    with zipfile.ZipFile(zip_path) as z:
        def _rows(name):
            with z.open(name + ".txt") as f:
                return list(csv.DictReader(
                    io.TextIOWrapper(f, encoding="utf-8-sig")))
        trips_raw = _rows("trips")
        stops_raw = _rows("stop_times")
        cals_raw = _rows("calendar")
        excs_raw = _rows("calendar_dates")

    by_day = col.defaultdict(lambda: col.defaultdict(list))
    with gzip.open(lamp_path, "rt") as f:
        for r in csv.DictReader(f):
            ts = r.get("move_timestamp") or r.get("stop_timestamp")
            minute = (int(ts) // 60 * 60) if ts else UNDATED_SENTINEL
            by_day[r["service_date"]][minute].append(r)

    run_deltas = []
    block_deltas = []
    active_blocks_out = {}

    for ds, times in sorted(by_day.items()):
        day = dt.date.fromisoformat(ds)
        iso = day.isoformat()

        active = {c["service_id"] for c in cals_raw
                  if c["start_date"] <= ds <= c["end_date"]
                  and c[WEEKDAYS[day.weekday()]] == "1"}
        for x in excs_raw:
            if x["date"] == ds:
                if x["exception_type"] == "1":
                    active.add(x["service_id"])
                elif x["exception_type"] == "2":
                    active.discard(x["service_id"])

        trip_block_map = {t["trip_id"]: t["block_id"]
                          for t in trips_raw
                          if t["service_id"] in active and t.get("block_id")}
        blocks = sorted(set(trip_block_map.values()))
        block_idx = {b: i for i, b in enumerate(blocks)}
        active_blocks_out[day] = set(blocks)

        anchor_index = col.defaultdict(set)
        for st in stops_raw:
            if st["trip_id"] in trip_block_map:
                dep_sec = _hhmmss_to_seconds(st["departure_time"])
                anchor_index[(st["stop_id"], dep_sec)].add(st["trip_id"])

        vehicles = sorted({
            r["vehicle_id"]
            for rs in times.values()
            for r in rs if r.get("vehicle_id")
        })
        veh_idx = {v: i for i, v in enumerate(vehicles)}

        claim = {}
        old_run = {}
        eligible = col.defaultdict(set)
        evidence = col.defaultdict(set)
        seen = set()
        anchor_counts = col.defaultdict(col.Counter)
        prev_weights = None
        old_block = [([], True) for _ in blocks]

        for minute, batch in sorted(times.items(), key=lambda pair: _sort_key(pair[0])):
            touched = set()

            for r in batch:
                oc = r["trip_id"]
                v = r.get("vehicle_id", "")
                p = r["stop_id"]
                touched.add(oc)
                seen.add(oc)

                if v:
                    evidence[(oc, v)].add(p)
                    if len(evidence[(oc, v)]) >= 2:
                        eligible[oc].add(v)

                sdt = r.get("scheduled_departure_time")
                if oc not in trip_block_map and sdt:
                    for pt in anchor_index.get((p, int(sdt)), []):
                        anchor_counts[oc][pt] += 1

            for oc in touched:
                lead = anchor_counts[oc].most_common(2)
                if lead and lead[0][1] >= 2 and \
                   (len(lead) == 1 or lead[0][1] > lead[1][1]):
                    claim[oc] = lead[0]
                else:
                    claim.pop(oc, None)

            cur = {oc: ("recorded", oc)
                   if oc in trip_block_map else ("review", None)
                   for oc in seen}

            race = col.defaultdict(list)
            for oc, (pt, votes) in claim.items():
                if pt not in seen and pt in trip_block_map:
                    race[pt].append((votes, oc))
            for pt, cases in race.items():
                max_n = max(cases)[0]
                top = [oc for n, oc in cases if n == max_n]
                if len(top) == 1:
                    cur[top[0]] = ("supported", pt)

            n_blocks = len(blocks)
            n_veh_total = n_blocks + max(len(vehicles), 1) if vehicles \
                and blocks else n_blocks
            W = np.zeros((n_blocks, n_veh_total), dtype="int64")
            for oc, (kind, pt) in cur.items():
                if pt and pt in trip_block_map:
                    bid = trip_block_map[pt]
                    if bid in block_idx:
                        for v in eligible.get(oc, set()):
                            if v in veh_idx:
                                W[block_idx[bid], veh_idx[v]] += 1

            for oc in sorted(cur):
                ks = cur[oc]
                if old_run.get(oc) != ks:
                    status, ptid = ks
                    run_deltas.append(
                        [iso, minute, "run", oc, status, ptid])

            old_run = cur

            key = W.tobytes()
            if key != prev_weights:
                curr = _assignment_poss(W, blocks, vehicles)
                for i, (vw, vac) in enumerate(zip(old_block, curr)):
                    if vw != vac:
                        block_deltas.append(
                            [iso, minute, "block",
                             blocks[i], list(vac[0]),
                             vac[1]])
                prev_weights = key
                old_block = curr

    run_deltas.sort(key=lambda x: (x[0], _sort_key(x[1]), x[3]))
    block_deltas.sort(key=lambda x: (x[0], _sort_key(x[1]), x[3]))

    return {
        "run_deltas": run_deltas,
        "block_deltas": block_deltas,
        "active_blocks": active_blocks_out,
    }


def _hhmmss_to_seconds(t):
    h, m, s = map(int, t.split(":"))
    return h * 3600 + m * 60 + s


def _sort_key(v):
    return (v == UNDATED_SENTINEL, v)


def _score(weights):
    rows, columns = linear_sum_assignment(weights, maximize=True)
    return int(weights[rows, columns].sum())


def _assignment_poss(W, blocks, vehicles):
    """Return list of (vehicles_list, vacancy_possible) per block."""
    S = _score(W)
    n_blocks = len(blocks)
    n_veh = len(vehicles)
    ans = []
    for i in range(n_blocks):
        sub = np.delete(W, i, axis=0)
        opts = set()
        for j in range(n_veh):
            if W[i, j] == 0:
                continue
            sj = np.delete(sub, j, axis=1)
            sj_score = _score(sj)
            if sj_score + W[i, j] == S:
                opts.add(vehicles[j])
        vac = _score(sub) == S
        ans.append((sorted(opts), vac))
    return ans
