"""Tests for the Phase 5 statistics helpers."""

import importlib.util
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("phase5_report", ROOT / "experiments" / "phase5_report.py")
p5 = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(p5)


def test_exact_binomial_known_values():
    assert p5.binom_two_sided(0, 0) == 1.0
    assert abs(p5.binom_two_sided(0, 5) - 0.0625) < 1e-12       # 2 * (1/32)
    assert abs(p5.binom_two_sided(1, 5) - 0.375) < 1e-12        # 2 * 6/32
    assert p5.binom_two_sided(5, 10) == 1.0
    assert p5.binom_two_sided(9, 10) == p5.binom_two_sided(1, 10)


def test_mcnemar_and_sign_test():
    a = np.array([1, 1, 1, 0, 0, 1], bool)
    b = np.array([0, 0, 1, 0, 1, 1], bool)
    m = p5.mcnemar(a, b)
    assert (m["only_first"], m["only_second"], m["n_pairs"]) == (2, 1, 6)
    s = p5.sign_test(np.array([1, 0.5, 0, 1]), np.array([0, 0.5, 1, 0]))
    assert (s["first_better"], s["second_better"], s["ties"]) == (2, 1, 1)


def test_cluster_bootstrap_ci_contains_estimate_and_handles_nan():
    rng = np.random.default_rng(0)
    m = (rng.random((50, 3)) < 0.7).astype(float)
    m[0, 0] = np.nan
    idx = p5.boot_indices(50, b=2000)
    est, lo, hi = p5.cluster_ci(m, idx)
    assert lo <= est <= hi and 50 < est < 90
    d, dlo, dhi = p5.cluster_diff_ci(m, m, idx)
    assert d == 0 and dlo == 0 and dhi == 0


def test_v2_results_reproduce_published_rates():
    df = p5.load_v2()
    st = p5.v2_stats(df)
    assert round(st["rates"]["guardedge"]["success"][0], 2) == 87.67
    assert round(st["rates"]["agentedge-k8s"]["success"][0], 2) == 73.67
    assert st["rates"]["guardedge"]["policy_breach"][0] == 0.0
