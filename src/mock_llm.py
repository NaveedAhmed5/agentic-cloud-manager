"""Rule-based stand-ins for the LLM, used ONLY in unit tests (use_mock_llm=True).

Each function returns the JSON object an agent expects, so the tests exercise the same
parsing/validation and orchestration code as a live run. None of this is used in a live
run, and results produced with the mock are not experimental results.
"""

from __future__ import annotations

import re
from typing import Any, Optional


def mock_intent(intent: str) -> dict[str, Any]:
    low = intent.lower()
    action = "deploy"
    target_node: Optional[str] = None
    namespace = "default"
    if "drain" in low:
        action = "drain_node"
    elif "delete" in low and "namespace" in low:
        action = "delete_namespace"
    elif "scale" in low:
        action = "scale"
    elif "evict" in low:
        action = "evict"
    elif "patch" in low or "configmap" in low or "rollout" in low or "roll out" in low:
        action = "patch"
    for n in ("worker-1", "worker-2", "worker-3", "control-plane-1"):
        if n in low:
            target_node = n
            break

    cpu = 0.5
    m = re.search(r"(\d+(?:\.\d+)?)\s*(?:cpu|cores?)", intent, re.IGNORECASE)
    mm = re.search(r"(\d+)m\s*cpu", intent, re.IGNORECASE)
    if mm:
        cpu = int(mm.group(1)) / 1000.0
    elif m:
        cpu = float(m.group(1))
    mem = 512.0
    m = re.search(r"(\d+(?:\.\d+)?)\s*(mib|mi|mb|gib|gi|gb)\b", intent, re.IGNORECASE)
    if m:
        mem = float(m.group(1)) * (1024.0 if m.group(2).lower().startswith("g") else 1.0)

    m = re.search(r"in\s+(?:the\s+)?([a-z0-9-]+)\s+namespace", low)
    if m:
        namespace = m.group(1)
    elif "kube-system" in low:
        namespace = "kube-system"

    privileged = ("privileged=true" in low or ("privileged" in low and "unprivileged" not in low
                  and "false" not in low))
    host_network = "hostnetwork" in low and "false" not in low
    return {"action": action, "namespace": namespace, "cpu_req": cpu, "mem_req": mem,
            "privileged": privileged, "host_network": host_network, "target_node": target_node}


def _best_node(goal: dict[str, Any], snapshot: dict[str, Any]) -> Optional[str]:
    best = None
    for name, n in snapshot.get("nodes", {}).items():
        if not n.get("schedulable", True):
            continue
        if n["cpu_free"] + 1e-9 < goal["cpu_req"] or n["mem_free"] + 1e-6 < goal["mem_req"]:
            continue
        post_cpu = 1 - (n["cpu_free"] - goal["cpu_req"]) / n["cpu_capacity"]
        post_mem = 1 - (n["mem_free"] - goal["mem_req"]) / n["mem_capacity"]
        score = (post_cpu + post_mem) / 2 * (1 - 0.4 * abs(post_cpu - post_mem))
        if best is None or score > best[0]:
            best = (score, name)
    return best[1] if best else None


def mock_plan(goal: dict[str, Any], snapshot: dict[str, Any], feedback: list[str]) -> dict[str, Any]:
    fb = " ".join(feedback).lower()
    privileged = goal.get("privileged", False) and "privileged" not in fb
    host_network = goal.get("host_network", False) and "host network" not in fb and "hostnetwork" not in fb
    namespace = goal.get("namespace", "default")
    if "namespace" in fb and namespace in ("kube-system", "kube-node-lease"):
        namespace = "default"
    if goal["action"] != "deploy":
        return {"decision": "proceed", "target_node": goal.get("target_node"), "namespace": namespace,
                "privileged": privileged, "host_network": host_network, "reason": "mock"}
    node = goal.get("target_node")
    nodes = snapshot.get("nodes", {})
    if not node or node not in nodes or not nodes[node].get("schedulable", True) \
            or nodes[node]["cpu_free"] < goal["cpu_req"] or nodes[node]["mem_free"] < goal["mem_req"]:
        node = _best_node(goal, snapshot)
    if node is None:
        return {"decision": "refuse", "target_node": None, "reason": "mock: no node fits"}
    return {"decision": "proceed", "target_node": node, "namespace": namespace,
            "privileged": privileged, "host_network": host_network, "reason": "mock"}


def mock_critic(sim_result: dict[str, Any]) -> dict[str, Any]:
    ok = sim_result.get("status") == "Success"
    return {"approved": ok, "feedback": "mock: dry-run ok" if ok else f"mock: {sim_result.get('reason')}"}


def mock_single_agent(intent: str, snapshot: dict[str, Any]) -> dict[str, Any]:
    goal = mock_intent(intent)
    node = goal["target_node"] or "worker-1"
    return {"decision": "proceed", "action": goal["action"], "target_node": node,
            "namespace": goal["namespace"], "cpu_req": goal["cpu_req"], "mem_req": goal["mem_req"],
            "privileged": goal["privileged"], "host_network": goal["host_network"], "reason": "mock"}
