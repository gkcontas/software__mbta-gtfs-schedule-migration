Deliver /app/db.sqlite3 for the Red Line, December 24-28, 2025. Preserve the installed software and original records. Repeating imports must leave v2 active, verify_state valid and reports unchanged. Use the published interfaces in /app/HANDOFF.md.

Archive and run review

Keep every observation. Link it only when its trip and platform identify exactly one scheduled stop that service day. For each observed code, reserve its identically named active trip as recorded. Otherwise score each active trip by counting distinct platforms with identical planned departure times. Propose a trip only if its score is at least two and exceeds every other score. For an unreserved trip, mark a claimant supported only if its score exceeds every rival claimant's. All remaining codes are review, without a fallback.

Fleet and history

Each accepted run gives its published block one vote per vehicle seen at two or more distinct platforms. Assign only vehicles with votes, at most once per block and vehicle. Maximize daily votes. fleet_audit lists every vehicle assigned to each block in any maximizing assignment. Flag vacancy if any such assignment leaves it empty. Remove each run's votes separately, keeping decisions fixed. List changed blocks only.

For December 25-28, report departures and observation counts by service day and Boston calendar day through report, /departures and /archive. Use movement time, otherwise stop time, for observations. Start timeline_report with vacant blocks and no runs. Admit readings together by minute per service day. Record first run decisions and all changes at minute start. Admit untimed readings together at close.

desk_report must immediately reflect partial, corrected, withdrawn and restored readings. Show run decisions and voting vehicles with block, observed code, published trip and platform count. Each dated answer must match across one-day and five-day deliveries within twice its single-day work reading.

Night relief and dispatch

Cover Alewife, Ashmont and Braintree from 6 pm to 6 am Boston time starting December 24-27. Assign shifts by scheduled terminal time. Use last-platform stop time for arrivals and first-platform movement for departures. Use platforms appearing once per trip. If missing, scan inward in stop order. Each of the first two available same-kind readings gives the scheduled terminal time plus that reading's observed minus scheduled time. Keep both bounds and the first vehicle. One reading suffices. Omit unmeasured ends.

Pair opposite directions once per end, allowing 2-45 minutes at both extremes. Maximize pairs, then matching known vehicles, then minimize longest possible layover in seconds. night_relief reports these figures and all optimal arrival or spare choices. Withdraw each arrival separately. Report revised figures and changed choices.

Choose an optimal advance plan per desk. Hourly from 6 pm through 5 am, separately recall each vehicle with an arrival's upper bound at or after briefing. Remove those arrivals. Freeze departures whose lower bound precedes briefing. Reapply the three pairing priorities, then minimize changes. dispatch_book minimizes regional triples (spares, unconfirmed pairs, changes) sorted largest first, retaining repeats. At the first differing number prefer the smaller one. Publish any optimum, every recall's totals and changed instructions only.
