"""Pass in each kind with best-of groups, CBSE best of five, and grace marks."""

from decimal import Decimal as D

from app.modules.exams import engine
from app.modules.exams.engine import CBSE_BANDS, Comp, Mark, Rules, SubjectResult

PT = [Comp(f"PT{i}", "internal", D(20), D(10)) for i in (1, 2, 3)]
TH = Comp("TH", "theory", D(80), D(80))


def test_pass_in_each_kind_counts_only_the_best_of_a_group() -> None:
    # theory 30/80 = 37.5%; periodic tests 0, 0 and 18 of 20, best 1 of 3 at weight 20:
    # internal counts 18/20 = 90%, a pass. Counting every test at its own weight (the old
    # way) put the two missed tests in and failed the pupil in internal at 30%.
    marks = {"TH": Mark(D(30)), "PT1": Mark(D(0)), "PT2": Mark(D(0)), "PT3": Mark(D(18))}
    group = [{"of": ["PT1", "PT2", "PT3"], "count": 1, "weight": "20"}]
    r = engine.subject_result("MAT", [TH, *PT], marks, group, CBSE_BANDS, D(33), True)
    assert (r.percent, r.passed) == (D("48.00"), True)
    # best 2 of 3: 2 and 18 count, internal 50%
    group2 = [{"of": ["PT1", "PT2", "PT3"], "count": 2, "weight": "20"}]
    marks2 = {"TH": Mark(D(60)), "PT1": Mark(D(1)), "PT2": Mark(D(2)), "PT3": Mark(D(3))}
    r2 = engine.subject_result("MAT", [TH, *PT], marks2, group2, CBSE_BANDS, D(33), True)
    # theory 75% but internal best two are 3 and 2 of 20 = 12.5%: fails in internal
    assert (r2.percent, r2.passed, r2.short_of) == (D("62.50"), False, None)


def _s(code: str, pct: str, passed: bool = True, short: int | None = None) -> SubjectResult:
    return SubjectResult(code, D(pct), None, passed, short_of=short)


def test_best_of_five_keeps_a_language_and_drops_a_failed_sixth() -> None:
    subs = [
        _s("ENG", "60"),
        _s("HIN", "55"),
        _s("MAT", "90"),
        _s("SCI", "88"),
        _s("SST", "85"),
        _s("IT", "20", passed=False, short=13),
    ]
    langs = frozenset({"ENG", "HIN"})
    plain = engine.settle(subs, CBSE_BANDS, 1)
    assert (plain.result, plain.percent) == ("supplementary", D("66.33"))
    five = engine.settle(subs, CBSE_BANDS, 1, Rules(best_of_five=True), langs)
    assert five.left_out == ["IT"]
    assert (five.result, five.percent) == ("pass", D("75.60"))
    # with two languages needed both stay; with none, the best five by marks
    none = engine.settle(subs, CBSE_BANDS, 1, Rules(best_of_five=True, languages_in_five=0), langs)
    assert none.left_out == ["IT"]
    more = [*subs, _s("PE", "95")]
    one = engine.settle(more, CBSE_BANDS, 1, Rules(best_of_five=True), langs)
    assert set(one.left_out) == {"IT", "HIN"}
    two = engine.settle(more, CBSE_BANDS, 1, Rules(best_of_five=True, languages_in_five=2), langs)
    assert set(two.left_out) == {"IT", "SST"}
    # five subjects or fewer: nothing is left out
    assert engine.settle(subs[:5], CBSE_BANDS, 1, Rules(best_of_five=True), langs).left_out == []


def test_grace_passes_only_within_the_limits() -> None:
    subs = [_s("ENG", "60"), _s("MAT", "31", passed=False, short=2), _s("SCI", "70")]
    off = engine.settle(subs, CBSE_BANDS, 1)
    assert (off.result, off.grace) == ("supplementary", {})
    on = engine.settle(subs, CBSE_BANDS, 1, Rules(grace_marks=5, grace_subjects=1))
    assert (on.result, on.grace, on.percent) == ("pass", {"MAT": 2}, D("53.67"))
    # more marks needed than allowed
    tight = engine.settle(subs, CBSE_BANDS, 1, Rules(grace_marks=1, grace_subjects=1))
    assert (tight.result, tight.grace) == ("supplementary", {})
    # two failed subjects, grace in one subject only: none given
    two = [*subs, _s("SST", "32", passed=False, short=1)]
    assert engine.settle(two, CBSE_BANDS, 2, Rules(grace_marks=5, grace_subjects=1)).grace == {}
    both = engine.settle(two, CBSE_BANDS, 2, Rules(grace_marks=3, grace_subjects=2))
    assert (both.result, both.grace) == ("pass", {"MAT": 2, "SST": 1})
    # the marks are counted in all: 2 + 1 is more than 2
    assert engine.settle(two, CBSE_BANDS, 2, Rules(grace_marks=2, grace_subjects=2)).grace == {}
    # a subject failed in a kind (no short_of) gets no grace
    kind = [_s("ENG", "60"), _s("MAT", "50", passed=False, short=None)]
    assert engine.settle(kind, CBSE_BANDS, 1, Rules(grace_marks=5, grace_subjects=1)).grace == {}


def test_short_of_is_the_marks_to_the_pass_mark() -> None:
    c = [Comp("TH", "theory", D(100), D(100))]
    r = engine.subject_result("MAT", c, {"TH": Mark(D("30.4"))}, [], CBSE_BANDS, D(33), False)
    assert (r.passed, r.short_of) == (False, 3)
    ok = engine.subject_result("MAT", c, {"TH": Mark(D(33))}, [], CBSE_BANDS, D(33), False)
    assert (ok.passed, ok.short_of) == (True, None)
