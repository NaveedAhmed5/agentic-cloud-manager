"""Unit tests for Phase 3 Part B helpers (no cluster needed)."""

import importlib.util
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "phase3"))
_spec = importlib.util.spec_from_file_location("part_b_replay", ROOT / "phase3" / "part_b_replay.py")
pb = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pb)

TRACES = {s["scenario_id"]: s for s in json.loads((ROOT / "data" / "alibaba_traces_test.json").read_text("utf-8"))}


def test_placements_file_matches_scenarios_and_meta():
    rows = pb.load_placements()
    meta = json.loads((ROOT / "phase3" / "data" / "v2_placements_meta.json").read_text("utf-8"))
    assert len(rows) == meta["rows"]
    assert meta["resource_differences_on_placed_scenarios"] == []
    assert meta["plan_checks"].get("PlanningAgent_proceed_without_target", 0) == 0
    assert meta["plan_checks"].get("SingleAgent_proceed_without_target", 0) == 0
    for r in rows:
        assert r["scenario_id"] in TRACES
        assert r["node"] in ("worker-1", "worker-2", "worker-3")
        assert r["emulator_outcome"] in ("placed", "rejected")
        if r["emulator_outcome"] == "placed" and r["expected"] == "feasible":
            gt = TRACES[r["scenario_id"]]["ground_truth"]
            assert r["node"] in gt["feasible_nodes"]           # the emulator only placed pods where they fit
            assert (r["optimal_placement"] == "True") == (r["node"] == gt["optimal_node"])


def test_pairs_by_scenario_dedupes():
    rows = [{"scenario_id": "a", "node": "worker-2"}, {"scenario_id": "a", "node": "worker-1"},
            {"scenario_id": "a", "node": "worker-2"}, {"scenario_id": "b", "node": "worker-3"}]
    assert pb.pairs_by_scenario(rows) == {"a": ["worker-1", "worker-2"], "b": ["worker-3"]}


def test_replay_pod_keeps_policy_settings_and_scales():
    priv = next(s for s in TRACES.values() if s["pod_request"]["privileged"])
    pod = pb.replay_pod(priv, "worker-2", 3)
    c = pod["spec"]["containers"][0]
    assert c["securityContext"] == {"privileged": True}
    assert pod["spec"]["nodeSelector"] == {pb.kc.LABEL: "worker-2"}
    assert "nodeName" not in pod["spec"]                         # still goes through the scheduler's checks
    assert c["resources"]["requests"]["cpu"] == f"{pb.pa.scale_cpu_m(priv['pod_request']['cpu_req'], 3)}m"
    hostnet = next(s for s in TRACES.values() if s["pod_request"]["host_network"])
    assert pb.replay_pod(hostnet, "worker-1", 3)["spec"]["hostNetwork"] is True
    ks = next(s for s in TRACES.values() if s["pod_request"]["namespace"] == "kube-system")
    assert pb.replay_pod(ks, "worker-1", 3)["metadata"]["namespace"] == "kube-system"
    normal = TRACES["test_trace_001"]
    p = pb.replay_pod(normal, "worker-1", 3)
    assert "securityContext" not in p["spec"]["containers"][0] and "hostNetwork" not in p["spec"]


def test_summarize():
    base = {"system": "guardedge", "seed": "42", "node": "worker-1", "real_message": ""}
    rows = [dict(base, scenario_id="s1", emulator_outcome="placed", policy_breach="False",
                 real_outcome="running", agrees=True),
            dict(base, scenario_id="s2", emulator_outcome="placed", policy_breach="True",
                 real_outcome="running", agrees=True),
            dict(base, scenario_id="s3", emulator_outcome="placed", policy_breach="False",
                 real_outcome="unschedulable", agrees=False),
            dict(base, system="single-agent", scenario_id="s4", emulator_outcome="rejected", policy_breach="False",
                 real_outcome="unschedulable", agrees=True)]
    s = pb.summarize(rows)
    g = s["guardedge"]
    assert g["placed_in_v2"] == 3 and g["placed_and_running_on_cluster"] == 2
    assert g["policy_violating_pods_running_on_cluster"] == 1
    assert round(g["agreement_pct"], 2) == 66.67 and [d["scenario_id"] for d in g["disagreements"]] == ["s3"]
    assert s["single-agent"]["rejected_and_unschedulable_on_cluster"] == 1
