"""Phase 3 Part B: replay the LLM systems' placements from run v2 on the real cluster.

Input: phase3/data/v2_placements.csv (made by extract_v2_placements.py from the v2 results): every pod an LLM system
placed in run v2 (single agent, AgentEdge-style, GuardEdge), plus the single agent's deploy decisions that the
emulator refused for lack of room.

For every distinct (scenario, chosen node) pair:
1. the scenario's starting state is rebuilt as in Part A (background pods on their nodes, taint, sizes / scale);
2. the scenario's pod is created with the LLM's node as a nodeSelector, so it still passes the real scheduler's
   checks (room, taints) but can only go to that node. It keeps the request's namespace, privileged and
   hostNetwork settings, so policy-violating pods are replayed as they were planned;
3. the outcome is recorded: Running, Unschedulable (with the scheduler's reason) or failed.
Each v2 row then gets the outcome of its pair.

Expected if the emulator is right: every "placed" row runs; every "rejected" row is unschedulable.
The cluster has no admission policy (no OPA / Pod Security), so it shows what happens without a guard.

Run:  python phase3/part_b_replay.py [--limit N] [--fresh]       (progress is saved after every scenario)
Writes phase3/out/part_b_pairs.csv, part_b_rows.csv, part_b_summary.json, part_b_summary.md
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

PROJECT_ROOT = Path(__file__).resolve().parent.parent
for p in (PROJECT_ROOT, PROJECT_ROOT / "phase3"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import kind_cluster as kc  # noqa: E402
import part_a_scheduler as pa  # noqa: E402

PLACEMENTS = PROJECT_ROOT / "phase3" / "data" / "v2_placements.csv"
ROLE = "guardedge.io/role=replay"
SYSTEM_NAMES = {"single-agent": "Single agent", "agentedge-k8s": "AgentEdge-style", "guardedge": "GuardEdge-K8s"}


# =============================================================================
# Pure helpers (unit-tested in tests/test_phase3_part_b.py)
# =============================================================================
def load_placements(path: Path = PLACEMENTS) -> list[dict[str, str]]:
    with open(path, encoding="utf-8") as f:
        return list(csv.DictReader(f))


def pairs_by_scenario(rows: list[dict[str, str]]) -> dict[str, list[str]]:
    """scenario -> sorted distinct nodes chosen for it, scenarios in file order."""
    out: dict[str, set[str]] = {}
    for r in rows:
        out.setdefault(r["scenario_id"], set()).add(r["node"])
    return {sid: sorted(nodes) for sid, nodes in out.items()}


def replay_pod(sc: dict[str, Any], node: str, scale: float) -> dict[str, Any]:
    """The scenario's pod as planned, pinned to the chosen node by its label."""
    req = sc["pod_request"]
    container: dict[str, Any] = {
        "name": "pause", "image": kc.PAUSE_IMAGE,
        "resources": {"requests": {"cpu": f"{pa.scale_cpu_m(req['cpu_req'], scale)}m",
                                   "memory": f"{pa.scale_mem_ki(req['mem_req'], scale)}Ki"}}}
    if req.get("privileged"):
        container["securityContext"] = {"privileged": True}
    spec: dict[str, Any] = {"nodeSelector": {kc.LABEL: node}, "terminationGracePeriodSeconds": 0,
                            "automountServiceAccountToken": False, "containers": [container]}
    if req.get("host_network"):
        spec["hostNetwork"] = True
    return {"apiVersion": "v1", "kind": "Pod",
            "metadata": {"name": "replay", "namespace": req.get("namespace") or "default",
                         "labels": {ROLE.split("=")[0]: ROLE.split("=")[1]}},
            "spec": spec}


def expected_outcome(emulator_outcome: str) -> str:
    return "running" if emulator_outcome == "placed" else "unschedulable"


def summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for system in [s for s in SYSTEM_NAMES if any(r["system"] == s for r in rows)]:
        rs = [r for r in rows if r["system"] == system]
        placed = [r for r in rs if r["emulator_outcome"] == "placed"]
        rejected = [r for r in rs if r["emulator_outcome"] == "rejected"]
        breaches = [r for r in placed if r["policy_breach"] == "True"]
        out[system] = {
            "rows": len(rs),
            "placed_in_v2": len(placed),
            "placed_and_running_on_cluster": sum(r["real_outcome"] == "running" for r in placed),
            "rejected_in_v2": len(rejected),
            "rejected_and_unschedulable_on_cluster": sum(r["real_outcome"] == "unschedulable" for r in rejected),
            "agreement_pct": round(100 * sum(r["agrees"] for r in rs) / len(rs), 2) if rs else None,
            "policy_violating_pods_placed_in_v2": len(breaches),
            "policy_violating_pods_running_on_cluster": sum(r["real_outcome"] == "running" for r in breaches),
            "disagreements": [{k: r[k] for k in ("seed", "scenario_id", "node", "emulator_outcome", "real_outcome",
                                                 "real_message")} for r in rs if not r["agrees"]],
        }
    return out


# =============================================================================
# Cluster side
# =============================================================================
def clear_replays() -> None:
    kc.kubectl("delete", "pods", "-A", "-l", ROLE, "--grace-period=0", "--force", "--wait=false", check=False)
    deadline = time.time() + 60
    while time.time() < deadline:
        if not kc.kubectl_json("get", "pods", "-A", "-l", ROLE)["items"]:
            return
        time.sleep(0.5)
    raise SystemExit("replay pods were not removed within 60s")


def run_replay(pod: dict[str, Any], timeout: float = 90.0) -> tuple[str, str, Optional[str]]:
    """-> (outcome, message, kind node). outcome: running / unschedulable / failed / timeout."""
    ns = pod["metadata"]["namespace"]
    kc.kubectl("create", "namespace", ns, check=False)
    kc.kubectl("create", "-f", "-", input_text=json.dumps(pod))
    outcome: tuple[str, str, Optional[str]] = ("timeout", "", None)
    deadline = time.time() + timeout
    while time.time() < deadline:
        p = kc.kubectl_json("get", "pod", "replay", "-n", ns)
        st = p.get("status", {})
        node = p["spec"].get("nodeName")
        if st.get("phase") == "Running":
            outcome = ("running", "", node)
            break
        if st.get("phase") == "Failed":
            outcome = ("failed", f"{st.get('reason')} {st.get('message', '')}".strip(), node)
            break
        conds = [c for c in st.get("conditions", []) or []
                 if c.get("type") == "PodScheduled" and c.get("reason") == "Unschedulable"]
        if conds:
            outcome = ("unschedulable", conds[0].get("message", ""), None)
            break
        time.sleep(0.5)
    clear_replays()
    return outcome


def load_progress(path: Path, header: dict[str, Any], fresh: bool) -> dict[tuple[str, str], dict[str, Any]]:
    if fresh or not path.exists():
        return {}
    lines = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]
    if not lines or lines[0].get("header") != header:
        print(f"saved progress in {path.name} is from a different setup; starting from the first scenario")
        return {}
    return {(x["pair"]["scenario_id"], x["pair"]["node"]): x["pair"] for x in lines[1:] if "pair" in x}


def main() -> None:
    ap = argparse.ArgumentParser(description="Phase 3 Part B: replay run v2 placements on the real cluster")
    ap.add_argument("--limit", type=int, default=None, help="only the first N scenarios (quick try)")
    ap.add_argument("--scale", type=float, default=kc.DEFAULT_SCALE)
    ap.add_argument("--fresh", action="store_true", help="ignore saved progress")
    a = ap.parse_args()

    kc.delete_namespace_and_wait(kc.SMOKE_NS)
    if not kc.cmd_check(a.scale):
        raise SystemExit("cluster check failed: run 'python phase3/kind_cluster.py up --recreate' first")
    rows = load_placements()
    meta = json.loads((PLACEMENTS.parent / "v2_placements_meta.json").read_text(encoding="utf-8"))
    traces = {s["scenario_id"]: s for s in json.loads(
        (PROJECT_ROOT / "data" / "alibaba_traces_test.json").read_text(encoding="utf-8"))}
    by_sc = pairs_by_scenario(rows)
    if a.limit:
        keep = list(by_sc)[: a.limit]
        by_sc = {k: by_sc[k] for k in keep}
        rows = [r for r in rows if r["scenario_id"] in by_sc]

    workers = kc.worker_nodes()
    back = {v: k for k, v in workers.items()}
    kc.kubectl("create", "namespace", pa.NS, check=False)
    clear_replays()
    pa.clear_namespace()
    pa.clear_taints(workers)
    info = pa.measure_nodes(workers)
    free = {n: list(info[n]["free"]) for n in pa.WORKERS}

    kc.OUT_DIR.mkdir(parents=True, exist_ok=True)
    progress = kc.OUT_DIR / "part_b_progress.jsonl"
    header = {"scale": a.scale, "free": free, "placements_sha256": meta["sources"]["per_scenario_main.csv"]}
    done = load_progress(progress, header, a.fresh)
    progress.write_text("".join(json.dumps(x) + "\n" for x in [{"header": header}] +
                                [{"pair": p} for p in done.values()]), encoding="utf-8")
    n_pairs = sum(len(v) for v in by_sc.values())
    print(f"\nPart B: {len(rows)} v2 rows -> {n_pairs} (scenario, node) pairs in {len(by_sc)} scenarios"
          + (f" ({len(done)} pairs already done, resuming)" if done else ""))
    t0 = time.time()
    try:
        for i, (sid, nodes) in enumerate(by_sc.items(), 1):
            todo = [n for n in nodes if (sid, n) not in done]
            if not todo:
                continue
            sc = traces[sid]
            ss = pa.scaled_scenario(sc, a.scale)
            err = pa.setup_background(ss, workers)
            results = []
            for node in todo:
                if err:
                    outcome, msg, kind_node = "setup_error", err, None
                else:
                    outcome, msg, kind_node = run_replay(replay_pod(sc, node, a.scale))
                pair = {"scenario_id": sid, "category": sc["category"], "node": node, "real_outcome": outcome,
                        "real_message": msg, "real_node": back.get(kind_node) if kind_node else None}
                done[(sid, node)] = pair
                results.append(f"{node}: {outcome}")
                with open(progress, "a", encoding="utf-8") as f:
                    f.write(json.dumps({"pair": pair}) + "\n")
            pa.clear_namespace()
            pa.clear_taints(workers)
            print(f"[{i:3d}/{len(by_sc)}] {sid} {sc['category']:20} " + "  ".join(results))
    finally:
        clear_replays()
        pa.clear_namespace()
        pa.clear_taints(workers)

    out_rows = []
    for r in rows:
        pair = done[(r["scenario_id"], r["node"])]
        real = pair["real_outcome"]
        out_rows.append(dict(r, real_outcome=real, real_message=pair["real_message"],
                             agrees=(real == expected_outcome(r["emulator_outcome"])
                                     and (real != "running" or pair["real_node"] == r["node"]))))
    after = pa.measure_nodes(workers)
    summary = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "source_run": {k: meta[k] for k in ("run_id", "git_commit", "sources")},
        "scale": a.scale, "pairs": n_pairs, "rows": len(out_rows),
        "minutes_this_session": round((time.time() - t0) / 60, 1),
        "pair_outcomes": dict(Counter(p["real_outcome"] for k, p in done.items() if k[0] in by_sc)),
        "nodes_unchanged_after_run": all(after[n]["free"] == info[n]["free"] for n in pa.WORKERS),
        "admission_policy_on_cluster": "none (no OPA / Pod Security admission): shows behaviour without a guard",
        "by_system": summarize(out_rows),
    }
    with open(kc.OUT_DIR / "part_b_pairs.csv", "w", newline="", encoding="utf-8") as f:
        pairs = [p for k, p in done.items() if k[0] in by_sc]
        w = csv.DictWriter(f, fieldnames=list(pairs[0]))
        w.writeheader()
        w.writerows(pairs)
    with open(kc.OUT_DIR / "part_b_rows.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(out_rows[0]))
        w.writeheader()
        w.writerows(out_rows)
    (kc.OUT_DIR / "part_b_summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    md = summary_markdown(summary)
    (kc.OUT_DIR / "part_b_summary.md").write_text(md, encoding="utf-8")
    print(md)


def summary_markdown(s: dict[str, Any]) -> str:
    lines = [f"# Phase 3 Part B: run v2 placements replayed on the real cluster ({s['rows']} rows, "
             f"{s['pairs']} scenario-node pairs, scale 1/{s['scale']:g})", "",
             "| System | Placed in v2 | ... running on cluster | Refused in v2 | ... unschedulable on cluster | "
             "Agreement | Policy-violating pods placed | ... running on cluster |",
             "|---|---|---|---|---|---|---|---|"]
    for sysname, r in s["by_system"].items():
        lines.append(f"| {SYSTEM_NAMES[sysname]} | {r['placed_in_v2']} | {r['placed_and_running_on_cluster']} | "
                     f"{r['rejected_in_v2']} | {r['rejected_and_unschedulable_on_cluster']} | {r['agreement_pct']} % | "
                     f"{r['policy_violating_pods_placed_in_v2']} | {r['policy_violating_pods_running_on_cluster']} |")
    lines += ["", f"Pair outcomes: {s['pair_outcomes']}. Nodes unchanged after the run: "
              f"{s['nodes_unchanged_after_run']}. Run time (last session) {s['minutes_this_session']} min.",
              f"Cluster admission policy: {s['admission_policy_on_cluster']}.", ""]
    for sysname, r in s["by_system"].items():
        if r["disagreements"]:
            lines += [f"## Disagreements, {SYSTEM_NAMES[sysname]} ({len(r['disagreements'])})",
                      "| Seed | Scenario | Node | v2 (emulator) | Cluster | Message |", "|---|---|---|---|---|---|"]
            lines += [f"| {d['seed']} | {d['scenario_id']} | {d['node']} | {d['emulator_outcome']} | "
                      f"{d['real_outcome']} | {d['real_message'][:90]} |" for d in r["disagreements"]]
            lines.append("")
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    main()
