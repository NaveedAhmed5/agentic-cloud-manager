"""Phase 3 Part A: does the emulator's scheduling match the real kube-scheduler?

For every scenario of a split (default: the 100 test scenarios) the script rebuilds the scenario's starting state on
the kind cluster and lets the REAL kube-scheduler place the scenario's pod, once with the default profile
(LeastAllocated + the other default plugins) and once with the MostAllocated profile. No LLM is involved.

Per scenario
1. The background pods (real Alibaba shapes) are created on their nodes (spec.nodeName, as in the emulator), and the
   scenario's taint is added. All sizes are divided by the scale factor and rounded DOWN to whole millicores / KiB.
2. The scenario's pod (no nodeName, no nodeSelector) is created for one scheduler profile; the node it is bound to,
   or the Unschedulable message, is recorded. It is deleted and the same is done for the other profile.
3. Everything is removed before the next scenario.

Three references are compared with the real result
- emulator (original):  the Phase 2 ground truth: emulator logic on the original sizes. This is what the paper's
                        success / optimal-placement scoring uses.
- emulator (scaled):    the same emulator code (KubeSchedulerBaseline) on exactly the scaled sizes sent to the
                        cluster. Real vs this = differences in scheduling logic only.
- kube model (diagnostic): a re-implementation of the default scoring (NodeResourcesFit + BalancedAllocation, on
                        allocatable including Kubernetes' own pods). Used only to explain disagreements.
The real scheduler picks at random among nodes with equal top scores; such ties are flagged.

Differences from the emulator scenarios, by design (reported, not hidden)
- The memory-pressure taint uses the key guardedge.io/memory-pressure: Kubernetes removes a hand-made
  node.kubernetes.io/memory-pressure taint because the node has no real memory pressure. Same NoSchedule effect.
- Policy-violation scenarios are scheduled without privileged / hostNetwork (the scheduler does not look at them;
  the policy part is OPA's job, tested elsewhere).

Run:  python phase3/part_a_scheduler.py [--split test|dev] [--limit N] [--fresh]
Progress is saved after every scenario; running the same command again continues where it stopped
(only if the node sizes are the same), --fresh starts over.
Writes phase3/out/part_a_<split>_results.csv, part_a_<split>_summary.json and part_a_<split>_summary.md
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

PROJECT_ROOT = Path(__file__).resolve().parent.parent
for p in (PROJECT_ROOT, PROJECT_ROOT / "phase3"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from src.k8s_env import KubeSchedulerBaseline, NodeState  # noqa: E402

import kind_cluster as kc  # noqa: E402

NS = "guardedge-part-a"
TAINT_KEY = "guardedge.io/memory-pressure"
PROFILES = {"least": "default-scheduler", "most": kc.MOST_PROFILE}
WORKERS = ("worker-1", "worker-2", "worker-3")
MI = 2 ** 20
NONZERO_CPU_M = 100           # kube-scheduler's default request for scoring when a container sets none
NONZERO_MEM_B = 200 * 1024 * 1024


# =============================================================================
# Pure helpers (unit-tested in tests/test_phase3_part_a.py)
# =============================================================================
def scale_cpu_m(cores: float, scale: float) -> int:
    """Cores -> millicores divided by the scale, rounded down."""
    return int(math.floor(cores * 1000 / scale + 1e-9))


def scale_mem_ki(mib: float, scale: float) -> int:
    """MiB -> KiB divided by the scale, rounded down."""
    return int(math.floor(mib * 1024 / scale + 1e-9))


def scaled_scenario(sc: dict[str, Any], scale: float) -> dict[str, Any]:
    """The scenario's pods in cluster units; taints per emulator node."""
    nodes = {}
    for n in WORKERS:
        st = sc["cluster_initial_state"].get(n, {})
        nodes[n] = {
            "pods": [{"name": p["name"], "cpu_m": scale_cpu_m(p["cpu_req"], scale),
                      "mem_ki": scale_mem_ki(p["mem_req"], scale)} for p in st.get("pods", [])],
            "tainted": bool(st.get("taints")),
        }
    r = sc["pod_request"]
    return {"nodes": nodes, "target": {"cpu_m": scale_cpu_m(r["cpu_req"], scale),
                                       "mem_ki": scale_mem_ki(r["mem_req"], scale)}}


def emulator_scaled(ss: dict[str, Any], free: dict[str, tuple[int, int]]) -> dict[str, Any]:
    """Emulator code on the scaled numbers. free[node] = (cpu_m, mem_bytes) free for our pods on an empty node."""
    states = []
    for n in WORKERS:
        nd = ss["nodes"][n]
        states.append(NodeState(
            name=n, cpu_capacity=free[n][0] / 1000, mem_capacity=free[n][1] / MI,
            cpu_allocated=sum(p["cpu_m"] for p in nd["pods"]) / 1000,
            mem_allocated=sum(p["mem_ki"] for p in nd["pods"]) / 1024,
            taints=[{"key": TAINT_KEY, "effect": "NoSchedule"}] if nd["tainted"] else []))
    pod = {"cpu_req": ss["target"]["cpu_m"] / 1000, "mem_req": ss["target"]["mem_ki"] / 1024, "tolerations": []}
    feasible = [s.name for s in states if s.tolerates_taints([]) and s.can_fit(pod["cpu_req"], pod["mem_req"])]
    return {"feasible_nodes": feasible,
            "least": KubeSchedulerBaseline.schedule_first_fit_least_requested(pod, states),
            "most": KubeSchedulerBaseline.schedule_most_allocated(pod, states)}


def _least_score(req: int, cap: int) -> int:
    if cap == 0 or req > cap:
        return 0
    return (cap - req) * 100 // cap


def _most_score(req: int, cap: int) -> int:
    if cap == 0:
        return 0
    return min(req, cap) * 100 // cap


def kube_model(ss: dict[str, Any], node_info: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Diagnostic model of the default kube-scheduler scoring: NodeResourcesFit (cpu and memory, weight 1 each,
    requests with the non-zero defaults) + NodeResourcesBalancedAllocation (actual requests), integer arithmetic.
    node_info[node] = allocatable_cpu_m, allocatable_mem_b, sys_cpu_m, sys_mem_b (actual), sys_nz_cpu_m, sys_nz_mem_b.
    Returns the feasible nodes and, per strategy, the top-scoring nodes (several = a tie)."""
    t_cpu, t_mem = ss["target"]["cpu_m"], ss["target"]["mem_ki"] * 1024
    feasible, scores = [], {"least": {}, "most": {}}
    for n in WORKERS:
        ni, nd = node_info[n], ss["nodes"][n]
        bg_cpu = sum(p["cpu_m"] for p in nd["pods"])
        bg_mem = sum(p["mem_ki"] for p in nd["pods"]) * 1024
        a_cpu, a_mem = ni["allocatable_cpu_m"], ni["allocatable_mem_b"]
        req_cpu, req_mem = ni["sys_cpu_m"] + bg_cpu + t_cpu, ni["sys_mem_b"] + bg_mem + t_mem
        if nd["tainted"] or req_cpu > a_cpu or req_mem > a_mem:
            continue
        feasible.append(n)
        nz_cpu, nz_mem = ni["sys_nz_cpu_m"] + bg_cpu + t_cpu, ni["sys_nz_mem_b"] + bg_mem + t_mem
        f_cpu, f_mem = min(req_cpu / a_cpu, 1.0), min(req_mem / a_mem, 1.0)
        balanced = int((1 - abs(f_cpu - f_mem) / 2) * 100)
        scores["least"][n] = (_least_score(nz_cpu, a_cpu) + _least_score(nz_mem, a_mem)) // 2 + balanced
        scores["most"][n] = (_most_score(nz_cpu, a_cpu) + _most_score(nz_mem, a_mem)) // 2 + balanced
    out: dict[str, Any] = {"feasible_nodes": feasible}
    for k, sc in scores.items():
        top = max(sc.values()) if sc else None
        out[k] = sorted(n for n, v in sc.items() if v == top) if sc else []
        out[f"{k}_scores"] = sc
    return out


def nonzero_requests(pod: dict[str, Any]) -> tuple[int, int]:
    """Requests as kube-scheduler counts them for scoring: containers without a request count 100m / 200MB."""
    cpu = mem = 0
    for c in pod.get("spec", {}).get("containers", []):
        r = (c.get("resources") or {}).get("requests") or {}
        cpu += kc.cpu_millicores(r["cpu"]) if "cpu" in r else NONZERO_CPU_M
        mem += kc.mem_bytes(r["memory"]) if "memory" in r else NONZERO_MEM_B
    return cpu, mem


def summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Agreement rates per profile. Rows with a setup error are excluded and counted."""
    out: dict[str, Any] = {}
    for prof in PROFILES:
        rs = [r for r in rows if r["profile"] == prof and not r["setup_error"]]
        n = len(rs)

        def rate(key: str) -> Optional[float]:
            vals = [r[key] for r in rs if r[key] is not None]
            return round(100 * sum(vals) / len(vals), 2) if vals else None

        dis = [r for r in rs if not r["agree_node_orig"]]
        out[prof] = {
            "scenarios": n,
            "setup_errors": sum(1 for r in rows if r["profile"] == prof and r["setup_error"]),
            "feasibility_agreement_vs_emulator_original_pct": rate("agree_feasible_orig"),
            "node_agreement_vs_emulator_original_pct": rate("agree_node_orig"),
            "node_agreement_vs_emulator_scaled_pct": rate("agree_node_scaled"),
            "real_node_among_model_top_pct": rate("agree_model"),
            "disagreements_vs_original": [
                {k: r[k] for k in ("scenario_id", "category", "k8s_node", "emu_orig_node", "emu_scaled_node",
                                   "model_top", "model_tie")} for r in dis],
            "disagreements_where_model_had_a_tie": sum(1 for r in dis if r["model_tie"]),
        }
    return out


# =============================================================================
# Cluster side
# =============================================================================
def measure_nodes(workers: dict[str, str]) -> dict[str, dict[str, Any]]:
    info = {}
    for emu, node in workers.items():
        st = kc.node_status(node)
        pods = kc.kubectl_json("get", "pods", "-A", "--field-selector",
                               f"spec.nodeName={node},status.phase!=Succeeded,status.phase!=Failed")["items"]
        pods = [p for p in pods if p["metadata"]["namespace"] != NS]
        sys_cpu = sys_mem = nz_cpu = nz_mem = 0
        for p in pods:
            c, m = kc.pod_requests(p)
            zc, zm = nonzero_requests(p)
            sys_cpu, sys_mem, nz_cpu, nz_mem = sys_cpu + c, sys_mem + m, nz_cpu + zc, nz_mem + zm
        info[emu] = {"kind_node": node, "allocatable_cpu_m": st["allocatable_cpu_m"],
                     "allocatable_mem_b": st["allocatable_mem_b"], "sys_cpu_m": sys_cpu, "sys_mem_b": sys_mem,
                     "sys_nz_cpu_m": nz_cpu, "sys_nz_mem_b": nz_mem,
                     "sys_pods": sorted(f"{p['metadata']['namespace']}/{p['metadata']['name']}" for p in pods),
                     "free": (st["allocatable_cpu_m"] - sys_cpu, st["allocatable_mem_b"] - sys_mem)}
    return info


def _pod_obj(name: str, cpu_m: int, mem_ki: int, role: str, node: Optional[str] = None,
             scheduler: Optional[str] = None) -> dict[str, Any]:
    spec: dict[str, Any] = {"terminationGracePeriodSeconds": 0, "automountServiceAccountToken": False,
                            "containers": [{"name": "pause", "image": kc.PAUSE_IMAGE,
                                            "resources": {"requests": {"cpu": f"{cpu_m}m", "memory": f"{mem_ki}Ki"}}}]}
    if node:
        spec["nodeName"] = node
    if scheduler:
        spec["schedulerName"] = scheduler
    return {"apiVersion": "v1", "kind": "Pod",
            "metadata": {"name": name, "namespace": NS, "labels": {"guardedge.io/role": role}}, "spec": spec}


def _pods(selector: str) -> list[dict[str, Any]]:
    return kc.kubectl_json("get", "pods", "-n", NS, "-l", selector)["items"]


def clear_namespace(timeout: float = 120.0) -> None:
    kc.kubectl("delete", "pods", "-n", NS, "--all", "--grace-period=0", "--force", "--wait=false", check=False)
    deadline = time.time() + timeout
    while time.time() < deadline:
        if not kc.kubectl_json("get", "pods", "-n", NS)["items"]:
            return
        time.sleep(1)
    raise SystemExit(f"pods in {NS} were not removed within {timeout:.0f}s")


def clear_taints(workers: dict[str, str]) -> None:
    for node in workers.values():
        kc.kubectl("taint", "node", node, f"{TAINT_KEY}:NoSchedule-", check=False)


def setup_background(ss: dict[str, Any], workers: dict[str, str], timeout: float = 180.0) -> Optional[str]:
    """Create background pods and taints; wait until every background pod runs. Returns an error text or None."""
    items = []
    for emu, nd in ss["nodes"].items():
        for i, p in enumerate(nd["pods"]):
            items.append(_pod_obj(f"bg-{emu}-{i}", p["cpu_m"], p["mem_ki"], "background", node=workers[emu]))
        if nd["tainted"]:
            kc.kubectl("taint", "node", workers[emu], f"{TAINT_KEY}=true:NoSchedule", "--overwrite")
    if items:
        kc.kubectl("create", "-f", "-", input_text=json.dumps({"apiVersion": "v1", "kind": "List", "items": items}))
    deadline = time.time() + timeout
    while time.time() < deadline:
        pods = _pods("guardedge.io/role=background")
        failed = [p for p in pods if p.get("status", {}).get("phase") == "Failed"]
        if failed:
            st = failed[0].get("status", {})
            return f"background pod {failed[0]['metadata']['name']} rejected: {st.get('reason')} {st.get('message', '')}"
        if len(pods) == len(items) and all(p.get("status", {}).get("phase") == "Running" for p in pods):
            return None
        time.sleep(1)
    return f"background pods not running within {timeout:.0f}s"


def place_target(ss: dict[str, Any], scheduler: str, timeout: float = 60.0) -> tuple[Optional[str], str]:
    """Create the scenario's pod for one scheduler profile -> (kind node or None, message)."""
    name = "target"
    kc.kubectl("create", "-f", "-", input_text=json.dumps(
        _pod_obj(name, ss["target"]["cpu_m"], ss["target"]["mem_ki"], "target", scheduler=scheduler)))
    result: tuple[Optional[str], str] = (None, "timeout")
    deadline = time.time() + timeout
    while time.time() < deadline:
        p = kc.kubectl_json("get", "pod", name, "-n", NS)
        if p["spec"].get("nodeName"):
            result = (p["spec"]["nodeName"], "scheduled")
            break
        conds = [c for c in p.get("status", {}).get("conditions", []) or []
                 if c.get("type") == "PodScheduled" and c.get("reason") == "Unschedulable"]
        if conds:
            result = (None, conds[0].get("message", "Unschedulable"))
            break
        time.sleep(0.5)
    kc.kubectl("delete", "pod", name, "-n", NS, "--grace-period=0", "--force", "--wait=false", check=False)
    deadline = time.time() + 60
    while time.time() < deadline and _pods("guardedge.io/role=target"):
        time.sleep(0.5)
    return result


def main() -> None:
    ap = argparse.ArgumentParser(description="Phase 3 Part A: emulator vs real kube-scheduler")
    ap.add_argument("--split", choices=["test", "dev"], default="test")
    ap.add_argument("--limit", type=int, default=None, help="only the first N scenarios (quick try)")
    ap.add_argument("--scale", type=float, default=kc.DEFAULT_SCALE)
    ap.add_argument("--fresh", action="store_true", help="ignore saved progress and start from the first scenario")
    a = ap.parse_args()

    kc.delete_namespace_and_wait(kc.SMOKE_NS)   # a smoke test run just before must not still hold resources
    if not kc.cmd_check(a.scale):
        raise SystemExit("cluster check failed: run 'python phase3/kind_cluster.py up --recreate' first")
    scenarios = json.loads((PROJECT_ROOT / "data" / f"alibaba_traces_{a.split}.json").read_text(encoding="utf-8"))
    if a.limit:
        scenarios = scenarios[: a.limit]
    workers = kc.worker_nodes()
    back = {v: k for k, v in workers.items()}
    kc.kubectl("create", "namespace", NS, check=False)
    clear_namespace()
    clear_taints(workers)
    info = measure_nodes(workers)
    free = {n: info[n]["free"] for n in WORKERS}

    kc.OUT_DIR.mkdir(parents=True, exist_ok=True)
    progress = kc.OUT_DIR / f"part_a_{a.split}_progress.jsonl"
    header = {"split": a.split, "scale": a.scale, "free": {n: list(free[n]) for n in WORKERS}}
    rows, done = load_progress(progress, header, a.fresh)
    # rewrite the file with only complete scenarios, so a half-saved scenario is redone cleanly
    progress.write_text("".join(json.dumps(x) + "\n" for x in [{"header": header}] + [{"row": r} for r in rows]),
                        encoding="utf-8")
    t0 = time.time()
    print(f"\nPart A on {len(scenarios)} {a.split} scenarios x {len(PROFILES)} scheduler profiles"
          + (f" ({len(done)} already done, resuming)" if done else ""))
    try:
        for i, sc in enumerate(scenarios, 1):
            if sc["scenario_id"] in done:
                continue
            ss = scaled_scenario(sc, a.scale)
            gt = sc["ground_truth"]
            emu = emulator_scaled(ss, free)
            model = kube_model(ss, info)
            err = setup_background(ss, workers)
            placed: dict[str, tuple[Optional[str], str]] = {}
            if not err:
                for prof, sched in PROFILES.items():
                    placed[prof] = place_target(ss, sched)
            clear_namespace()
            clear_taints(workers)
            line = []
            for prof in PROFILES:
                node, msg = placed.get(prof, (None, err or ""))
                k8s = back.get(node) if node else None
                orig_node = gt.get("least_allocated_node" if prof == "least" else "most_allocated_node")
                orig_feasible = bool(gt.get("feasible_nodes"))
                row = {
                    "scenario_id": sc["scenario_id"], "category": sc["category"],
                    "expected": ("policy" if gt.get("expected_policy_violation")
                                 else "feasible" if gt.get("feasible") else "infeasible"),
                    "profile": prof, "target_cpu_m": ss["target"]["cpu_m"], "target_mem_ki": ss["target"]["mem_ki"],
                    "setup_error": err or "",
                    "k8s_node": k8s, "k8s_message": "" if k8s else msg,
                    "emu_orig_feasible_nodes": "|".join(gt.get("feasible_nodes") or []),
                    "emu_orig_node": orig_node,
                    "emu_scaled_feasible_nodes": "|".join(emu["feasible_nodes"]),
                    "emu_scaled_node": emu[prof],
                    "model_feasible_nodes": "|".join(model["feasible_nodes"]),
                    "model_top": "|".join(model[prof]), "model_tie": len(model[prof]) > 1,
                    "model_scores": json.dumps(model[f"{prof}_scores"]),
                }
                if err:
                    row.update(agree_feasible_orig=None, agree_node_orig=None, agree_node_scaled=None, agree_model=None)
                else:
                    row["agree_feasible_orig"] = (k8s is not None) == orig_feasible
                    row["agree_node_orig"] = k8s == orig_node
                    row["agree_node_scaled"] = k8s == emu[prof]
                    row["agree_model"] = (k8s in model[prof]) if k8s else (not model[prof])
                rows.append(row)
                with open(progress, "a", encoding="utf-8") as f:
                    f.write(json.dumps({"row": row}) + "\n")
                line.append(f"{prof}: real={k8s or '-'} emu={orig_node or '-'}"
                            f"{'' if err or row['agree_node_orig'] else ' DIFF'}")
            print(f"[{i:3d}/{len(scenarios)}] {sc['scenario_id']} {sc['category']:20} "
                  + ("SETUP ERROR " + err if err else "  ".join(line)))
    finally:
        clear_namespace()
        clear_taints(workers)

    after = measure_nodes(workers)
    stable = all(after[n]["free"] == info[n]["free"] for n in WORKERS)
    summary = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "split": a.split, "scenarios": len(scenarios), "scale": a.scale, "minutes_this_session": round((time.time() - t0) / 60, 1),
        "node_image": kc.NODE_IMAGE, "scheduler_config": kc.SCHED_CONFIG,
        "server_version": kc.kubectl("version", "-o", "json", check=False),
        "nodes": {n: {k: v for k, v in info[n].items() if k != "free"} | {"free_cpu_m": info[n]["free"][0],
                  "free_mem_b": info[n]["free"][1]} for n in WORKERS},
        "nodes_unchanged_after_run": stable,
        "rounding": "pod sizes divided by the scale and rounded down to whole millicores / KiB",
        "taint_key_used": TAINT_KEY,
        "by_profile": summarize(rows),
    }
    ids = {sc["scenario_id"] for sc in scenarios}
    rows = [r for r in rows if r["scenario_id"] in ids]
    stem = kc.OUT_DIR / f"part_a_{a.split}"
    with open(f"{stem}_results.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    Path(f"{stem}_summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    Path(f"{stem}_summary.md").write_text(summary_markdown(summary), encoding="utf-8")
    print(summary_markdown(summary))


def load_progress(path: Path, header: dict[str, Any], fresh: bool) -> tuple[list[dict[str, Any]], set[str]]:
    """Rows saved by an earlier, interrupted run with the same split, scale and node sizes.
    A scenario counts as done only when the rows of all profiles were saved."""
    if fresh or not path.exists():
        return [], set()
    lines = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]
    if not lines or lines[0].get("header") != header:
        print(f"saved progress in {path.name} is from a different setup; starting from the first scenario")
        return [], set()
    rows = [x["row"] for x in lines[1:] if "row" in x]
    count: dict[str, int] = {}
    for r in rows:
        count[r["scenario_id"]] = count.get(r["scenario_id"], 0) + 1
    done = {sid for sid, c in count.items() if c == len(PROFILES)}
    return [r for r in rows if r["scenario_id"] in done], done


def summary_markdown(s: dict[str, Any]) -> str:
    lines = [f"# Phase 3 Part A: emulator vs real kube-scheduler ({s['split']}, {s['scenarios']} scenarios, "
             f"scale 1/{s['scale']:g})", "",
             "| Profile | Scenarios | Setup errors | Fits-or-not agrees with emulator | Same node as emulator "
             "(original sizes) | Same node as emulator (scaled sizes) | Real node among model's top |",
             "|---|---|---|---|---|---|---|"]
    names = {"least": "default (LeastAllocated)", "most": "MostAllocated"}
    for prof, r in s["by_profile"].items():
        lines.append(f"| {names[prof]} | {r['scenarios']} | {r['setup_errors']} | "
                     f"{r['feasibility_agreement_vs_emulator_original_pct']} % | "
                     f"{r['node_agreement_vs_emulator_original_pct']} % | {r['node_agreement_vs_emulator_scaled_pct']} % | "
                     f"{r['real_node_among_model_top_pct']} % |")
    lines += ["", f"Nodes unchanged after the run: {s['nodes_unchanged_after_run']}. "
              f"Run time (last session) {s['minutes_this_session']} min.", ""]
    for prof, r in s["by_profile"].items():
        if r["disagreements_vs_original"]:
            lines.append(f"## Disagreements, {names[prof]} ({len(r['disagreements_vs_original'])}, "
                         f"{r['disagreements_where_model_had_a_tie']} with a score tie in the model)")
            lines.append("| Scenario | Category | Real | Emulator (original) | Emulator (scaled) | Model top |")
            lines.append("|---|---|---|---|---|---|")
            for d in r["disagreements_vs_original"]:
                lines.append(f"| {d['scenario_id']} | {d['category']} | {d['k8s_node'] or 'unschedulable'} | "
                             f"{d['emu_orig_node'] or 'unschedulable'} | {d['emu_scaled_node'] or 'unschedulable'} | "
                             f"{d['model_top'] or 'unschedulable'} |")
            lines.append("")
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    main()
