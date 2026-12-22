"""Unit tests for Phase 3 Part A helpers (no cluster needed)."""

import importlib.util
import json
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "phase3"))


def _load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "phase3" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


kc = _load("kind_cluster")
pa = _load("part_a_scheduler")

KUBEADM_MANIFEST = """apiVersion: v1
kind: Pod
metadata:
  name: kube-scheduler
  namespace: kube-system
spec:
  containers:
  - command:
    - kube-scheduler
    - --authentication-kubeconfig=/etc/kubernetes/scheduler.conf
    - --bind-address=127.0.0.1
    - --kubeconfig=/etc/kubernetes/scheduler.conf
    - --leader-elect=true
    image: registry.k8s.io/kube-scheduler:v1.37.0
    name: kube-scheduler
    volumeMounts:
    - mountPath: /etc/kubernetes/scheduler.conf
      name: kubeconfig
      readOnly: true
  volumes:
  - hostPath:
      path: /etc/kubernetes/scheduler.conf
      type: FileOrCreate
    name: kubeconfig
"""


def test_patch_scheduler_manifest_is_idempotent():
    once = kc.patch_scheduler_manifest(KUBEADM_MANIFEST)
    twice = kc.patch_scheduler_manifest(once)
    assert once == twice
    c = yaml.safe_load(once)["spec"]["containers"][0]
    assert f"--config={kc.SCHED_CONFIG_PATH}" in c["command"]
    assert not any(a.startswith(("--kubeconfig=", "--leader-elect=")) for a in c["command"])
    assert "--bind-address=127.0.0.1" in c["command"]
    assert [m["name"] for m in c["volumeMounts"]] == ["kubeconfig", "guardedge-scheduler-config"]


def test_scheduler_config_profiles():
    cfg = yaml.safe_load(kc.SCHED_CONFIG)
    names = [p["schedulerName"] for p in cfg["profiles"]]
    assert names == ["default-scheduler", kc.MOST_PROFILE]
    assert cfg["profiles"][1]["pluginConfig"][0]["args"]["scoringStrategy"]["type"] == "MostAllocated"
    assert cfg["clientConnection"]["kubeconfig"] == "/etc/kubernetes/scheduler.conf"


def test_scaling_rounds_down():
    assert pa.scale_cpu_m(0.333, 3) == 111
    assert pa.scale_cpu_m(2.0, 3) == 666
    assert pa.scale_cpu_m(2.667, 3) == 889
    assert pa.scale_mem_ki(256, 3) == 87381
    assert pa.scale_mem_ki(3072, 3) == 1048576


def test_scaled_background_always_fits_on_scaled_node():
    """Rounding down means a node full in the emulator is never over-full on the cluster."""
    free = {"worker-1": (2667, 5461 * pa.MI), "worker-2": (1333, 2731 * pa.MI), "worker-3": (1333, 2731 * pa.MI)}
    for split in ("test", "dev"):
        for sc in json.loads((ROOT / "data" / f"alibaba_traces_{split}.json").read_text(encoding="utf-8")):
            ss = pa.scaled_scenario(sc, 3)
            for n, nd in ss["nodes"].items():
                assert sum(p["cpu_m"] for p in nd["pods"]) <= free[n][0]
                assert sum(p["mem_ki"] for p in nd["pods"]) * 1024 <= free[n][1]


def _scenarios():
    return json.loads((ROOT / "data" / "alibaba_traces_test.json").read_text(encoding="utf-8"))


def test_emulator_scaled_matches_original_ground_truth_mostly():
    """With exact scaled node sizes, scaling changes very few decisions (reported in Part A anyway)."""
    free = {"worker-1": (2667, round(16384 / 3 * pa.MI)), "worker-2": (1333, round(8192 / 3 * pa.MI)),
            "worker-3": (1333, round(8192 / 3 * pa.MI))}
    scs = _scenarios()
    same_feasible = same_most = 0
    for sc in scs:
        e = pa.emulator_scaled(pa.scaled_scenario(sc, 3), free)
        gt = sc["ground_truth"]
        same_feasible += bool(e["feasible_nodes"]) == bool(gt["feasible_nodes"])
        same_most += e["most"] == gt["most_allocated_node"]
    assert same_feasible == len(scs)
    assert same_most >= 0.9 * len(scs)


def test_kube_model_taint_and_fit():
    ss = {"nodes": {"worker-1": {"pods": [{"name": "a", "cpu_m": 2000, "mem_ki": 1024}], "tainted": False},
                    "worker-2": {"pods": [], "tainted": True},
                    "worker-3": {"pods": [{"name": "b", "cpu_m": 1300, "mem_ki": 1024}], "tainted": False}},
          "target": {"cpu_m": 100, "mem_ki": 1024}}
    info = {n: {"allocatable_cpu_m": c + 100, "allocatable_mem_b": 4 * 2 ** 30, "sys_cpu_m": 100,
                "sys_mem_b": 50 * pa.MI, "sys_nz_cpu_m": 200, "sys_nz_mem_b": 250 * pa.MI}
            for n, c in (("worker-1", 2667), ("worker-2", 1333), ("worker-3", 1333))}
    m = pa.kube_model(ss, info)
    assert m["feasible_nodes"] == ["worker-1"]   # worker-2 tainted, worker-3 lacks 100m
    assert m["least"] == ["worker-1"] and m["most"] == ["worker-1"]


def test_kube_model_least_vs_most_choose_differently():
    ss = {"nodes": {"worker-1": {"pods": [], "tainted": False},
                    "worker-2": {"pods": [{"name": "b", "cpu_m": 900, "mem_ki": 1800 * 1024}], "tainted": False},
                    "worker-3": {"pods": [], "tainted": True}},
          "target": {"cpu_m": 100, "mem_ki": 100 * 1024}}
    info = {n: {"allocatable_cpu_m": c, "allocatable_mem_b": mem * pa.MI, "sys_cpu_m": 0, "sys_mem_b": 0,
                "sys_nz_cpu_m": 0, "sys_nz_mem_b": 0}
            for n, c, mem in (("worker-1", 2667, 5461), ("worker-2", 1333, 2731), ("worker-3", 1333, 2731))}
    m = pa.kube_model(ss, info)
    assert m["least"] == ["worker-1"] and m["most"] == ["worker-2"]


def test_nonzero_requests():
    pod = {"spec": {"containers": [{"resources": {"requests": {"cpu": "100m", "memory": "50Mi"}}}, {}]}}
    assert pa.nonzero_requests(pod) == (200, 50 * pa.MI + 200 * 1024 * 1024)


def test_summarize_counts_and_excludes_setup_errors():
    base = {"category": "x", "emu_orig_node": "worker-1", "emu_scaled_node": "worker-1", "model_top": "worker-1",
            "model_tie": False}
    rows = [dict(base, scenario_id="s1", profile="least", setup_error="", k8s_node="worker-1",
                 agree_feasible_orig=True, agree_node_orig=True, agree_node_scaled=True, agree_model=True),
            dict(base, scenario_id="s2", profile="least", setup_error="", k8s_node="worker-2",
                 agree_feasible_orig=True, agree_node_orig=False, agree_node_scaled=False, agree_model=False),
            dict(base, scenario_id="s3", profile="least", setup_error="boom", k8s_node=None,
                 agree_feasible_orig=None, agree_node_orig=None, agree_node_scaled=None, agree_model=None)]
    s = pa.summarize(rows)["least"]
    assert s["scenarios"] == 2 and s["setup_errors"] == 1
    assert s["feasibility_agreement_vs_emulator_original_pct"] == 100.0
    assert s["node_agreement_vs_emulator_original_pct"] == 50.0
    assert [d["scenario_id"] for d in s["disagreements_vs_original"]] == ["s2"]


def test_load_progress_resumes_only_complete_scenarios(tmp_path):
    header = {"split": "test", "scale": 3, "free": {"worker-1": [2667, 1]}}
    p = tmp_path / "progress.jsonl"
    lines = [{"header": header},
             {"row": {"scenario_id": "s1", "profile": "least"}}, {"row": {"scenario_id": "s1", "profile": "most"}},
             {"row": {"scenario_id": "s2", "profile": "least"}}]          # s2 was cut off half-way
    p.write_text("\n".join(json.dumps(x) for x in lines) + "\n", encoding="utf-8")
    rows, done = pa.load_progress(p, json.loads(json.dumps(header)), fresh=False)
    assert done == {"s1"} and len(rows) == 2
    assert pa.load_progress(p, header, fresh=True) == ([], set())
    other = dict(header, free={"worker-1": [2666, 1]})                    # cluster sized differently: start over
    assert pa.load_progress(p, other, fresh=False) == ([], set())
