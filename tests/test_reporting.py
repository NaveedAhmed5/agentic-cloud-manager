"""Reporting rules added after run v1 (docs/devlog.md entry #10)."""

import importlib.util
from pathlib import Path

from data import load_dev_traces, load_test_traces

_spec = importlib.util.spec_from_file_location(
    "run_all_experiments", Path(__file__).resolve().parent.parent / "experiments" / "run_all_experiments.py")
rae = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rae)


def _rec(sid, eff):
    return {"scenario_id": sid, "bin_packing_efficiency": eff}


def test_paired_efficiency_gain_uses_only_common_scenarios():
    base = [_rec("a", 40.0), _rec("b", 60.0), _rec("c", None)]
    other = [_rec("a", 40.0), _rec("b", None), _rec("c", 90.0), _rec("d", 99.0)]
    gain, pairs = rae.paired_efficiency_gain(base, other)
    assert pairs == 1 and gain == 0.0          # only "a" is placed by both
    assert rae.paired_efficiency_gain(base, [_rec("x", 1.0)]) == (None, 0)


def test_random_feasible_baseline_is_reproducible_and_feasible():
    traces = load_dev_traces()
    R = rae.Runner(use_mock=True, seeds=[42], workers=1, run_id="test")
    first = R.kube_scheduler(traces, 42, "random")
    second = R.kube_scheduler(traces, 42, "random")
    assert [r["placed_node"] for r in first] == [r["placed_node"] for r in second]
    by_id = {t["scenario_id"]: t for t in traces}
    for r in first:
        gt = by_id[r["scenario_id"]]["ground_truth"]
        if r["placed_node"] is not None:
            assert r["placed_node"] in gt["feasible_nodes"]


def test_requests_do_not_use_scale_wording():
    """Run v1: 'add one more replica pod' was read as a scale action by qwen2.5 (deploy by Gemini).
    Every trace request asks to deploy a single pod, so it must not use replica/scale wording."""
    for item in load_dev_traces() + load_test_traces():
        low = item["raw_intent"].lower()
        assert "replica" not in low and "scale" not in low, item["raw_intent"]
