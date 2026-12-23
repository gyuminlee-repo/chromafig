"""Significance tests between conditions for the quantification figures and <peak>_stats.csv."""

from __future__ import annotations

import itertools
import math
from collections.abc import Mapping, Sequence

from scipy import stats as scistats

TESTS = ("welch", "anova")
COMPARISONS = ("reference", "all")
MARKS = ("stars", "p")
# Dunnett p values come from a quasi-Monte Carlo integral; a fixed seed gives the same p
# for the same data on every run, so a saved figure and its stats.csv can be reproduced.
DUNNETT_SEED = 0

_METHODS = {
    ("welch", "reference"): "Welch t-test vs reference, uncorrected",
    ("welch", "all"): "Welch t-test, all pairs, uncorrected",
    ("anova", "reference"): "one-way ANOVA, Dunnett vs reference",
    ("anova", "all"): "one-way ANOVA, Tukey HSD",
}


def stars(p: float | None) -> str:
    """GraphPad style: **** < 0.0001, *** < 0.001, ** < 0.01, * < 0.05, else ns."""
    if p is None:
        return ""
    for limit, mark in ((0.0001, "****"), (0.001, "***"), (0.01, "**"), (0.05, "*")):
        if p < limit:
            return mark
    return "ns"


def p_text(p: float) -> str:
    return (
        "p < 0.0001" if p < 0.0001 else f"p = {p:.2g}" if p < 0.01 else f"p = {p:.3f}"
    )


def _finite(value) -> float | None:
    value = float(value)
    return value if math.isfinite(value) else None


def compare(
    groups: Mapping[str, Sequence[float]],
    test: str = "welch",
    comparison: str = "reference",
    reference: str | None = None,
) -> dict:
    """Test the groups (condition to values, in figure order) against each other.

    Conditions with fewer than two values cannot be tested; they are listed in skipped and
    left out of the pairs and the ANOVA. reference defaults to the first testable
    condition. Returns method, reference, skipped, anova_f, anova_p and rows, one per pair
    with group_a, group_b, n_a, n_b, mean_a, mean_b, statistic, p_value and mark.
    """
    if test not in TESTS:
        raise ValueError(f"test must be one of {', '.join(TESTS)}, got {test!r}")
    if comparison not in COMPARISONS:
        raise ValueError(
            f"comparison must be one of {', '.join(COMPARISONS)}, got {comparison!r}"
        )
    usable = {c: [float(v) for v in vs] for c, vs in groups.items() if len(vs) >= 2}
    skipped = [c for c in groups if c not in usable]
    names = list(usable)
    result = {
        "method": _METHODS[(test, comparison)],
        "reference": None,
        "skipped": skipped,
        "anova_f": None,
        "anova_p": None,
        "rows": [],
    }
    if len(names) < 2:
        return result
    ref = reference if isinstance(reference, str) and reference in usable else names[0]
    if comparison == "reference":
        result["reference"] = ref
        pairs = [(ref, c) for c in names if c != ref]
    else:
        pairs = list(itertools.combinations(names, 2))

    found: dict[tuple[str, str], tuple[float | None, float | None]] = {}
    # What the statistic column holds. Tukey HSD gives the pair a p value but no t-like
    # statistic (SciPy's statistic is the mean difference), so that column stays empty.
    kind = ""
    if test == "welch":
        kind = "Welch t"
        for a, b in pairs:
            t, p = scistats.ttest_ind(usable[a], usable[b], equal_var=False)
            found[(a, b)] = (_finite(t), _finite(p))
    else:
        anova = scistats.f_oneway(*(usable[c] for c in names))
        result["anova_f"] = _finite(anova.statistic)
        result["anova_p"] = _finite(anova.pvalue)
        if comparison == "reference":
            kind = "Dunnett t"
            others = [c for c in names if c != ref]
            res = scistats.dunnett(
                *(usable[c] for c in others), control=usable[ref], rng=DUNNETT_SEED
            )
            for i, c in enumerate(others):
                found[(ref, c)] = (
                    _finite(res.statistic[i]),
                    _finite(res.pvalue[i]),
                )
        else:
            res = scistats.tukey_hsd(*(usable[c] for c in names))
            for a, b in pairs:
                i, j = names.index(a), names.index(b)
                found[(a, b)] = (None, _finite(res.pvalue[i][j]))

    for a, b in pairs:
        statistic, p = found[(a, b)]
        result["rows"].append(
            {
                "group_a": a,
                "group_b": b,
                "n_a": len(usable[a]),
                "n_b": len(usable[b]),
                "mean_a": sum(usable[a]) / len(usable[a]),
                "mean_b": sum(usable[b]) / len(usable[b]),
                "statistic": statistic,
                "statistic_kind": kind if statistic is not None else "",
                "p_value": p,
                "mark": stars(p),
            }
        )
    return result


def brackets(result: dict, marks: str = "stars", show_ns: bool = False) -> list[dict]:
    """Figure brackets of a compare() result: a, b and the text above the bracket. Pairs
    that are not significant are left out unless show_ns."""
    if marks not in MARKS:
        raise ValueError(f"marks must be one of {', '.join(MARKS)}, got {marks!r}")
    out = []
    for r in result["rows"]:
        p = r["p_value"]
        if p is None or (p >= 0.05 and not show_ns):
            continue
        text = r["mark"] if marks == "stars" else p_text(p)
        out.append({"a": r["group_a"], "b": r["group_b"], "text": text})
    return out
