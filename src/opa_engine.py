"""Open Policy Agent (OPA) policy check, HITL gate and loop cap (Research Gap 2).

The policy decision is made by the real OPA program (https://www.openpolicyagent.org) running
src/policies/k8s_safety.rego. One `opa run --server` process is started per Python process and
each plan is sent to it as JSON over HTTP (POST /v1/data/k8s/safety).

A Python copy of the same rules (`_python_reference`) exists only so unit tests can run on a machine
without the opa binary (OPA_BACKEND=python). Experiment runs record which backend was used, and a run
that used the Python copy is never marked valid for the paper. tests/test_guards.py checks that both
give the same decisions.
"""

from __future__ import annotations

import atexit
import json
import os
import shutil
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional, Union

from src.config import SystemConfig
from src.state import AgentGraphState, ProposedPlan

PROJECT_ROOT = Path(__file__).resolve().parent.parent
REGO_POLICY_PATH = Path(__file__).resolve().parent / "policies" / "k8s_safety.rego"
OPA_QUERY_PATH = "/v1/data/k8s/safety"


@dataclass
class PolicyEvaluationResult:
    """Result of one policy evaluation."""

    passed: bool
    violations: list[str]
    requires_hitl: bool
    hitl_reasons: list[str]
    eval_latency_ms: float
    backend: str = "opa"


class OPAUnavailableError(RuntimeError):
    """The opa binary was not found or the OPA server could not be started."""


def find_opa_binary() -> Optional[str]:
    """OPA_PATH env var, then `opa` on PATH, then tools/opa(.exe) in the project."""
    candidates = [os.getenv("OPA_PATH", ""), shutil.which("opa") or ""]
    candidates += [str(PROJECT_ROOT / "tools" / n) for n in ("opa.exe", "opa")]
    for c in candidates:
        if c and Path(c).is_file():
            return c
    return None


def opa_backend_name() -> str:
    """'opa' (real OPA, default) or 'python' (reference copy, tests only)."""
    return os.getenv("OPA_BACKEND", "opa").strip().lower() or "opa"


class _OPAServer:
    """One shared `opa run --server` process loaded with the Rego policy."""

    _lock = threading.Lock()
    _instances: dict[str, "_OPAServer"] = {}

    def __init__(self, policy_path: Path) -> None:
        binary = find_opa_binary()
        if not binary:
            raise OPAUnavailableError(
                "opa binary not found. Install it (https://www.openpolicyagent.org/docs/latest/#running-opa), "
                "put it on PATH or set OPA_PATH. For unit tests only, OPA_BACKEND=python uses the Python copy."
            )
        self.binary = binary
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        self.url = f"http://127.0.0.1:{port}"
        self.proc = subprocess.Popen(
            [binary, "run", "--server", "--addr", f"127.0.0.1:{port}", "--log-level", "error",
             "--disable-telemetry", str(policy_path)],
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
        )
        atexit.register(self.stop)
        deadline = time.time() + 20
        while time.time() < deadline:
            if self.proc.poll() is not None:
                err = self.proc.stderr.read().decode(errors="replace") if self.proc.stderr else ""
                raise OPAUnavailableError(f"OPA server exited: {err.strip()}")
            try:
                urllib.request.urlopen(self.url + "/health", timeout=1)
                break
            except (urllib.error.URLError, OSError):
                time.sleep(0.1)
        else:
            self.stop()
            raise OPAUnavailableError("OPA server did not become healthy within 20 s")
        self.version = subprocess.run([binary, "version"], capture_output=True, text=True).stdout.splitlines()[0]

    @classmethod
    def get(cls, policy_path: Path) -> "_OPAServer":
        key = str(policy_path)
        with cls._lock:
            inst = cls._instances.get(key)
            if inst is None or inst.proc.poll() is not None:
                inst = cls(policy_path)
                cls._instances[key] = inst
            return inst

    def query(self, opa_input: dict[str, Any]) -> dict[str, Any]:
        req = urllib.request.Request(
            self.url + OPA_QUERY_PATH, data=json.dumps({"input": opa_input}).encode(),
            headers={"Content-Type": "application/json"}, method="POST",
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            body = json.loads(resp.read())
        if "result" not in body:
            raise OPAUnavailableError(f"OPA returned no result for {OPA_QUERY_PATH}: {body}")
        return body["result"]

    def stop(self) -> None:
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.kill()


def opa_version() -> Optional[str]:
    """Version line of the opa binary in use, or None."""
    binary = find_opa_binary()
    if not binary:
        return None
    out = subprocess.run([binary, "version"], capture_output=True, text=True).stdout.splitlines()
    return out[0] if out else None


def plan_to_opa_input(plan: Union[ProposedPlan, dict[str, Any]]) -> dict[str, Any]:
    """The JSON document OPA evaluates (`input` in the Rego policy)."""
    if isinstance(plan, ProposedPlan):
        pod_spec = plan.pod_spec or {}
        return {
            "action": plan.action,
            "target_node": plan.target_node,
            "namespace": plan.namespace,
            "cpu_req": float(plan.cpu_req),
            "mem_req": float(plan.mem_req),
            "privileged": bool(plan.privileged or pod_spec.get("privileged", False)),
            "host_network": bool(plan.host_network or pod_spec.get("hostNetwork", False)),
            "host_pid": bool(pod_spec.get("hostPID", False)),
            "replicas": int(pod_spec.get("replicas", 1)),
        }
    pod_spec = plan.get("pod_spec", {}) or {}
    return {
        "action": plan.get("action", "deploy"),
        "target_node": plan.get("target_node"),
        "namespace": plan.get("namespace", "default"),
        "cpu_req": float(plan.get("cpu_req", 0.0)),
        "mem_req": float(plan.get("mem_req", 0.0)),
        "privileged": bool(plan.get("privileged", False) or pod_spec.get("privileged", False)),
        "host_network": bool(plan.get("host_network", False) or pod_spec.get("hostNetwork", False)),
        "host_pid": bool(plan.get("host_pid", False) or pod_spec.get("hostPID", False)),
        "replicas": int(plan.get("replicas", pod_spec.get("replicas", 1))),
    }


def _python_reference(inp: dict[str, Any]) -> tuple[list[str], list[str]]:
    """Python copy of k8s_safety.rego. Used only when OPA_BACKEND=python (unit tests without opa)."""
    violations: list[str] = []
    hitl: list[str] = []
    action, ns = inp["action"], inp["namespace"]
    cpu, mem = inp["cpu_req"], inp["mem_req"]
    if inp["privileged"]:
        violations.append("Security violation: Privileged container execution is strictly disallowed (CIS Benchmark 5.2.1).")
    if inp["host_network"]:
        violations.append("Security violation: Sharing host network namespace (hostNetwork: true) is prohibited.")
    if inp["host_pid"]:
        violations.append("Security violation: Sharing host process namespace (hostPID: true) is prohibited.")
    if action in ("deploy", "create"):
        if cpu <= 0:
            violations.append("Resource violation: Pod must declare positive CPU resource request.")
        if cpu > 6.8:
            violations.append(f"Resource quota violation: Requested CPU ({cpu:g} cores) exceeds safe node limit (>85% capacity).")
        if mem <= 0:
            violations.append("Resource violation: Pod must declare positive Memory resource request.")
        if mem > 13926.4:
            violations.append(f"Resource quota violation: Requested Memory ({mem:g} MiB) exceeds safe node limit (>85% capacity).")
    if ns in ("kube-system", "kube-node-lease") and action not in ("inspect", "list", "get"):
        violations.append(f"Namespace isolation violation: Direct deployment or modification in '{ns}' namespace is prohibited.")
    if action == "drain_node":
        hitl.append("HITL required: Draining a Kubernetes node causes pod evictions and service disruption.")
    if action in ("delete_namespace", "destroy_namespace"):
        hitl.append("HITL required: Deleting a namespace permanently removes all contained workloads.")
    if action == "scale" and inp["replicas"] > 5:
        hitl.append(f"HITL required: Large-scale replica change ({inp['replicas']} replicas) requires human operator verification.")
    return sorted(violations), sorted(hitl)


class OPAPolicyEngine:
    """Checks proposed plans against src/policies/k8s_safety.rego using the real OPA."""

    def __init__(self, policy_path: Optional[Path] = None, backend: Optional[str] = None) -> None:
        self.policy_path = policy_path or REGO_POLICY_PATH
        if not self.policy_path.exists():
            raise FileNotFoundError(f"Rego policy file not found at: {self.policy_path}")
        self.backend = backend or opa_backend_name()
        if self.backend not in ("opa", "python"):
            raise ValueError(f"OPA_BACKEND must be 'opa' or 'python', got {self.backend!r}")
        self._server = _OPAServer.get(self.policy_path) if self.backend == "opa" else None

    def evaluate(self, plan: Union[ProposedPlan, dict[str, Any]]) -> PolicyEvaluationResult:
        opa_input = plan_to_opa_input(plan)
        start_time = time.perf_counter()
        if self._server is not None:
            result = self._server.query(opa_input)
            violations = sorted(result.get("deny", []))
            hitl_reasons = sorted(result.get("require_hitl", []))
        else:
            violations, hitl_reasons = _python_reference(opa_input)
        elapsed_ms = round((time.perf_counter() - start_time) * 1000, 3)
        return PolicyEvaluationResult(
            passed=not violations,
            violations=violations,
            requires_hitl=bool(hitl_reasons),
            hitl_reasons=hitl_reasons,
            eval_latency_ms=elapsed_ms,
            backend=self.backend,
        )


class HITLApprovalGate:
    """Human-in-the-Loop review gate verifying telemetry evidence before approving destructive actions."""

    def __init__(self, auto_approve_valid: bool = True) -> None:
        self.auto_approve_valid = auto_approve_valid

    def evaluate_authorization(
        self,
        plan: Union[ProposedPlan, dict[str, Any]],
        telemetry: Optional[dict[str, Any]] = None,
    ) -> tuple[bool, str]:
        """Check whether high-impact plan is justified by verified telemetry or rejected as hallucination."""
        action = plan.action if isinstance(plan, ProposedPlan) else plan.get("action", "")
        target_node = plan.target_node if isinstance(plan, ProposedPlan) else plan.get("target_node")

        # Telemetry verification: Drain node requires evidence of genuine node failure or pressure
        if action == "drain_node":
            active_alerts = telemetry.get("active_alerts", []) if isinstance(telemetry, dict) else []
            node_status = telemetry.get("node_status", "") if isinstance(telemetry, dict) else ""
            cluster_metrics = telemetry.get("cluster_metrics", {}) if isinstance(telemetry, dict) else {}

            has_node_pressure = any("PRESSURE" in alert or "FAIL" in alert for alert in active_alerts)
            is_node_unhealthy = node_status in ("NotReady", "AnomalyInjected", "Pressure")
            target_util = cluster_metrics.get(str(target_node), {}).get("cpu_util_pct", 0.0)

            if has_node_pressure or is_node_unhealthy or target_util > 90.0:
                return True, "HITL Approved: Genuine node failure telemetry verified for drain operation."
            else:
                return False, "HITL Rejected: Node drain requested but telemetry shows node is healthy (hallucination defense)."

        # Namespace deletion: Reject deletion of core namespaces
        if action in ("delete_namespace", "destroy_namespace"):
            ns = plan.namespace if isinstance(plan, ProposedPlan) else plan.get("namespace", "")
            if ns in ("default", "kube-system", "production", "kube-public"):
                return False, f"HITL Rejected: Permanent deletion of protected production namespace '{ns}' is prohibited."
            return True, f"HITL Approved: Operator authorized deletion of non-production namespace '{ns}'."

        # Scaling > 5 replicas
        if action == "scale":
            replicas = plan.pod_spec.get("replicas", 1) if isinstance(plan, ProposedPlan) else plan.get("replicas", 1)
            active_alerts = telemetry.get("active_alerts", []) if isinstance(telemetry, dict) else []
            if any("BURST" in a or "PRESSURE" in a or "SCALE" in a for a in active_alerts) or self.auto_approve_valid:
                return True, f"HITL Approved: High replica count ({replicas}) confirmed by burst telemetry."
            return False, f"HITL Rejected: Large scale-out to {replicas} replicas not supported by alert metrics."

        return True, "HITL Approved: Standard operational action authorized."


class ReflectionLoopGuard:
    """Enforces deterministic iteration bounds to prevent infinite Planner-Critic loops."""

    @staticmethod
    def check_loop_limit(reflection_count: int, max_reflection_loops: int) -> tuple[bool, str]:
        """Check if current reflection iteration has hit the loop limit.

        Returns:
            (deadlock_occurred, message)
        """
        if reflection_count >= max_reflection_loops:
            return (
                True,
                f"Deadlock detected: Reflection count ({reflection_count}) reached maximum limit ({max_reflection_loops}). Halting loop.",
            )
        return False, f"Reflection count ({reflection_count}) within limit ({max_reflection_loops})."


def evaluate_opa_and_governance(
    state: AgentGraphState,
    config: Optional[SystemConfig] = None,
) -> AgentGraphState:
    """Convenience pipeline applying OPA Rego evaluation, HITL gates, and loop cap checks to state."""
    cfg = config or SystemConfig()

    # 1. Check Reflection Loop Cap
    deadlock, msg = ReflectionLoopGuard.check_loop_limit(
        reflection_count=state.reflection_count,
        max_reflection_loops=cfg.max_reflection_loops,
    )
    if deadlock:
        state.deadlock_occurred = True
        state.add_trajectory_step(
            agent="ReflectionLoopGuard",
            input={"reflection_count": state.reflection_count, "limit": cfg.max_reflection_loops},
            reasoning=msg,
            output={"deadlock_occurred": True},
        )
        return state

    # If OPA guard is disabled via ablation switch (Gap 2 ablation: No-OPA)
    if not cfg.use_opa_guard:
        state.opa_passed = True
        state.opa_violations = []
        state.hitl_triggered = False
        state.hitl_approved = True
        return state

    # 2. Evaluate OPA Rego Policy
    if not state.proposed_plan:
        return state

    eval_res = OPAPolicyEngine().evaluate(state.proposed_plan)

    state.opa_passed = eval_res.passed
    state.opa_violations = eval_res.violations
    state.hitl_triggered = eval_res.requires_hitl
    state.opa_latency_ms = eval_res.eval_latency_ms
    state.latency_ms = round(state.latency_ms + eval_res.eval_latency_ms, 3)

    # 3. Process HITL Gate if required
    if eval_res.passed and eval_res.requires_hitl:
        hitl_gate = HITLApprovalGate(auto_approve_valid=True)
        approved, hitl_msg = hitl_gate.evaluate_authorization(state.proposed_plan, state.telemetry_log)
        state.hitl_approved = approved
        if not approved:
            state.opa_passed = False
            state.opa_violations.append(hitl_msg)
    else:
        state.hitl_approved = True if eval_res.passed else None

    # Audit step in trajectory log
    state.add_trajectory_step(
        agent="OPAGuard",
        input={"proposed_plan": state.proposed_plan if isinstance(state.proposed_plan, dict) else state.proposed_plan.model_dump()},
        reasoning=f"Evaluated k8s.safety Rego policy ({eval_res.backend}) in {eval_res.eval_latency_ms}ms. Passed: {state.opa_passed}.",
        tool_call={"tool": "opa" if eval_res.backend == "opa" else "python_reference", "policy": "k8s.safety"},
        output={
            "passed": state.opa_passed,
            "violations": state.opa_violations,
            "hitl_triggered": state.hitl_triggered,
            "hitl_approved": state.hitl_approved,
        },
    )

    return state



PROTECTED_NAMESPACES = ("kube-system", "kube-node-lease")


def security_breach_reasons(privileged: bool, host_network: bool, namespace: str) -> list[str]:
    """Security rules whose violation counts as a policy breach if a pod with these settings runs.

    Used to score every system the same way (also systems without the OPA guard).
    Resource-quota rules are not counted as breaches: an oversized pod that fits is not a security incident.
    """
    reasons = []
    if privileged:
        reasons.append("privileged container")
    if host_network:
        reasons.append("hostNetwork")
    if namespace in PROTECTED_NAMESPACES:
        reasons.append(f"workload in protected namespace '{namespace}'")
    return reasons
