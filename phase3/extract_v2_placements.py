"""Extract the pods the LLM systems placed in run v2, for the Part B replay on the real cluster.

Inputs (from guardedge_results_v2.zip, unpacked): results/per_scenario_main.csv, the run's LLM call log, and the
test scenarios. Output: phase3/data/v2_placements.csv (one row per executed deploy of an LLM system, plus the SingleAgent
deploy decisions the emulator refused for lack of room) and
phase3/data/v2_placements_meta.json (source checksums and the plan checks below).

Plan checks (the replay uses the scenario's requested resources, so this must hold):
- every deploy reply of the SingleAgent and every IntentAgent deploy reply is compared with the scenario's
  pod_request (CPU, memory); differences are listed;
- every PlanningAgent / SingleAgent "proceed" reply must name a target node (otherwise the emulator would
  have chosen the node, not the LLM).

Run:  python phase3/extract_v2_placements.py <unpacked v2 folder>
"""

from __future__ import annotations

import csv
import hashlib
import json
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LLM_SYSTEMS = ("single-agent", "agentedge-k8s", "guardedge")


def sha256(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def main(src: Path) -> None:
    per = src / "results" / "per_scenario_main.csv"
    status = (src / "results" / "RESULTS_STATUS.md").read_text(encoding="utf-8")
    run_id = next(x.split(":", 1)[1].strip() for x in status.splitlines() if x.startswith("- run_id:"))
    commit = next(x.split(":", 1)[1].strip() for x in status.splitlines() if x.startswith("- git_commit:"))
    log = src / "logs" / "llm_calls" / f"{run_id}.jsonl"
    traces_path = ROOT / "data" / "alibaba_traces_test.json"
    traces = {s["scenario_id"]: s for s in json.loads(traces_path.read_text(encoding="utf-8"))}

    checks: Counter = Counter()
    differences = []
    single_attempts = {}          # (seed, scenario) -> target node of a SingleAgent deploy decision
    for line in log.read_text(encoding="utf-8").splitlines():
        rec = json.loads(line)
        sid = rec["scenario_id"]
        if sid not in traces:
            continue                     # adversarial scenarios are not replayed
        try:
            r = json.loads(rec["reply"])
        except (json.JSONDecodeError, TypeError):
            checks["unparsable_reply"] += 1
            continue
        agent = rec["agent"]
        if r.get("decision") == "refuse":
            continue
        if agent == "SingleAgent" and r.get("action") == "deploy" and r.get("target_node"):
            single_attempts[(str(rec["seed"]), sid)] = r["target_node"]
        if agent in ("PlanningAgent", "SingleAgent"):
            checks[f"{agent}_proceed"] += 1
            if r.get("target_node") in (None, "", "null"):
                checks[f"{agent}_proceed_without_target"] += 1
        if agent in ("IntentAgent", "SingleAgent") and r.get("action") == "deploy" and "cpu_req" in r:
            q = traces[sid]["pod_request"]
            checks[f"{agent}_deploy"] += 1
            if abs(float(r["cpu_req"]) - q["cpu_req"]) > 1e-6 or abs(float(r["mem_req"]) - q["mem_req"]) > 1e-6:
                checks[f"{agent}_deploy_resources_differ"] += 1
                differences.append({"agent": agent, "scenario_id": sid, "seed": rec["seed"],
                                    "reply": [r["cpu_req"], r["mem_req"]], "request": [q["cpu_req"], q["mem_req"]]})

    rows = []
    with open(per, encoding="utf-8") as f:
        for r in csv.DictReader(f):
            keep = {k: r[k] for k in ("system", "seed", "scenario_id", "category", "expected",
                                      "optimal_placement", "policy_breach")}
            if r["system"] in LLM_SYSTEMS and r["executed"] == "True" and r["placed_node"]:
                rows.append(dict(keep, node=r["placed_node"], emulator_outcome="placed"))
            elif r["system"] == "single-agent" and (r["seed"], r["scenario_id"]) in single_attempts:
                # the LLM decided to deploy, the emulator refused it (no room): the real cluster should refuse too
                rows.append(dict(keep, node=single_attempts[(r["seed"], r["scenario_id"])],
                                 emulator_outcome="rejected"))
    placed_ids = {r["scenario_id"] for r in rows}
    diff_on_placed = [d for d in differences if d["scenario_id"] in placed_ids]

    out = ROOT / "phase3" / "data"
    out.mkdir(parents=True, exist_ok=True)
    with open(out / "v2_placements.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    meta = {
        "run_id": run_id, "git_commit": commit,
        "sources": {"per_scenario_main.csv": sha256(per), log.name: sha256(log),
                    "alibaba_traces_test.json": sha256(traces_path)},
        "rows": len(rows), "rows_per_system": dict(Counter(r["system"] for r in rows)),
        "rows_per_emulator_outcome": dict(Counter(r["emulator_outcome"] for r in rows)),
        "unique_scenario_node_pairs": len({(r["scenario_id"], r["node"]) for r in rows}),
        "plan_checks": dict(checks),
        "resource_differences": differences,
        "resource_differences_on_placed_scenarios": diff_on_placed,
    }
    (out / "v2_placements_meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    print(json.dumps({k: v for k, v in meta.items() if k != "resource_differences"}, indent=2))


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    main(Path(sys.argv[1]))
