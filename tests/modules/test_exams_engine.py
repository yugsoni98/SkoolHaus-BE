from decimal import Decimal as D

import pytest

from app.core.http.errors import ValidationFailed
from app.modules.exams import engine
from app.modules.exams.engine import CBSE_BANDS, Comp, Mark

T80 = Comp("TH", "theory", D(80), D(80))
IA20 = Comp("IA", "internal", D(20), D(20))


def res(
    marks: dict[str, Mark | None],
    comps: list[Comp] | None = None,
    best_of=None,  # type: ignore[no-untyped-def]
    each: bool = False,
):
    return engine.subject_result(
        "MAT", comps or [T80, IA20], marks, best_of or [], CBSE_BANDS, D(33), each
    )


def test_cbse_bands_and_rounding() -> None:
    assert engine.grade_for(D(91), CBSE_BANDS) == "A1"
    assert engine.grade_for(D("90.49"), CBSE_BANDS) == "A2"
    assert engine.grade_for(D("90.5"), CBSE_BANDS) == "A1"
    assert engine.grade_for(D(33), CBSE_BANDS) == "D"
    assert engine.grade_for(D(32), CBSE_BANDS) == "E"
    engine.check_bands(CBSE_BANDS)
    for bad in (
        [{"grade": "A", "from": 0, "to": 50}],
        [{"grade": "A", "from": 0, "to": 50}, {"grade": "B", "from": 52, "to": 100}],
        [{"grade": "A", "from": 0, "to": 60}, {"grade": "B", "from": 50, "to": 100}],
    ):
        with pytest.raises(ValidationFailed):
            engine.check_bands(bad)


def test_eighty_twenty_split() -> None:
    r = res({"TH": Mark(D(60)), "IA": Mark(D(18))})
    assert (r.percent, r.grade, r.passed) == (D("78.00"), "B1", True)
    low = res({"TH": Mark(D(20)), "IA": Mark(D(6))})
    assert (low.percent, low.grade, low.passed) == (D("26.00"), "E", False)


def test_half_marks_pass_the_same_way_they_grade() -> None:
    r = res(
        {"TH": Mark(D("20.5")), "IA": Mark(D(6))},
        comps=[Comp("TH", "theory", D(80), D(80)), Comp("IA", "internal", D(20), D(20))],
    )
    assert r.percent == D("26.50")
    edge = res({"TH": Mark(D(26)), "IA": Mark(D("6.5"))})
    assert edge.percent == D("32.50")
    assert (edge.grade, edge.passed) == ("D", True)


def test_absent_is_zero_and_exempt_spreads_the_weight() -> None:
    assert res({"TH": Mark(None, absent=True), "IA": Mark(D(20))}).percent == D("20.00")
    r = res({"TH": Mark(D(40)), "IA": Mark(None, exempt=True)})
    assert r.percent == D("50.00")
    assert r.parts == {"TH": "40", "IA": "exempt"}


def test_missing_marks_make_it_incomplete() -> None:
    r = res({"TH": Mark(D(40)), "IA": None})
    assert (r.percent, r.missing) == (None, ["IA"])
    pct, grade, result, missing = engine.overall([r], CBSE_BANDS, 1)
    assert (pct, grade, result) == (None, None, "incomplete")
    assert missing == ["MAT: IA"]


def test_best_two_of_three_periodic_tests() -> None:
    comps = [
        Comp("PT1", "internal", D(40), D(0)),
        Comp("PT2", "internal", D(40), D(0)),
        Comp("PT3", "internal", D(40), D(0)),
        Comp("TH", "theory", D(80), D(90)),
    ]
    group = [{"of": ["PT1", "PT2", "PT3"], "count": 2, "weight": "10"}]
    engine.check_weights(comps, group)
    r = res(
        {"PT1": Mark(D(10)), "PT2": Mark(D(40)), "PT3": Mark(D(30)), "TH": Mark(D(40))},
        comps=comps,
        best_of=group,
    )
    # best two: 40/40 and 30/40 = 87.5% of 10, plus 50% of 90
    assert r.percent == D("53.75")


def test_weights_must_add_to_one_hundred() -> None:
    with pytest.raises(ValidationFailed) as e:
        engine.check_weights([T80, Comp("IA", "internal", D(20), D(10))], [])
    assert e.value.code == "exams.weights"
    with pytest.raises(ValidationFailed):
        engine.check_weights([T80, IA20], [{"of": ["TH", "XX"], "count": 1, "weight": 5}])
    with pytest.raises(ValidationFailed):
        engine.check_weights([T80, IA20], [{"of": ["TH", "IA"], "count": 3, "weight": 100}])


def test_pass_in_each_kind() -> None:
    marks = {"TH": Mark(D(20)), "IA": Mark(D(20))}  # theory 25%, internal 100%, total 40%
    assert res(marks).passed is True
    assert res(marks, each=True).passed is False


def test_supplementary_and_fail() -> None:
    ok = res({"TH": Mark(D(70)), "IA": Mark(D(18))})
    bad = res({"TH": Mark(D(10)), "IA": Mark(D(5))})
    assert engine.overall([ok, ok, bad], CBSE_BANDS, 1)[2] == "supplementary"
    assert engine.overall([ok, bad, bad], CBSE_BANDS, 1)[2] == "fail"
    assert engine.overall([ok, bad], CBSE_BANDS, 0)[2] == "fail"
    pct, grade, result, _ = engine.overall([ok, ok], CBSE_BANDS, 1)
    assert (pct, grade, result) == (D("88.00"), "A2", "pass")


def test_exempt_subject_is_left_out() -> None:
    ok = res({"TH": Mark(D(70)), "IA": Mark(D(18))})
    ex = res({"TH": Mark(None, exempt=True), "IA": Mark(None, exempt=True)})
    assert (ex.exempt, ex.missing, ex.percent, ex.passed) == (True, [], None, None)
    pct, grade, result, missing = engine.overall([ok, ex], CBSE_BANDS, 1)
    assert (pct, grade, result, missing) == (D("88.00"), "A2", "pass", [])
    bad = res({"TH": Mark(D(10)), "IA": Mark(D(5))})
    # the exempt subject is no failure either
    assert engine.overall([ok, ok, ex, bad], CBSE_BANDS, 1)[2] == "supplementary"
    assert engine.overall([ex], CBSE_BANDS, 1)[2] == "incomplete"


def test_supplementary_keeps_the_internal_marks() -> None:
    kept = {"TH": Mark(D(10)), "IA": Mark(D(18))}
    # CBSE: 25 of 80 in the theory paper plus 18 of 20 internal is 43 of 100
    pct, ok, absent = engine.with_supplementary(
        [T80, IA20], kept, D(25), D(80), False, [], CBSE_BANDS, D(33), False
    )
    assert (pct, ok, absent) == (D("43.00"), True, False)
    # the plan asks for a pass in each kind: 25 of 80 is under a third of the theory
    assert not engine.with_supplementary(
        [T80, IA20], kept, D(25), D(80), False, [], CBSE_BANDS, D(33), True
    )[1]
    # absent from the supplementary exam fails it
    assert engine.with_supplementary(
        [T80, IA20], kept, None, D(80), True, [], CBSE_BANDS, D(33), False
    ) == (D(0), False, True)
    rows = [{"subject": "MAT", "passed": False}, {"subject": "SKT", "exempt": True}]
    assert engine.after_supplementary(rows, "supplementary", {"MAT": (D(43), True, False)}) == (
        "supp_passed"
    )
