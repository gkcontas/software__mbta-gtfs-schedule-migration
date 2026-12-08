"""Independent reconstruction of the night desk from the two original data feeds."""

import csv
import io
import zipfile
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
from scipy.optimize import linear_sum_assignment

BOSTON = ZoneInfo("America/New_York")
NIGHTS = [f"2025-12-{n}" for n in range(24, 28)]
TERMINALS = ["place-alfcl", "place-asmnl", "place-brntn"]


def collect(reference, root):
    trips, _, calls, events = reference["desk_assets"]
    with zipfile.ZipFile(Path(root) / "mbta-redline-extract.zip") as z:
        with z.open("stops.txt") as source:
            stations = {row["stop_id"]: row["parent_station"]
                        for row in csv.DictReader(io.TextIOWrapper(source))}
    by_trip = defaultdict(list)
    for call in calls:
        by_trip[call["trip_id"]].append(call)
    for group in by_trip.values():
        group.sort(key=lambda row: int(row["stop_sequence"]))
    recordings = defaultdict(list)
    for event in events:
        recordings[event["service_date"], event["trip_id"]].append(event)
    shifts = {(night, station): ({}, {}) for night in NIGHTS for station in TERMINALS}
    for day, code, status, trip in reference["expected_review"]:
        if status == "review":
            continue
        calls = by_trip[trip]
        counts = Counter(row["stop_id"] for row in calls)
        rank = {row["stop_id"]: i for i, row in enumerate(calls) if counts[row["stop_id"]] == 1}
        readings = sorted((rank[e["stop_id"]], e) for e in recordings[day.replace("-", ""), code]
                          if e["stop_id"] in rank)
        midnight = datetime.fromisoformat(day).replace(tzinfo=BOSTON)
        for side, (index, column, clock) in enumerate(((-1, "arrival_time", "stop_timestamp"),
                                                       (0, "departure_time", "move_timestamp"))):
            def scheduled(i):
                h, m, s = map(int, calls[i][column].split(":"))
                return midnight + timedelta(hours=h, minutes=m, seconds=s)
            terminal_time = scheduled(index)
            if 6 <= terminal_time.hour < 18:
                continue
            night = terminal_time.date() - timedelta(days=int(terminal_time.hour < 6))
            group = (night.isoformat(), stations[calls[index]["stop_id"]])
            if group not in shifts:
                continue
            samples = [(i, e) for i, e in readings if e[clock]]
            if not samples:
                continue
            if side == 0:
                samples.reverse()
            first_index, first = samples[0]
            direct = first_index == index % len(calls)
            bounds = [int(event[clock]) + int((terminal_time - scheduled(i)).total_seconds())
                      for i, event in samples[:1 if direct else 2]]
            shifts[group][side][day + "/" + code] = (min(bounds), max(bounds), first["vehicle_id"],
                                                      trips[trip]["direction_id"])
    return shifts


def recover(incoming, outgoing):
    arrivals, departures = sorted(incoming), sorted(outgoing)
    a, d = len(arrivals), len(departures)
    # Pad to a square perfect assignment; unused entries have zero value.
    size = a + d
    waits = np.zeros((size, size), dtype=np.int64)
    benefit = np.zeros_like(waits)
    unit = min(a, d) + 1
    for i, dep in enumerate(departures):
        early, late, train, direction = outgoing[dep]
        for j, arr in enumerate(arrivals):
            lo, hi, incoming_train, incoming_direction = incoming[arr]
            if dep != arr and direction != incoming_direction and early - hi >= 120 and late - lo <= 2700:
                waits[i, j] = late - lo
                benefit[i, j] = unit + int(bool(train) and train == incoming_train)

    def assignment(values):
        rows, cols = linear_sum_assignment(-values)
        return int(values[rows, cols].sum()), cols

    for j, withdrawn in enumerate(["", *arrivals]):
        values = benefit.copy()
        if withdrawn:
            values[:, j - 1] = 0
        target, _ = assignment(values)
        # Search the entire time interval instead of assuming which edge will bind.
        low, high = 0, 2700
        while low < high:
            t = (low + high) // 2
            score, _ = assignment(np.where(waits > t, 0, values))
            if score < target:
                low = t + 1
            else:
                high = t
        allowed = np.where(waits > high, 0, values)
        _, selected = assignment(allowed)
        # Each row owns its chosen column. Giving that column to another
        # row creates an exchange. An edge can occur in a tied assignment
        # exactly when the cheapest exchange cycle through it has zero loss.
        permuted = allowed[:, selected]
        losses = np.diag(permuted)[:, None] - permuted
        distances = losses.copy()
        for k in range(size):
            distances = np.minimum(distances, distances[:, k, None] + distances[k, None, :])
        reversible = (losses + distances.T == 0)[:, np.argsort(selected)]
        answer = {}
        for i, dep in enumerate(departures):
            options = tuple(arrivals[k] for k in np.flatnonzero(reversible[i, :a] & (allowed[i, :a] > 0)))
            spare = bool(np.any(reversible[i] & (allowed[i] == 0)))
            answer[dep] = options, spare
        yield withdrawn, (*divmod(target, unit), high), answer


def expected(reference, root):
    summaries, ordinary, changes = {}, {}, {}
    for group, (incoming, outgoing) in collect(reference, root).items():
        for withdrawn, figures, options in recover(incoming, outgoing):
            summaries[(*group, withdrawn)] = figures
            if not withdrawn:
                base = options
                ordinary.update({(*group, dep): row for dep, row in base.items()})
            else:
                changes.update({(*group, withdrawn, dep): row for dep, row in options.items()
                                if row != base[dep]})
    return summaries, ordinary, changes
