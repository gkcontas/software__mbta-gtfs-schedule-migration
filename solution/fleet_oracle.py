#!/usr/bin/env python3
"""Fleet audit oracle: compute block roster and withdrawal exceptions
from GTFS assets, LAMP data, and run-review decisions.

Reads /app/db.sqlite3 for run_review and LAMP events.
Reads /app/mbta-redline-extract.zip for GTFS blocks and calendars.
Outputs JSON lines manifest to stdout or file.

Usage:
  python3 fleet_oracle.py [--output manifest.jsonl]
"""

import csv
import io
import json
import os
import sqlite3
import sys
import zipfile
from collections import defaultdict
from datetime import date as date_cls, timedelta

import numpy as np

try:
    from scipy.optimize import linear_sum_assignment
    HAS_SCIPY = True
except ImportError:
    HAS_SCIPY = False

APP = os.environ.get("APP_DIR", "/app")
DAYS = [date_cls(2025, 12, 24) + timedelta(days=i) for i in range(5)]
WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday",
            "friday", "saturday", "sunday"]


def main():
    output_path = None
    args = sys.argv[1:]
    if len(args) >= 2 and args[0] == "--output":
        output_path = args[1]

    if not HAS_SCIPY:
        print("scipy not available", file=sys.stderr)
        sys.exit(1)

    trip_block, trip_svc, active_svcs = read_gtfs()
    observed = read_run_review()
    active_blocks = active_blocks_per_day(trip_block, trip_svc, active_svcs)
    votes = build_votes(observed, trip_block)

    rows = []

    for sd in DAYS:
        blocks = sorted(active_blocks.get(sd, set()))
        vehicles = sorted(votes["vehicles"].get(sd, set()))

        if not blocks:
            for bid in sorted(active_blocks.get(sd, set())):
                rows.append({
                    "type": "roster",
                    "service_date": sd.isoformat(),
                    "block_id": bid,
                    "vehicles": [],
                    "vacancy_possible": True,
                })
            continue

        veh_idx = {v: i for i, v in enumerate(vehicles)}
        W = make_weight_matrix(blocks, veh_idx,
                               votes["matrix"].get(sd, {}),
                               None)

        base_opt, base_sol = solve_assignment(W)
        base_best = all_best_edges(W, len(blocks), len(vehicles),
                                   base_opt, base_sol)
        base_vacancy = vacancy_per_block(W, len(blocks), base_opt)

        for bid in blocks:
            bi = blocks.index(bid)
            veh_set = base_best.get(bi, set())
            vac = bool(base_vacancy.get(bi, True))
            rows.append({
                "type": "roster",
                "service_date": sd.isoformat(),
                "block_id": bid,
                "vehicles": sorted(vehicles[j] for j in veh_set if j < len(vehicles)),
                "vacancy_possible": vac,
            })

        sd_runs = [
            (oc, rv_sig)
            for (s, oc), rv_sig in votes["run_vote_keys"].items()
            if s == sd
        ]
        withdrawal_cache = {}

        for oc, rv_sig in sd_runs:
            if rv_sig in withdrawal_cache:
                alt_best, alt_vacancy = withdrawal_cache[rv_sig]
            else:
                W_alt = make_weight_matrix(
                    blocks, veh_idx,
                    votes["matrix"].get(sd, {}),
                    rv_sig)
                alt_opt, alt_sol = solve_assignment(W_alt)
                alt_best = all_best_edges(
                    W_alt, len(blocks), len(vehicles),
                    alt_opt, alt_sol)
                alt_vacancy = vacancy_per_block(W_alt, len(blocks), alt_opt)
                withdrawal_cache[rv_sig] = (alt_best, alt_vacancy)

            for bid in blocks:
                bi = blocks.index(bid)
                new_veh_set = {j for j in alt_best.get(bi, set())
                               if j < len(vehicles)}
                base_veh_set = {j for j in base_best.get(bi, set())
                                if j < len(vehicles)}
                new_vac = bool(alt_vacancy.get(bi, True))
                base_vac = bool(base_vacancy.get(bi, True))
                if new_veh_set != base_veh_set or new_vac != base_vac:
                    rows.append({
                        "type": "exception",
                        "service_date": sd.isoformat(),
                        "block_id": bid,
                        "withdrawn_observed_code": oc,
                        "alternative_vehicles": sorted(
                            vehicles[j] for j in new_veh_set),
                        "vacancy_possible": new_vac,
                    })

    if output_path:
        with open(output_path, "w") as f:
            for row in rows:
                f.write(json.dumps(row) + "\n")
        n_roster = sum(1 for r in rows if r["type"] == "roster")
        n_exc = sum(1 for r in rows if r["type"] == "exception")
        print(f"Fleet audit written to {output_path}: "
              f"{n_roster} roster, {n_exc} exceptions",
              file=sys.stderr)
    else:
        for row in rows:
            print(json.dumps(row))


def read_gtfs():
    zip_path = os.path.join(APP, "mbta-redline-extract.zip")
    trip_block = {}
    trip_svc = {}
    with zipfile.ZipFile(zip_path) as z:
        with z.open("trips.txt") as f:
            for row in csv.DictReader(io.TextIOWrapper(f)):
                tid = row["trip_id"]
                bid = row.get("block_id", "")
                svc = row.get("service_id", "")
                if bid:
                    trip_block[tid] = bid
                    trip_svc[tid] = svc
        with z.open("calendar.txt") as f:
            cals = {c["service_id"]: c
                    for c in csv.DictReader(io.TextIOWrapper(f))}
        with z.open("calendar_dates.txt") as f:
            cds = list(csv.DictReader(io.TextIOWrapper(f)))

    active_svcs = {}
    for d in DAYS:
        a = set()
        for sid, cal in cals.items():
            s = date_cls.fromisoformat(cal["start_date"])
            e = date_cls.fromisoformat(cal["end_date"])
            if s <= d <= e and cal[WEEKDAYS[d.weekday()]] == "1":
                a.add(sid)
        for ex in cds:
            ed = date_cls.fromisoformat(ex["date"])
            if ed == d:
                if ex["exception_type"] == "1":
                    a.add(ex["service_id"])
                elif ex["exception_type"] == "2":
                    a.discard(ex["service_id"])
        active_svcs[d] = a

    return trip_block, trip_svc, active_svcs


def active_blocks_per_day(trip_block, trip_svc, active_svcs):
    result = {}
    for d in DAYS:
        active = active_svcs[d]
        blocks = set()
        for tid, bid in trip_block.items():
            if trip_svc.get(tid) in active:
                blocks.add(bid)
        result[d] = blocks
    return result


def read_run_review():
    db_path = os.path.join(APP, "db.sqlite3")
    observed = defaultdict(dict)
    with sqlite3.connect(f"file:{db_path}?mode=ro", uri=True) as c:
        rows = c.execute(
            "SELECT service_date, observed_trip_code, published_trip_id "
            "FROM run_review WHERE status IN ('recorded','supported')"
        ).fetchall()
        for sdate, oc, ptid in rows:
            observed[date_cls.fromisoformat(sdate)][oc] = ptid
    return observed


def build_votes(observed, trip_block):
    db_path = os.path.join(APP, "db.sqlite3")
    raw = defaultdict(lambda: defaultdict(lambda: defaultdict(set)))

    with sqlite3.connect(f"file:{db_path}?mode=ro", uri=True) as c:
        for sd_int, trip_id, stop_id, vehicle_id in c.execute(
            "SELECT service_date, trip_id, stop_id, vehicle_id "
            "FROM legacy_lamp_event WHERE vehicle_id != ''"
        ):
            sd = date_cls(int(sd_int[:4]), int(sd_int[4:6]), int(sd_int[6:]))
            oc = trip_id
            vid = vehicle_id.strip()
            if not vid:
                continue
            if sd not in observed or oc not in observed[sd]:
                continue
            raw[sd][oc][vid].add(stop_id)

    vote_matrix = {}
    vehicles_per_day = defaultdict(set)
    run_vote_keys = {}

    for sd in raw:
        sd_votes = {}
        sd_run_keys = {}
        for oc in raw[sd]:
            ptid = observed[sd][oc]
            bid = trip_block.get(ptid, "")
            if not bid:
                continue
            edge_keys = []
            for vid, stops in raw[sd][oc].items():
                if len(stops) >= 2:
                    sd_votes[(bid, vid)] = sd_votes.get((bid, vid), 0) + 1
                    vehicles_per_day[sd].add(vid)
                    edge_keys.append((bid, vid))
            if edge_keys:
                sd_run_keys[oc] = frozenset(edge_keys)
        if sd_votes:
            vote_matrix[sd] = sd_votes
        for oc, ek in sd_run_keys.items():
            run_vote_keys[(sd, oc)] = ek

    return {
        "matrix": vote_matrix,
        "vehicles": dict(vehicles_per_day),
        "run_vote_keys": run_vote_keys,
    }


def make_weight_matrix(blocks, veh_idx, vote_dict, exclude_sig):
    """Build a square cost matrix for the assignment problem.

    Uses |B|+|V| square: real block rows x (real vehicle cols + dummy cols).
    Dense: zero-vote edges are cost 0 but only dummy columns offer vacancy.
    exclude_sig: frozenset of (block, vehicle) keys to decrement by 1.
    """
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
        if exclude_sig and (bid, vid) in exclude_sig:
            cnt = count - 1
        if cnt > 0:
            cost[bi, vi] = -float(cnt)

    return cost


def solve_assignment(cost):
    """Solve maximum-weight assignment. Returns (total_weight, solution_edges)."""
    ri, ci = linear_sum_assignment(cost)
    total = 0.0
    edges = set()
    for i, j in zip(ri, ci):
        if i < len(cost) and j < len(cost) and cost[i, j] < 0:
            total += -cost[i, j]
            edges.add((i, j))
    return float(total), edges


def all_best_edges(cost, n_blocks, n_veh, base_opt, base_sol):
    """Return dict mapping block index -> set of vehicle column indices
    that appear in at least one optimal assignment."""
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
            reduced = drop_row_col(cost, i, j)
            if reduced is None:
                continue
            red_opt, _ = solve_assignment(reduced)
            if abs(red_opt + (-w) - base_opt) < 1e-6:
                result[i].add(j)

    return dict(result)


def vacancy_per_block(cost, n_blocks, base_opt):
    """Return dict mapping block index -> bool: can this block be vacant
    in some optimal assignment? Tests every block independently."""
    result = {}
    for i in range(n_blocks):
        reduced = drop_row(cost, i)
        if reduced is None:
            result[i] = True
            continue
        red_opt, _ = solve_assignment(reduced)
        result[i] = abs(red_opt - base_opt) < 1e-6

    return result


def drop_row_col(cost, r, c):
    """Remove row r and column c, pad back to square."""
    n = cost.shape[0]
    keep_r = [i for i in range(n) if i != r]
    keep_c = [j for j in range(n) if j != c]
    return _pad_square(cost[np.ix_(keep_r, keep_c)])


def drop_row(cost, r):
    """Remove row r, keep all columns, pad back to square."""
    n = cost.shape[0]
    keep_r = [i for i in range(n) if i != r]
    return _pad_square(cost[np.ix_(keep_r, list(range(n)))])


def _pad_square(sub):
    m = sub.shape[0]
    k = sub.shape[1]
    if m == 0 or k == 0:
        return None
    pad = max(m, k)
    if pad == m and pad == k:
        return sub
    out = np.zeros((pad, pad), dtype=np.float64)
    out[:m, :k] = sub[:m, :k]
    return out


if __name__ == "__main__":
    main()
