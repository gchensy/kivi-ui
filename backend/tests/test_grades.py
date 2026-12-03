"""Master-scale grades: the scale, the grade of a probability and the grade table."""

import numpy as np
import pandas as pd
import pytest
from kivi.calibration import hosmer_lemeshow, jeffreys_test

from kivi_ui.analytics.grades import GRADES, SIGNIFICANCE, grade_table, grades, hosmer_lemeshow_test, scale


def test_the_scale_is_geometric_and_contiguous():
    rows = scale()
    assert [r["grade"] for r in rows] == GRADES == list("ABCDEFGH")
    pds = np.array([r["pd"] for r in rows])
    assert pds[0] == pytest.approx(0.003) and pds[-1] == pytest.approx(0.3)
    assert np.allclose(pds[1:] / pds[:-1], (0.3 / 0.003) ** (1 / 7))  # each about 1.93 times the last
    assert rows[0]["lower"] == 0 and rows[-1]["upper"] == 1
    for low, high in zip(rows, rows[1:], strict=False):
        assert low["upper"] == high["lower"] and low["pd"] < low["upper"] <= high["pd"]


def test_each_probability_gets_the_grade_of_its_interval():
    rows = scale()
    bound = rows[3]["upper"]  # between D and E
    got = grades(pd.Series([0.0, 0.003, bound, bound + 1e-9, 0.5, 1.0], index=list("uvwxyz")))
    # A PD on a bound goes to the better grade.
    assert got.tolist() == ["A", "A", "D", "E", "H", "H"] and list(got.index) == list("uvwxyz")
    assert grades(np.array([0.02])).tolist() == ["D"]


def test_the_grade_table_tests_the_model_pd_of_each_grade_against_its_bad_rate():
    rng = np.random.default_rng(3)
    probability = pd.Series(np.exp(rng.uniform(np.log(0.002), np.log(0.8), 20000)))
    # Applicants default at their own PD, except in grade D at twice it.
    graded = grades(probability)
    rate = probability * np.where(graded == "D", 2, 1)
    target = pd.Series((rng.random(len(probability)) < rate).astype(int))
    rows = {r["grade"]: r for r in grade_table(probability, target)}
    assert list(rows) == GRADES and sum(r["count"] for r in rows.values()) == len(target)
    for g, r in rows.items():
        part = graded == g
        n, bad = int(part.sum()), int(target[part].sum())
        assert (r["count"], r["bad"]) == (n, bad)
        assert r["bad_rate"] == pytest.approx(bad / n, abs=1e-6)
        assert r["mean_probability"] == pytest.approx(probability[part].mean(), abs=1e-6)
        assert r["p_value"] == pytest.approx(float(jeffreys_test(bad, n, probability[part].mean())), rel=1e-3)
        assert r["underestimated"] == (r["p_value"] < SIGNIFICANCE)
    assert rows["D"]["underestimated"] and rows["D"]["p_value"] < 1e-6
    # Grade H holds every PD from about 22% up, far above its nominal 30% here; the test takes the
    # model's own PDs, so a model right about them is not flagged.
    assert rows["H"]["mean_probability"] > 0.4 and rows["H"]["p_value"] > SIGNIFICANCE


def test_empty_grades_are_listed_without_a_test():
    rows = grade_table(pd.Series([0.01, 0.012, 0.02]), pd.Series([0, 1, 0]))
    empty = [r for r in rows if r["grade"] not in ("C", "D")]
    assert all(r["count"] == 0 and r["p_value"] is None and not r["underestimated"] for r in empty)
    assert sum(r["share"] or 0 for r in rows) == pytest.approx(1)


def test_hosmer_lemeshow_pools_sparse_grades():
    # (PD, rows, bads) of grades A, C, E, G and H.
    layout = [(0.001, 3, 3), (0.01, 600, 6), (0.05, 400, 20), (0.2, 100, 20), (0.5, 4, 3)]
    probability = pd.Series([p for p, n, _ in layout for _ in range(n)])
    target = pd.Series([int(i < bad) for _, n, bad in layout for i in range(n)])
    rows = grade_table(probability, target)
    assert [r["grade"] for r in rows if r["count"]] == list("ACEGH")
    # A's 3 rows expect 0.003 bads; alone, its 3 bads would dominate the statistic. A joins C,
    # E and G stand alone, and the trailing H (2 expected bads) joins G.
    groups = [(3 + 6, 603, 0.003 + 6), (20, 400, 20), (20 + 3, 104, 20 + 2)]
    bad, count, expected = (np.array(c) for c in zip(*groups, strict=True))
    statistic, p_value = hosmer_lemeshow(bad, count, expected / count, ddof=0)
    got = hosmer_lemeshow_test(rows)
    assert got["groups"] == 3
    assert got["statistic"] == pytest.approx(statistic, abs=1e-4)
    assert got["p_value"] == pytest.approx(p_value, rel=1e-3)


def test_hosmer_lemeshow_needs_two_groups():
    rows = grade_table(pd.Series([0.01] * 300), pd.Series([1] * 3 + [0] * 297))
    assert hosmer_lemeshow_test(rows) is None
