#!/usr/bin/env python3
"""The score of a session with no plan to compare with, and of a race. Read by scripts/session_score.py,
which decides what a session is scored against; run that one, never this.

WHY (2026-12-27, the owner's call: "all sessions should be scored, not only the ones that are scheduled").
Until then a session was scored only against a plan, so an unplanned run, a tennis match or an open-water
swim showed a dash.

ITS OWN TERMS, NEVER A GUESSED INTENT. Reading an intent off the session's own data and then scoring the
session on it marks it against itself: it always passes. So an unplanned session is judged only on what
needs no plan:
  * day fit: how hard it was, against that day's recovery score and race window. Both were known before
    it started, so neither is hindsight. Easy fits any day; only too hard costs points;
  * whether it held together: pace or power, second half against the first (finishing faster is no fault);
    reps across the sets of a lift; rests against the athlete's own usual one; the spread of repeated swims;
  * fuel, on a ride or run long enough to need it, by the same rule a planned one uses.
What was not recorded drops out with its reason, and the card names it. A session that recorded nothing
that can be judged is the only one left without a number.

"No targets" is the case between: something was planned (a plan.json session with no intent, a watch workout
that sets no target), but nothing in it can be judged beyond its duration. That is scored as an unplanned
session, plus its duration.

A RACE is scored against its target time (races.json), how it held together, and its fuel. Never on day fit:
the race was the day.

Every weight, band and sentence is formulas.py's.
"""
from __future__ import annotations

import statistics
import sys
from functools import lru_cache
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import athlete  # noqa: E402

A = athlete.current()
import export_dashboard_data as ed  # noqa: E402
import formulas as f  # noqa: E402
import sports  # noqa: E402

MIN_SIGNALS = 2          # a recovery score from one signal (a skin temperature alone) judges nothing
MIN_HALVES_S = 600       # under ten minutes moving, two halves say nothing
MOVING = {"run": 0.5, "swim": 0.2}   # m/s: slower than this is standing still


# --------------------------------------------------------------------------- the day
def allowed_on(date: str, strength: bool = False, races: list | None = None) -> tuple[int, str] | None:
    """(the hardest effort the race windows allow that day, the window in words), or None outside any
    window. Where windows overlap the strictest binds (races.phase_on → also). Race day itself judges
    nothing: a race logged under another sport must not read as a hard day that broke a rule."""
    import races as rc
    try:
        ph = rc.phase_on(date, races)
    except ValueError:      # a race with no windows of its own and no default: never a guess
        return None
    out = []
    for h in [ph, *ph["also"]]:
        name = (h["race"] or {}).get("name")
        if h["window"] == "race":
            return None
        if h["window"] == "easy":        # WINDOW["easy"]: a lighter gym day is fine, heavy work is not
            out.append((1 if strength else 0, f"an easy day before {name}"))
        elif h["window"] == "taper":     # short race-pace efforts stay in
            out.append((2, f"a taper day before {name}"))
        elif h["window"] == "recovery":  # a light gym day from the second day
            out.append((1 if h["intensity"] or (strength and h["day"] > 1) else 0, f"a recovery day after {name}"))
    return min(out) if out else None


@lru_cache(maxsize=None)
def recovery_of(date: str) -> int | None:
    """That morning's recovery score, when at least two signals made it."""
    r = ed.recovery_on(date)
    return r["score"] if r["signals"] >= MIN_SIGNALS else None


def day_fit(level: int | None, recovery: float | None, window: tuple[int, str] | None,
            did: str) -> tuple[float | None, dict | str]:
    """(score, detail), or (None, why not). The strictest of recovery and the race window binds."""
    if level is None:
        return None, "no heart rate, power or sets recorded to say how hard it was"
    if level > 0 and recovery is None and window is None:
        return None, "no recovery score for that day"
    marks = []
    if recovery is not None:
        marks.append((f.recovery_fit(level, recovery), f"recovery {round(recovery)} that morning"))
    if window is not None:
        marks.append((f.window_fit(level, window[0]), window[1]))
    x, against = min(marks, key=lambda m: m[0]) if marks else (1.0, "easy suits any day")
    word = f.EFFORT_WORDS[level]
    return x, {"level": word, "recovery": recovery, "window": window[1] if window else None,
               "planned_text": against, "done_text": f"{word}: {did}", "miss": f"a {word} session on {against}",
               "short": "too hard for the day", "good": "the effort suited the day"}


def effort_of(a: dict, grp: str, if_: float | None = None, threshold_hr: float | None = None,
              sets: int | None = None) -> tuple[int | None, str]:
    """(formulas.effort_level, what it was read from in words) for one cached activity."""
    secs = a.get("movingDuration") or a.get("duration") or 0
    if sets is not None:
        return f.effort_level(sets=sets), f"{sets} working sets"
    z = {r.get("zoneNumber"): r.get("secsInZone") or 0
         for r in ed.load(f"activity_{a['activityId']}_hrzones.json") or [] if isinstance(r, dict)}
    if not any(z.values()):
        z = {n: a.get(f"hrTimeInZone_{n}") or 0 for n in range(1, 6)}
    has = any(z.values())
    z4 = sum(v for n, v in z.items() if n and n >= 4) if has else None
    z3 = sum(v for n, v in z.items() if n and n >= 3) if has else None
    hr = a.get("averageHR")
    level = f.effort_level(z3_s=z3, z4_s=z4, seconds=secs, if_=if_, avg_hr=hr, threshold_hr=threshold_hr, sport=grp)
    if level is None:
        return None, ""
    if level == 2 and if_ is not None and if_ >= f.EFFORT_IF[1]:
        return level, f"IF {if_:.2f}"
    if has:
        return level, (f"{round(z4 / 60)} min in zone 4 and up" if level == 2 or (level == 0 and z4 >= 60)
                       else f"{round(z3 / 60)} min in zone 3 and up")
    return level, f"average heart rate {round(hr)}" if hr and threshold_hr else f"IF {if_:.2f}"


# --------------------------------------------------------------------------- did it hold together
def fade(first: float, second: float, full: float, zero: float, what: str) -> tuple[float, dict]:
    """The second half against the first (speed or power): only a fade costs."""
    drop = first / second - 1 if what == "pace" else 1 - second / first
    word = ("slower" if drop > 0 else "faster") if what == "pace" else ("lower" if drop > 0 else "higher")
    done = f"second half {abs(round(drop * 100, 1))} % {word}"
    return f.linear(max(0.0, drop), full, zero), {
        "basis": what, "drop": round(drop, 3), "planned_text": f"held to the end · within {round(full * 100)} %",
        "done_text": done, "miss": done, "short": "faded", "good": f"the {what} held to the end"}


def halves(speed1: list | None, p1: list | None, grp: str) -> tuple[float | None, dict | str]:
    """A run's or an open-water swim's pace, or a ride's normalized power, by halves of the moving time.
    A ride without power has none: its speed is the wind's and the road's."""
    if grp == "bike":
        ped = p1 or []
        if len(ped) < MIN_HALVES_S or not any(ped):
            return None, "no power recorded"
        h = len(ped) // 2
        n1, n2 = f.normalized_power(ped[:h]), f.normalized_power(ped[h:])
        if not n1 or not n2:
            return None, "no power recorded"
        return fade(n1, n2, f.RIDE_FADE_FULL, f.RIDE_FADE_ZERO, "power")
    moving = [v for v in speed1 or [] if v > MOVING.get(grp, 0.5)]
    if len(moving) < MIN_HALVES_S:
        return None, "no speed recorded for ten minutes or more"
    h = len(moving) // 2
    return fade(sum(moving[:h]) / h, sum(moving[h:]) / (len(moving) - h), f.RUN_SPLIT_FULL, f.RUN_SPLIT_ZERO, "pace")


def lifts(raw: list, *, unnamed=(None, None)) -> dict:
    """An unplanned gym session's own evenness, from its raw exerciseSets (ACTIVE and REST, in order):
    {held: (score, detail) | (None, why), rest_even: …, sets: working sets}.

    Reps are compared only between sets of one exercise at ONE load, so a pyramid or a back-off set is
    never a miss. Rests are compared with the exercise's own median, so no rest is called wrong for being
    long: only for being unlike the others."""
    import strength_sessions as ss
    active = []
    for i, s in enumerate(raw):
        if s.get("setType") != "ACTIVE":
            continue
        rest = 0.0
        for nxt in raw[i + 1:]:
            if nxt.get("setType") == "ACTIVE":
                break
            rest += nxt.get("duration") or 0
        active.append((s, ss.pair(s), rest))
    keep = {id(s) for s in ed.strip_warmups([s for s, _, _ in active])}
    working = [x for x in active if id(x[0]) in keep and ed.is_logged_work(x[0])]
    by_key: dict[tuple, list] = {}
    for x in working:
        if x[1] != unnamed:
            by_key.setdefault(x[1], []).append(x)
    kept, lost, hits, rests = [], 0, 0, 0
    for sets in by_key.values():
        by_load: dict[tuple, list] = {}
        for s, _, _ in sets:
            reps = s.get("repetitionCount")
            by_load.setdefault((round((s.get("weight") or 0) / 1000, 1), bool(reps)), []).append(reps or s.get("duration"))
        for (_, counted), vals in by_load.items():
            kept += [min(1.0, v / vals[0]) for v in vals[1:]]
            lost += sum(max(0, vals[0] - v) for v in vals[1:]) if counted else 0
        between = [r for _, _, r in sets[:-1] if r > 0]
        if len(between) >= 2:
            mid = statistics.median(between)
            hits += sum(f.REST_BAND[0] <= r / mid <= f.REST_BAND[1] for r in between)
            rests += len(between)
    if kept:
        x = sum(kept) / len(kept)
        done = f"{round(x * 100)} % of the first set's reps kept"
        held = (x, {"sets": len(kept), "planned_text": "the first set's reps, at the same load", "done_text": done,
                    "miss": f"{round(lost)} reps lost across the later sets" if lost else done, "short": "reps dropped",
                    "good": "the reps held across the sets"})
    else:
        held = (None, "no exercise with two sets at one load")
    if rests:
        even = (hits / rests, {"in_band": hits, "rests": rests, "planned_text": f"{rests} rests like the others",
                               "done_text": f"{hits}", "miss": f"{rests - hits} of {rests} rests unlike the others",
                               "short": "rests uneven", "good": "the rests stayed even"})
    else:
        even = (None, "no exercise with two rests to compare")
    return {"held": held, "rest_even": even, "sets": len(working)}


def swim_sets(reps: list) -> tuple[float | None, dict | str]:
    """The pace spread of repeated swims: consecutive reps of one distance and stroke, two or more.
    `reps` are session_review's intervals."""
    groups, cur = [], []
    for r in reps:
        same = cur and (r["metres"], r.get("stroke")) == (cur[-1]["metres"], cur[-1].get("stroke"))
        if not same:
            groups.append(cur)
            cur = []
        cur.append(r)
    groups = [g for g in [*groups, cur] if len(g) > 1]
    spreads = [(f.spread([r["pace_100"] for r in g]), len(g)) for g in groups]
    spreads = [(s, n) for s, n in spreads if s is not None]
    if not spreads:
        return None, "no repeated swims of one distance to compare"
    worst = max(s for s, _ in spreads)
    return (sum(f.band_score(s, *f.PACE_CV_BAND) * n for s, n in spreads) / sum(n for _, n in spreads),
            {"sets": len(spreads), "worst_spread": round(worst, 3),
             "planned_text": f"even sets · within {round(f.PACE_CV_BAND[0] * 100)} %",
             "done_text": f"spread {round(worst * 100, 1)} % at worst", "miss": f"a set's pace spread {round(worst * 100, 1)} %",
             "short": "uneven", "good": "the repeated swims stayed even"})


# --------------------------------------------------------------------------- length and fuel
def duration_part(planned_min: float | None, moving_s: float) -> tuple[float, dict] | None:
    if not planned_min:
        return None
    from session_score import _hm
    done = moving_s / 60
    return f.linear(abs(done / planned_min - 1), f.DURATION_FULL, f.DURATION_ZERO), {
        "planned_min": planned_min, "done_min": round(done), "planned_text": _hm(planned_min), "done_text": _hm(done),
        "miss": f"{_hm(done)} against {_hm(planned_min)} planned", "short": "too long" if done > planned_min else "cut short",
        "good": "it ran the time planned"}


FUEL_INTENT = ("endurance", "tempo", "threshold")   # effort level → the intent the carbohydrate rule reads


def fuel_part(a: dict, grp: str, level: int | None) -> tuple[float | None, dict | str] | None:
    """What was taken against what a session of this length and effort needs (formulas.carb_band), or None
    when the rule asks for nothing: a short session, a sport nobody eats in, no products set up by then."""
    import fuel
    secs = a.get("movingDuration") or a.get("duration") or 0
    if grp not in fuel.DUE_GROUPS or level is None:
        return None
    cfg, cat = fuel.load_cfg(A), fuel.catalog()
    rec = next((r for r in fuel.load_log(A)["records"] if r["activity_id"] == a["activityId"]), None)
    if rec is None and not fuel.is_due(a, grp, cfg, False):
        return None
    want = fuel.for_session({"intent": FUEL_INTENT[level], "duration_min": secs / 60, "date": a["startTimeLocal"][:10],
                             "sport": (a.get("activityType") or {}).get("typeKey")}, cfg, cat)
    if not want or not want.get("total_g"):
        return None
    asked = min(want["total_g"], want.get("planned_g") or want["total_g"])
    if rec is None:
        return None, "not logged"
    if not rec["items"] and rec.get("note"):
        return None, "logged as a note, with no grams"
    g = fuel.summary(rec, a)["g"]
    return min(1.0, g / asked), {"planned_g": asked, "taken_g": g, "planned_text": f"{asked} g for this length and effort",
                                 "done_text": f"{g} g · you", "miss": f"fuel {g} g of {asked} g", "short": "fuel short",
                                 "good": "the fuel covered it", "measure": "taken ÷ what the session needed · from your log"}


# --------------------------------------------------------------------------- the two scores
def _collect(got: dict) -> tuple[dict, dict, dict]:
    scores, dropped, detail = {}, {}, {}
    for k, r in got.items():
        if r is None:
            continue
        if r[0] is None:
            dropped[k] = r[1]
        else:
            scores[k], detail[k] = r
    return scores, dropped, detail


def _streams(a: dict, grp: str) -> tuple[list | None, list | None]:
    """(speed, pedalling power) at 1 Hz. A run's wrist power is not the bike's scale, so it is never read."""
    import endurance_metrics as em
    s = em.streams(ed.load(f"activity_{a['activityId']}_details.json"))
    speed = f.resample_1hz(s["t"], s["speed"]) if "speed" in s else None
    power = f.resample_1hz(s["t"], s["power"]) if "power" in s and grp == "bike" else None
    return speed, power


def _finish(kind: str, got: dict, **kw) -> dict:
    import session_score as sc
    scores, dropped, detail = _collect(got)
    if not scores:
        why = "; ".join(dict.fromkeys(r for r in dropped.values() if r != "not logged"))
        return sc.excluded(f"Too little was recorded to score it: {why or 'nothing that can be judged'}.")
    # Coverage guards a PLAN's score: how much of what was agreed could be judged. Here nothing was agreed,
    # so the number claims only the parts it names, and the summary says which could not be read.
    return sc.assemble(kind, scores, 1.0, None, None, dropped, detail, **kw)


def score_open(a: dict, grp: str, *, untargeted: str | None = None, planned_min: float | None = None,
               intended: bool = False, against: str | None = None) -> dict:
    """One session on its own terms. `untargeted`: something WAS planned, and this sentence says why it
    can't be judged. `intended`: that plan named how hard it should be, so the effort was agreed and the
    day is not held against it."""
    tk = (a.get("activityType") or {}).get("typeKey")
    date, moving = a["startTimeLocal"][:10], a.get("movingDuration") or a.get("duration") or 0
    got: dict = {}
    if tk == "strength_training":
        kind, raw = "open_strength", (ed.load(f"activity_{a['activityId']}_sets.json") or {}).get("exerciseSets") or []
        r = lifts(raw)
        got |= {"held": r["held"], "rest_even": r["rest_even"]}
        level, did = effort_of(a, grp, sets=r["sets"] or None)
    else:
        import endurance_metrics as em
        lthr = (em.thresholds().get("threshold_hr") or {}).get("value")
        if_ = None
        if grp in ("bike", "run"):
            kind = "open_endurance"
            if grp == "bike":
                if_ = (em.analyse(a["activityId"])["metrics"].get("if") or {}).get("value")
            got["fade"] = halves(*_streams(a, grp), grp)
        elif grp == "swim":
            import session_review as sr
            kind = "open_swim"
            got["open_swim_pacing"] = (swim_sets(sr.analyse_swim(a)["intervals"]) if tk == "lap_swimming"
                                       else halves(*_streams(a, grp), grp))
        else:
            kind = "open_other"
        level, did = effort_of(a, grp, if_, lthr)
    if not intended:
        # Easy suits any day: only a harder session needs that day's recovery, which reads a month of files.
        got["day_fit"] = day_fit(level, recovery_of(date) if level else None,
                                 allowed_on(date, tk == "strength_training") if level else None, did)
    got["duration"] = duration_part(planned_min, moving)
    got["fuel"] = fuel_part(a, grp, level)
    return _finish(kind, got, basis="untargeted" if untargeted else "open",
                   lead=untargeted or "No plan to compare with, so it's scored on its own terms.") | {"against": against}


def race_of(a: dict, day: list[dict], races: list | None = None) -> dict | None:
    """The race this activity was, or None: the one its result names, else the longest activity of the
    race's sport on race day — and only if it lasted at least half the target, so a warm-up jog, or a
    race that was called off, is never read as the race."""
    import races as rc
    races = rc.load(A) if races is None else races
    date, aid = a["startTimeLocal"][:10], a["activityId"]
    for r in rc.racing(races):
        if r["date"] != date:
            continue
        named = (r.get("result") or {}).get("activity_id")
        if named:
            if int(named) == aid:
                return r
            continue
        keys = (rc.RACE_KINDS.get(r.get("kind")) or {}).get("type_keys") or ()
        took = lambda x: x.get("elapsedDuration") or x.get("duration") or 0  # noqa: E731
        same = [x for x in day if (x.get("activityType") or {}).get("typeKey") in keys]
        under = (r.get("target") or {}).get("under")
        if (same and max(same, key=took)["activityId"] == aid and under and took(a) >= rc.seconds(under) / 2):
            return r
    return None


def score_race(a: dict, grp: str, race: dict) -> dict | None:
    """A race against its target time, or None when it has none (it is then scored as any other session)."""
    import races as rc
    under = (race.get("target") or {}).get("under")
    if not under:
        return None
    want, res = rc.seconds(under), race.get("result") or {}
    took = rc.seconds(res["time"]) if res.get("time") else a.get("elapsedDuration") or a.get("duration") or 0
    got: dict = {}
    if race.get("entry") == "dnf":
        got["target"] = (None, "the race was not finished")
    else:
        over = took / want - 1
        gap = rc.clock(abs(took - want))
        got["target"] = (f.linear(max(0.0, over), f.RACE_OVER_FULL, f.RACE_OVER_ZERO),
                         {"target_s": want, "took_s": round(took), "planned_text": f"under {under}", "done_text": rc.clock(took),
                          "miss": f"{gap} over the target", "short": "over target", "good": "the target was met"})
    if grp in ("bike", "run"):
        got["fade"] = halves(*_streams(a, grp), grp)
        got["fuel"] = fuel_part(a, grp, 2)
    return _finish("race", got, basis="race", lead=f"{race['name']}, against your target of {under}.") | {
        "against": f"your target for {race['name']}"}
