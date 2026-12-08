"""Replay the archive in event-time order to produce a sparse handoff manifest."""
import argparse
import json
import sqlite3
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np
from scipy.optimize import linear_sum_assignment

from fleet_oracle import read_gtfs


def seconds(clock):
    hours, minutes, secs = map(int, clock.split(":"))
    return 3600 * hours + 60 * minutes + secs


def representative_options(weights, vehicles):
    """Find the vehicle and vacancy edges in any maximum-weight assignment."""
    block_count, vehicle_count = weights.shape
    n = block_count + vehicle_count
    full = np.zeros((n, n), dtype=np.int64)
    full[:block_count, :vehicle_count] = weights
    rows, assigned = linear_sum_assignment(full, maximize=True)

    # Trading assigned columns along a cycle preserves the total exactly when
    # the cycle has zero loss. An optimum admits no negative-loss cycle.
    loss = full[rows, assigned][:, None] - full[:, assigned]
    distance = loss.copy()
    for k in range(n):
        distance = np.minimum(distance, distance[:, [k]] + distance[[k], :])
    allowed = np.empty((n, n), dtype=bool)
    allowed[:, assigned] = loss + distance.T == 0

    return [
        (tuple(vehicles[j] for j in np.flatnonzero((weights[i] > 0) & allowed[i, :vehicle_count])),
         bool(allowed[i, vehicle_count:].any()))
        for i in range(block_count)
    ]


def run_decisions(seen, active, proposals):
    decisions = {code: ("recorded", code) if code in active else ("review", None)
                 for code in seen}
    contested = defaultdict(list)
    for code, (trip, score) in proposals.items():
        if trip not in seen:
            contested[trip].append((score, code))
    for trip, claims in contested.items():
        strongest = max(score for score, _ in claims)
        leaders = [code for score, code in claims if score == strongest]
        if len(leaders) == 1:
            decisions[leaders[0]] = ("supported", trip)
    return decisions


def replay(day, batches, trip_blocks, anchors):
    vehicles = sorted({v for batch in batches.values() for _, _, v, _ in batch if v})
    blocks = sorted(set(trip_blocks.values()))
    block_index = {b: i for i, b in enumerate(blocks)}
    vehicle_index = {v: j for j, v in enumerate(vehicles)}
    evidence = defaultdict(set)
    eligible = defaultdict(set)
    scores = defaultdict(Counter)
    seen, proposals = set(), {}
    previous_runs = {}
    previous_fleet = [((), True) for _ in blocks]
    previous_weights = None

    for stamp in sorted(batches, key=lambda t: (t == -1, t)):
        changed = set()
        for code, platform, vehicle, planned in batches[stamp]:
            seen.add(code)
            if vehicle:
                platforms = evidence[code, vehicle]
                platforms.add(platform)
                if len(platforms) == 2:
                    eligible[code].add(vehicle)
            if code not in trip_blocks and planned is not None:
                candidates = anchors.get((platform, planned), ())
                if candidates:
                    scores[code].update(candidates)
                    changed.add(code)
        for code in changed:
            top = scores[code].most_common(2)
            if top[0][1] >= 2 and (len(top) == 1 or top[0][1] > top[1][1]):
                proposals[code] = top[0]
            else:
                proposals.pop(code, None)

        decisions = run_decisions(seen, trip_blocks, proposals)
        weights = np.zeros((len(blocks), len(vehicles)), dtype=np.int64)
        for code, (status, trip) in decisions.items():
            if previous_runs.get(code) != (status, trip):
                yield {"type": "run_state", "service_date": day, "minute_epoch": stamp,
                       "observed_trip_code": code, "status": status, "published_trip_id": trip}
            if trip:
                row = block_index[trip_blocks[trip]]
                for vehicle in eligible[code]:
                    weights[row, vehicle_index[vehicle]] += 1
        previous_runs = decisions
        if previous_weights is not None and np.array_equal(weights, previous_weights):
            continue
        fleet = representative_options(weights, vehicles)
        for block, old, new in zip(blocks, previous_fleet, fleet):
            if old != new:
                yield {"type": "block_state", "service_date": day, "minute_epoch": stamp,
                       "block_id": block, "vehicles": new[0], "vacancy_possible": new[1]}
        previous_weights, previous_fleet = weights, fleet


def manifest(connection):
    trip_block, trip_service, active = read_gtfs()
    scheduled = defaultdict(list)
    for trip, platform, clock in connection.execute(
            "SELECT trip_id, stop_id, departure_time FROM legacy_schedule"):
        scheduled[trip].append((platform, seconds(clock)))
    grouped = defaultdict(lambda: defaultdict(list))
    for day, code, platform, vehicle, planned, instant in connection.execute(
            "SELECT service_date, trip_id, stop_id, vehicle_id, scheduled_departure_time,"
            " COALESCE(move_timestamp, stop_timestamp) FROM legacy_lamp_event"):
        stamp = instant - instant % 60 if instant is not None else -1
        grouped[day][stamp].append((code, platform, vehicle, planned))
    for day, services in sorted(active.items()):
        trips = {trip: block for trip, block in trip_block.items() if trip_service[trip] in services}
        anchors = defaultdict(set)
        for trip in trips:
            for stop_and_time in scheduled[trip]:
                anchors[stop_and_time].add(trip)
        yield from replay(day.isoformat(), grouped[day.strftime("%Y%m%d")], trips, anchors)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    with sqlite3.connect("file:/app/db.sqlite3?mode=ro", uri=True) as db, args.output.open("w") as output:
        for record in manifest(db):
            output.write(json.dumps(record) + "\n")
