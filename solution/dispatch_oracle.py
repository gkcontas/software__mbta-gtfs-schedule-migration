"""Choose one advance dispatch book before any of the three desks hears a recall."""
import itertools
import json
import sqlite3
from datetime import datetime, timedelta

import numpy as np
from scipy.optimize import linear_sum_assignment

from night_oracle import BOSTON, NIGHTS, TERMINALS, movements


class Desk:
    def __init__(self, db, night, station, ends):
        self.arrivals, self.departures = [sorted(group) for group in ends]
        self.n = len(self.departures)
        self.width = len(self.arrivals)
        self.gap = np.full((self.n, self.width), 2701, dtype=int)
        self.same = np.zeros_like(self.gap)
        for i, (d, od, vehicle, early, late) in enumerate(self.departures):
            for j, (a, ad, witness, first, last) in enumerate(self.arrivals):
                if a != d and od != ad and early - last >= 120 and late - first <= 2700:
                    self.gap[i, j] = late - first
                    self.same[i, j] = int(bool(vehicle) and vehicle == witness)
        self.target = db.execute("SELECT covered,same_vehicle,longest FROM relief_shift "
                                 "WHERE night=? AND station=? AND withdrawn=''", (night, station)).fetchone()
        self.ordinary = []
        by_key = {a[0]: j for j, a in enumerate(self.arrivals)}
        choices = {}
        for d, opts, spare in db.execute("SELECT departure,arrivals,spare FROM relief_departure "
                                          "WHERE night=? AND station=?", (night, station)):
            choices[d] = [by_key[a] for a in json.loads(opts)] + ([-1] if spare else [])
        for plan in itertools.product(*(choices[d[0]] for d in self.departures)):
            used = [a for a in plan if a >= 0]
            if len(used) != self.target[0] or len(set(used)) != len(used):
                continue
            kept = sum(self.same[i, a] for i, a in enumerate(plan) if a >= 0)
            if kept == self.target[1]:
                self.ordinary.append(plan)
        assert self.ordinary

    def recall(self, plan, stamp, vehicle):
        pulled = {j for j, a in enumerate(self.arrivals) if a[2] == vehicle and a[4] >= stamp}
        if pulled.isdisjoint(plan):
            return (self.n - self.target[0], self.target[0] - self.target[1], 0), plan
        free = [i for i, d in enumerate(self.departures) if d[3] >= stamp]
        fixed = [(i, a) for i, a in enumerate(plan) if i not in free and a >= 0]
        busy = pulled | {a for _, a in fixed}
        available = [j for j in range(self.width) if j not in busy]
        gap = self.gap[np.ix_(free, available)]
        unit = self.n + 1
        # Each free row can always reserve a spare on a separate dummy column.
        weight = unit + self.same[np.ix_(free, available)]
        dummies = np.zeros((len(free), len(free)), dtype=int)
        def matrix(limit):
            return np.hstack((np.where(gap <= limit, weight, -unit * unit), dummies))
        def optimum(cost):
            rr, cc = linear_sum_assignment(cost, maximize=True)
            return int(cost[rr, cc].sum())
        target = optimum(matrix(2700))
        floor = max((self.gap[i, a] for i, a in fixed), default=0)
        limits = sorted({floor, *gap[(gap > floor) & (gap <= 2700)].tolist()})
        left, right = 0, len(limits) - 1
        while left < right:
            mid = (left + right) // 2
            if optimum(matrix(limits[mid])) == target:
                right = mid
            else:
                left = mid + 1
        cost = matrix(limits[left]) * unit
        for row, i in enumerate(free):
            if plan[i] == -1:
                cost[row, len(available):] += 1
            elif plan[i] in available:
                cost[row, available.index(plan[i])] += 1
        rows, cols = linear_sum_assignment(cost, maximize=True)
        outcome = list(plan)
        for row, col in zip(rows, cols):
            outcome[free[row]] = available[col] if col < len(available) else -1
        covered = sum(a >= 0 for a in outcome)
        confirmed = sum(self.same[i, a] for i, a in enumerate(outcome) if a >= 0)
        return (self.n - covered, covered - int(confirmed), sum(a != b for a, b in zip(plan, outcome))), tuple(outcome)

    def instructions(self, plan):
        for departure, a in zip(self.departures, plan):
            yield departure[0], None if a < 0 else self.arrivals[a][0]


def rehearsals(night, desks):
    start = datetime.fromisoformat(night).replace(hour=18, tzinfo=BOSTON)
    for i in range(12):
        when = start + timedelta(hours=i)
        stamp = int(when.timestamp())
        vehicles = {a[2] for desk in desks for a in desk.arrivals if a[2] and a[4] >= stamp}
        for v in sorted(vehicles):
            yield when.strftime("%H:%M"), stamp, v


def publish(db):
    ends = movements(db)
    for name in ("dispatch_base", "dispatch_score", "dispatch_change"):
        db.execute("DELETE FROM " + name)
    for night in NIGHTS:
        desks = [Desk(db, night, s, ends[night, s]) for s in TERMINALS]
        notices = list(rehearsals(night, desks))
        results = [{p: [desk.recall(p, stamp, v) for _, stamp, v in notices] for p in desk.ordinary}
                   for desk in desks]
        def grade(plans):
            totals = [tuple(map(sum, zip(*(r[p][j][0] for r, p in zip(results, plans)))))
                      for j in range(len(notices))]
            return tuple(sorted(totals, reverse=True))
        chosen = min(itertools.product(*(desk.ordinary for desk in desks)), key=grade)
        for station, desk, p in zip(TERMINALS, desks, chosen):
            db.executemany("INSERT INTO dispatch_base VALUES (?,?,?,?)",
                           ((night, station, d, a) for d, a in desk.instructions(p)))
        for index, (clock, _, vehicle) in enumerate(notices):
            incident = (night, clock, vehicle)
            scores = []
            for station, desk, p, r in zip(TERMINALS, desks, chosen, results):
                score, amended = r[p][index]
                scores.append(score)
                db.executemany("INSERT INTO dispatch_change VALUES (?,?,?,?,?,?)",
                               ((*incident, station, d, a) for (d, a), old, new in
                                zip(desk.instructions(amended), p, amended) if old != new))
            db.execute("INSERT INTO dispatch_score VALUES (?,?,?,?,?,?)", (*incident, *map(sum, zip(*scores))))


if __name__ == "__main__":
    with sqlite3.connect("/app/db.sqlite3") as conn:
        publish(conn)
