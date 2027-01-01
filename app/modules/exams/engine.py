"""Marks into results. All rules come from the plan, so a board's scheme is data.

For each subject a pupil takes: each component counts marks / maximum times its weight.
Absent counts as zero. Exempt leaves the component out and the remaining weights are
scaled up to 100. A best-of group (say the best 2 of 3 periodic tests) counts the mean of
the best n of its components at the group's weight, in place of their own weights.
The subject percent is rounded half up to two decimals; the grade and the pass check both
use the rounded whole percent, so a 32.5 is a D and a pass, never a D and a fail. A
subject is passed at the plan's pass percent, and also in each kind (theory,
practical, internal) where the plan asks; a best-of group's counted members count in
their own kind. Failing in up to the supplementary limit gives
"supplementary", more gives "fail". Any mark missing, or a sheet not yet approved, gives
"incomplete" with what is missing. A pupil exempt in every component of a subject (a
pupil excused from the third language) gets "exempt" in that subject, which is left out
of the average and the failure count."""

import itertools
from dataclasses import dataclass, field
from decimal import ROUND_CEILING, ROUND_HALF_UP, Decimal
from typing import Any

D0 = Decimal(0)
D100 = Decimal(100)


@dataclass(frozen=True)
class Comp:
    code: str
    kind: str
    max_marks: Decimal
    weight: Decimal


@dataclass(frozen=True)
class Mark:
    marks: Decimal | None
    absent: bool = False
    exempt: bool = False


@dataclass
class SubjectResult:
    subject: str
    percent: Decimal | None
    grade: str | None
    passed: bool | None
    parts: dict[str, Any] = field(default_factory=dict)
    missing: list[str] = field(default_factory=list)
    exempt: bool = False
    # marks short of a pass, when only the subject percent failed (not a kind); grace uses it
    short_of: int | None = None


def r2(x: Decimal) -> Decimal:
    return x.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def whole(x: Decimal) -> int:
    return int(x.quantize(Decimal(1), rounding=ROUND_HALF_UP))


def grade_for(percent: Decimal, bands: list[dict[str, Any]]) -> str | None:
    w = whole(percent)
    for b in bands:
        if int(b["from"]) <= w <= int(b["to"]):
            return str(b["grade"])
    return None


def check_bands(bands: list[dict[str, Any]]) -> None:
    from app.core.http.errors import ValidationFailed

    spans = sorted((int(b["from"]), int(b["to"])) for b in bands)
    if not spans or spans[0][0] != 0 or spans[-1][1] != 100:
        raise ValidationFailed("Bands run from 0 to 100", code="exams.bands")
    for (_a1, b1), (a2, _) in itertools.pairwise(spans):
        if a2 != b1 + 1:
            raise ValidationFailed("Bands have no gaps or overlaps", code="exams.bands")
    for a, b in spans:
        if a > b:
            raise ValidationFailed("Each band runs low to high", code="exams.bands")


def check_weights(comps: list[Comp], best_of: list[dict[str, Any]]) -> None:
    from app.core.http.errors import ValidationFailed

    codes = {c.code for c in comps}
    grouped: set[str] = set()
    total = D0
    for g in best_of:
        members = set(g.get("of", []))
        if (
            not members <= codes
            or len(members) < int(g.get("count", 0))
            or int(g.get("count", 0)) < 1
        ):
            raise ValidationFailed(
                "A best-of group names its components and how many count", code="exams.best_of"
            )
        if members & grouped:
            raise ValidationFailed("A component is in one group at most", code="exams.best_of")
        grouped |= members
        total += Decimal(str(g["weight"]))
    total += sum((c.weight for c in comps if c.code not in grouped), D0)
    if total != D100:
        raise ValidationFailed(f"Weights add up to {total}, not 100", code="exams.weights")


def subject_result(
    subject: str,
    comps: list[Comp],
    marks: dict[str, Mark | None],
    best_of: list[dict[str, Any]],
    bands: list[dict[str, Any]],
    pass_percent: Decimal,
    pass_each_kind: bool,
) -> SubjectResult:
    def blank(m: Mark | None) -> bool:
        return m is None or (m.marks is None and not m.absent and not m.exempt)

    missing = [c.code for c in comps if blank(marks.get(c.code))]
    if missing:
        return SubjectResult(subject, None, None, None, missing=missing)

    def frac(c: Comp) -> Decimal | None:
        m = marks[c.code]
        assert m is not None
        if m.exempt:
            return None
        if m.absent or m.marks is None:
            return D0
        return min(m.marks, c.max_marks) / c.max_marks

    by = {c.code: c for c in comps}
    grouped = {code for g in best_of for code in g["of"]}
    parts: dict[str, Any] = {}
    for c in comps:
        m = marks[c.code]
        parts[c.code] = (
            None
            if m is None
            else ("exempt" if m.exempt else "absent" if m.absent else str(m.marks))
        )
    # What counts: (kind, fraction, weight) per component. A best-of group counts its best
    # n members, each at an equal share of the group's weight, so the subject percent is
    # the group mean at the group weight, and each counted member also counts in its kind.
    pieces: list[tuple[str, Decimal, Decimal]] = []
    got = D0
    weight = D0
    for c in comps:
        if c.code in grouped:
            continue
        f = frac(c)
        if f is not None:
            pieces.append((c.kind, f, c.weight))
            got += f * c.weight
            weight += c.weight
    for g in best_of:
        vals = sorted(
            ((f, by[code].kind) for code in g["of"] if (f := frac(by[code])) is not None),
            key=lambda x: x[0],
            reverse=True,
        )[: int(g["count"])]
        if not vals:
            continue
        gw = Decimal(str(g["weight"]))
        got += sum((f for f, _ in vals), D0) / len(vals) * gw
        weight += gw
        pieces.extend((kind, f, gw / len(vals)) for f, kind in vals)
    if weight == 0:  # nothing left to count: the pupil is exempt from the subject
        return SubjectResult(subject, None, None, None, parts, exempt=True)
    percent = r2(got / weight * D100)
    passed = whole(percent) >= pass_percent
    kinds_ok = True
    if pass_each_kind:
        for kind in {k for k, _, _ in pieces}:
            kw = sum((w for k, _, w in pieces if k == kind), D0)
            kg = sum((f * w for k, f, w in pieces if k == kind), D0)
            if kw and whole(kg / kw * D100) < pass_percent:
                kinds_ok = False
    short = None
    if not passed and kinds_ok:
        short = int((pass_percent - whole(percent)).to_integral_value(rounding=ROUND_CEILING))
    return SubjectResult(
        subject,
        percent,
        grade_for(percent, bands),
        passed and kinds_ok,
        parts,
        short_of=short,
    )


@dataclass(frozen=True)
class Rules:
    """A school's own exam rules, each off unless switched on.

    Best of five (CBSE classes 10 and 12): with more than five subjects, the overall
    percent and the result come from the five best subjects, at least `languages_in_five`
    of them languages (where the pupil has that many). A subject left out doesn't count,
    passed or not, as when an additional subject replaces a failed one.

    Grace marks: a pupil who fails in no more than `grace_subjects` subjects, each only on
    the subject percent, and who needs no more than `grace_marks` marks in all to pass
    them, passes with those marks shown as grace. Grace is given only when it makes the
    pupil pass; the percents stay as marked."""

    best_of_five: bool = False
    languages_in_five: int = 1
    grace_marks: int = 0
    grace_subjects: int = 0


@dataclass
class Overall:
    percent: Decimal | None
    grade: str | None
    result: str
    missing: list[str]
    left_out: list[str] = field(default_factory=list)  # subjects outside the best five
    grace: dict[str, int] = field(default_factory=dict)  # subject: grace marks


def best_five(
    counted: list[SubjectResult], languages: frozenset[str], need: int
) -> list[SubjectResult]:
    """The five best subjects, the best `need` languages among them."""
    if len(counted) <= 5:
        return counted

    def key(s: SubjectResult) -> tuple[Decimal, str]:
        return (-(s.percent or D0), s.subject)

    langs = sorted((s for s in counted if s.subject in languages), key=key)[:need]
    rest = sorted((s for s in counted if s not in langs), key=key)
    return langs + rest[: 5 - len(langs)]


def settle(
    subjects: list[SubjectResult],
    bands: list[dict[str, Any]],
    supplementary_max: int,
    rules: Rules = Rules(),
    languages: frozenset[str] = frozenset(),
) -> Overall:
    """The overall percent, grade and result from a pupil's subjects."""
    missing = [f"{s.subject}: {', '.join(s.missing)}" for s in subjects if s.missing]
    counted = [s for s in subjects if not s.exempt]
    if missing or not counted:
        return Overall(None, None, "incomplete", missing or ["no subjects"])
    left_out: list[str] = []
    if rules.best_of_five and len(counted) > 5:
        five = best_five(counted, languages, rules.languages_in_five)
        left_out = [s.subject for s in counted if s not in five]
        counted = [s for s in counted if s in five]
    pct = r2(sum((s.percent or D0 for s in counted), D0) / len(counted))
    failed = [s for s in counted if not s.passed]
    grace: dict[str, int] = {}
    if (
        failed
        and rules.grace_marks > 0
        and len(failed) <= rules.grace_subjects
        and all(s.short_of is not None for s in failed)
        and sum(s.short_of or 0 for s in failed) <= rules.grace_marks
    ):
        grace = {s.subject: int(s.short_of or 0) for s in failed}
        failed = []
    n = len(failed)
    result = "pass" if n == 0 else ("supplementary" if n <= supplementary_max else "fail")
    return Overall(pct, grade_for(pct, bands), result, [], left_out, grace)


def overall(
    subjects: list[SubjectResult], bands: list[dict[str, Any]], supplementary_max: int
) -> tuple[Decimal | None, str | None, str, list[str]]:
    o = settle(subjects, bands, supplementary_max)
    return o.percent, o.grade, o.result, o.missing


CBSE_BANDS = [
    {"grade": "A1", "from": 91, "to": 100, "remark": "Outstanding"},
    {"grade": "A2", "from": 81, "to": 90, "remark": "Excellent"},
    {"grade": "B1", "from": 71, "to": 80, "remark": "Very good"},
    {"grade": "B2", "from": 61, "to": 70, "remark": "Good"},
    {"grade": "C1", "from": 51, "to": 60, "remark": "Above average"},
    {"grade": "C2", "from": 41, "to": 50, "remark": "Average"},
    {"grade": "D", "from": 33, "to": 40, "remark": "Pass"},
    {"grade": "E", "from": 0, "to": 32, "remark": "Needs improvement"},
]


def with_supplementary(
    comps: list[Comp],
    marks: dict[str, Mark | None],
    supp_marks: Decimal | None,
    supp_max: Decimal,
    absent: bool,
    best_of: list[dict[str, Any]],
    bands: list[dict[str, Any]],
    pass_percent: Decimal,
    pass_each_kind: bool,
) -> tuple[Decimal, bool, bool]:
    """A subject worked out again after a supplementary exam. The exam replaces the
    theory: each theory component gets the supplementary share of its own maximum, and
    the practical and internal marks the pupil already has stay. So under CBSE 25 of 80 in
    theory with 18 of 20 internal is 43% and a pass. A plan with no theory component has
    the whole subject replaced. Absent from the supplementary exam is a fail."""
    if absent or supp_marks is None:
        return D0, False, True
    share = min(supp_marks, supp_max) / supp_max
    theory = {c.code for c in comps if c.kind == "theory"} or {c.code for c in comps}
    again: dict[str, Mark | None] = dict(marks)
    for c in comps:
        if c.code in theory:
            again[c.code] = Mark(r2(share * c.max_marks))
    got = subject_result("", comps, again, best_of, bands, pass_percent, pass_each_kind)
    if got.percent is None:
        return D0, False, False
    return got.percent, bool(got.passed), False


def after_supplementary(
    subjects: list[dict[str, Any]],
    result: str,
    outcomes: dict[str, tuple[Decimal, bool, bool]],
) -> str:
    """Adds each supplementary exam (subject: percent, passed, absent) to its subject and
    settles the result: every failed subject passed gives "supp_passed", any failed again
    gives "fail", and with some still to sit the result stays "supplementary". A pass
    keeps the first attempt's percent and grade, as boards print it, with the
    supplementary result beside them."""
    if result != "supplementary" or not outcomes:
        return result
    failed = [
        s for s in subjects if not s.get("passed") and not s.get("exempt") and not s.get("left_out")
    ]
    done = 0
    for s in failed:
        entry = outcomes.get(s["subject"])
        if entry is None:
            continue
        pct, ok, absent = entry
        s["supplementary"] = {"percent": str(pct), "passed": ok, "absent": absent}
        if not ok:
            return "fail"
        done += 1
    return "supp_passed" if done == len(failed) else "supplementary"
