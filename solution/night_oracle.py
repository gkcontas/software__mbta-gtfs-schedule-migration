"""Build the relief desk registers from the accepted runs and their observed clocks."""

import csv
import io
import json
import sqlite3
import zipfile
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import numpy as np
from scipy.optimize import linear_sum_assignment


BOSTON = ZoneInfo("America/New_York")
TERMINALS = ("place-alfcl", "place-asmnl", "place-brntn")
NIGHTS = tuple(f"2025-12-{d}" for d in range(24, 28))


def seconds(clock):
    h, m, s = map(int, clock.split(":"))
    return 3600 * h + 60 * m + s


def movements(db):
    with zipfile.ZipFile("/app/mbta-redline-extract.zip") as feed:
        with feed.open("stops.txt") as source:
            parents = {r["stop_id"]: r["parent_station"] for r in csv.DictReader(io.TextIOWrapper(source))}
    stops = defaultdict(list)
    for trip, stop, arrival, departure in db.execute(
        "SELECT trip_id,stop_id,arrival_time,departure_time FROM schedule_stop_time ORDER BY trip_id,stop_sequence"
    ):
        stops[trip].append((stop, seconds(arrival), seconds(departure)))
    incoming = defaultdict(dict)
    for day, code, stop, vehicle, stopped, moved in db.execute(
        "SELECT service_date,trip_id,stop_id,vehicle_id,stop_timestamp,move_timestamp FROM legacy_lamp_event"
    ):
        incoming[day, code][stop] = (vehicle, stopped, moved)
    shifts = {(n, t): ([], []) for n in NIGHTS for t in TERMINALS}
    for day, code, trip, direction in db.execute(
        "SELECT r.service_date,r.observed_trip_code,r.published_trip_id,t.direction_id "
        "FROM run_review r JOIN schedule_trip t ON r.published_trip_id=t.trip_id"
    ):
        midnight = int(datetime.fromisoformat(day).replace(tzinfo=BOSTON).timestamp())
        obs = incoming[day.replace("-", ""), code]
        timetable = stops[trip]
        counts = Counter(s for s, _, _ in timetable)
        for side, order in enumerate((timetable[::-1], timetable)):
            field = side + 1
            target, scheduled = order[0][0], order[0][field]
            station = parents[target]
            local = datetime.fromtimestamp(midnight + scheduled, BOSTON)
            night = (local - timedelta(hours=18)).date().isoformat()
            if (night, station) not in shifts or 6 <= local.hour < 18:
                continue
            estimates = []
            for platform, arr, dep in order:
                record = obs.get(platform)
                if counts[platform] != 1 or not record or record[field] is None:
                    continue
                estimate = record[field] + scheduled - (arr, dep)[side]
                estimates.append((estimate, record[0]))
                if platform == target or len(estimates) == 2:
                    break
            if estimates:
                times = [ts for ts, _ in estimates]
                shifts[night, station][side].append(
                    (day + "/" + code, direction, estimates[0][1], min(times), max(times)))
    return shifts


def best(weights):
    if not weights.size:
        return 0
    rows, cols = linear_sum_assignment(weights, maximize=True)
    return int(weights[rows, cols].sum())


def plans(arrivals, departures):
    width = len(arrivals)
    height = len(departures)
    unit = height + 1
    # Zero weight reserves enough independent spares for all departures.
    weights = np.zeros((height, width + height), dtype=int)
    gap = np.zeros_like(weights)
    for i, (out, direction, train, start, end) in enumerate(departures):
        for j, (inc, inbound, vehicle, lo, hi) in enumerate(arrivals):
            if out != inc and direction != inbound and start - hi >= 120 and end - lo <= 2700:
                weights[i, j] = unit + int(bool(train) and train == vehicle)
                gap[i, j] = end - lo

    def evaluate(removed):
        values = weights.copy()
        if removed is not None:
            values[:, removed] = 0
        target = best(values)
        limits = sorted({0, *gap[values > 0].tolist()})
        low, high = 0, len(limits) - 1
        while low < high:
            mid = (low + high) // 2
            if best(np.where(gap <= limits[mid], values, 0)) == target:
                high = mid
            else:
                low = mid + 1
        longest = limits[low]
        allowed = np.where(gap <= longest, values, 0)
        choices = {}
        for i, (key, *_) in enumerate(departures):
            rest = np.delete(allowed, i, axis=0)
            spare = best(rest) == target
            options = []
            for j in np.flatnonzero(allowed[i]):
                if allowed[i, j] + best(np.delete(rest, j, axis=1)) == target:
                    options.append(arrivals[j][0])
            choices[key] = (json.dumps(sorted(options)), int(spare))
        return (*divmod(target, unit), longest), choices

    for removed in [None, *range(width)]:
        label = "" if removed is None else arrivals[removed][0]
        score, choices = evaluate(removed)
        yield label, score, choices


def main():
    with sqlite3.connect("/app/db.sqlite3") as db:
        for table in ("relief_shift", "relief_departure", "relief_change"):
            db.execute("DELETE FROM " + table)
        for (night, station), (arrivals, departures) in movements(db).items():
            for withdrawn, score, options in plans(arrivals, departures):
                db.execute("INSERT INTO relief_shift VALUES (?,?,?,?,?,?)", (night, station, withdrawn, *score))
                if not withdrawn:
                    base = options
                    db.executemany("INSERT INTO relief_departure VALUES (?,?,?,?,?)",
                                   ((night, station, key, *result) for key, result in base.items()))
                else:
                    db.executemany("INSERT INTO relief_change VALUES (?,?,?,?,?,?)",
                                   ((night, station, withdrawn, key, *result) for key, result in options.items()
                                    if result != base[key]))


if __name__ == "__main__":
    main()
