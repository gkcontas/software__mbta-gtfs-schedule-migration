"""Score dispatch books as feasible witnesses; tied optimal books are interchangeable."""
import itertools
from datetime import datetime, timedelta
from functools import lru_cache

from night_reference import BOSTON, collect


def notices(night, desks):
    start = datetime.fromisoformat(night + "T18:00:00").replace(tzinfo=BOSTON)
    result = {}
    for hour in range(12):
        current = start + timedelta(hours=hour)
        cut = int(current.timestamp())
        seen = {vehicle for desk in desks.values() for _, last, vehicle, _ in desk.incoming.values()
                if vehicle and last >= cut}
        for vehicle in sorted(seen):
            result[night, current.strftime("%H:%M"), vehicle] = cut
    return result


class ReferenceDesk:
    def __init__(self, ends, summary, marginals):
        self.incoming, self.outgoing = ends
        self.names = sorted(self.outgoing, key=lambda d: (self.outgoing[d][0], d))
        keys = sorted(self.incoming)
        self.bits = {a: 1 << j for j, a in enumerate(keys)}
        self.turns = []
        for dep in self.names:
            start, end, vehicle, direction = self.outgoing[dep]
            options = {None: (0, 0, 0, 0)}
            for a, (first, last, tag, inbound) in self.incoming.items():
                if dep == a or direction == inbound or start - last < 120 or end - first > 2700:
                    continue
                options[a] = self.bits[a], 1, int(bool(tag) and tag == vehicle), end - first
            self.turns.append(options)
        self.future = [0] * len(self.names)
        live = 0
        for i in reversed(range(len(self.names))):
            self.future[i] = live
            for bit, _, _, _ in self.turns[i].values():
                live |= bit
        # Only ordinary options appearing in some tied optimum need consideration.
        # Enforce the joint optimum again after taking their Cartesian product.
        cuts = [list(marginals[d][0]) + ([None] if marginals[d][1] else []) for d in self.names]
        self.plans = {}
        for plan in itertools.product(*cuts):
            used = [a for a in plan if a is not None]
            if len(used) != len(set(used)):
                continue
            if self.measure(plan) == summary:
                self.plans[plan] = sum(self.bits[a] for a in used)
        assert self.plans
        self.summary = summary

    def measure(self, plan):
        covered = matches = longest = 0
        used = set()
        for choices, a in zip(self.turns, plan):
            assert a in choices, ("ineligible turn", a)
            if a is not None:
                assert a not in used, ("arrival used twice", a)
                used.add(a)
            _, count, match, seconds = choices[a]
            covered += count
            matches += match
            longest = max(longest, seconds)
        return covered, matches, longest

    @lru_cache(maxsize=None)
    def restrictions(self, cut, vehicle):
        banned = sum(self.bits[a] for a, (_, last, tag, _) in self.incoming.items()
                     if tag == vehicle and last >= cut)
        issued = sum(self.outgoing[d][0] < cut for d in self.names)
        return issued, banned

    @lru_cache(maxsize=None)
    def repair(self, plan, issued, banned):
        if not (self.plans[plan] & banned):
            return (*self.summary, 0)
        # At a given departure keep only reservations that can occur again
        # later. Compare equal frontiers; the rest of the night is identical.
        def walk(ceiling):
            states = {0: (0, 0, 0)}
            for i, choices in enumerate(self.turns):
                edges = [(bit, count, match, layover, int(a != plan[i]))
                         for a, (bit, count, match, layover) in choices.items()
                         if not bit & banned and (i >= issued or a == plan[i])
                         and (ceiling is None or layover <= ceiling)]
                next_states = {}
                for used, (covered, matches, last) in states.items():
                    for bit, count, match, layover, edit in edges:
                        if used & bit:
                            continue
                        key = (used | bit) & self.future[i]
                        final = min(last, -layover) if ceiling is None else last - edit
                        score = (covered + count, matches + match, final)
                        if key not in next_states or score > next_states[key]:
                            next_states[key] = score
                states = next_states
            return states[0]
        count, same, negative_peak = walk(None)
        check_count, check_same, negative_edits = walk(-negative_peak)
        assert (check_count, check_same) == (count, same)
        return count, same, -negative_peak, -negative_edits

    def card(self, plan, cut, vehicle):
        count, same, _, edits = self.repair(plan, *self.restrictions(cut, vehicle))
        return len(plan) - count, count - same, edits


def reference_desks(reference, relief, root):
    summaries, options, _ = relief
    nights = {}
    for (n, s), ends in collect(reference, root).items():
        marginals = {d: row for (night, station, d), row in options.items() if (night, station) == (n, s)}
        nights.setdefault(n, {})[s] = ReferenceDesk(ends, summaries[n, s, ""], marginals)
    return nights


def profiles(desks, rehearsals):
    stations = sorted(desks)
    numbers = {}
    for s in stations:
        desk = desks[s]
        for p in desk.plans:
            numbers[s, p] = [desk.card(p, cut, v) for (_, _, v), cut in rehearsals.items()]
    for plans in itertools.product(*(desks[s].plans for s in stations)):
        cards = [tuple(map(sum, zip(*parts))) for parts in zip(*(numbers[s, p] for s, p in zip(stations, plans)))]
        yield plans, tuple(sorted(cards, reverse=True))
