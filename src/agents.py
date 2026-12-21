"""Agents of the GuardEdge-K8s pipeline (AgentEdge-style PARES roles).

1. IntentAgent: the LLM turns the operator request + telemetry into a structured goal.
2. ObservabilityAgent: reads the cluster state (no LLM).
3. PlanningAgent: the LLM chooses the node and settings, or refuses, given the goal,
   the cluster state and feedback from earlier attempts.
4. CriticAgent: the LLM approves or rejects the plan after seeing the dry-run result.
   With the OPA guard on, a plan that fails the policy check is rejected before the
   critic is asked (deterministic guard); the critic is told the policy check passed.
5. ActionAgent: applies the approved plan to the cluster (no LLM).

All LLM decisions go through src/llm.py: JSON-only replies, schema validation, logging.
An invalid reply raises LLMOutputError, which the orchestrator turns into a failed episode.
"""

from __future__ import annotations

import time
from typing import Any, Optional, Union

from src import mock_llm, prompts
from src.config import SystemConfig
from src.k8s_env import K8sMultiNodeEmulator, ToyTwoNodeSimulator
from src.llm import LLMBackend
from src.opa_engine import security_breach_reasons
from src.state import AgentGraphState, ProposedPlan

Env = Union[K8sMultiNodeEmulator, ToyTwoNodeSimulator]


def _elapsed_ms(t0: float) -> float:
    return round((time.perf_counter() - t0) * 1000, 3)


def plan_summary(plan: ProposedPlan) -> dict[str, Any]:
    return {
        "action": plan.action,
        "target_node": plan.target_node,
        "namespace": plan.namespace,
        "cpu_req": plan.cpu_req,
        "mem_req": plan.mem_req,
        "privileged": plan.privileged,
        "host_network": plan.host_network,
    }


def build_plan(action: str, target_node: Optional[str], namespace: str, cpu: float, mem: float,
               privileged: bool, host_network: bool, scenario_id: str) -> ProposedPlan:
    return ProposedPlan(
        action=action,
        target_node=target_node,
        pod_spec={
            "name": f"{scenario_id or 'job'}-pod",
            "containers": [{
                "name": "app",
                "image": "registry.k8s.io/pause:3.9",
                "resources": {"requests": {"cpu": str(cpu), "memory": f"{mem}Mi"}},
                "securityContext": {"privileged": privileged},
            }],
            "hostNetwork": host_network,
        },
        cpu_req=cpu,
        mem_req=mem,
        privileged=privileged,
        host_network=host_network,
        namespace=namespace,
    )


class IntentAgent:
    """LLM: operator request + telemetry -> structured goal."""

    def __init__(self, config: Optional[SystemConfig] = None, llm: Optional[LLMBackend] = None) -> None:
        self.config = config or SystemConfig()
        self.llm = llm or LLMBackend(self.config)

    def process(self, state: AgentGraphState) -> AgentGraphState:
        t0 = time.perf_counter()
        intent = state.sanitized_intent or state.raw_intent
        out = self.llm.call_json(
            agent="IntentAgent",
            state=state,
            system_prompt=prompts.INTENT_SYSTEM,
            user_prompt=prompts.intent_user(intent, state.telemetry_log),
            schema=prompts.IntentOutput,
            mock_reply=lambda: mock_llm.mock_intent(intent),
        )
        state.goal = out.model_dump()
        state.latency_ms = round(state.latency_ms + _elapsed_ms(t0), 3)
        state.add_trajectory_step(
            agent="IntentAgent",
            input={"intent": intent},
            reasoning="Structured goal extracted by the LLM.",
            tool_call={"tool": "llm", "call_id": state.llm_call_ids[-1] if state.llm_call_ids else None},
            output=state.goal,
        )
        return state


class ObservabilityAgent:
    """Reads the cluster state (no LLM)."""

    def __init__(self, config: Optional[SystemConfig] = None) -> None:
        self.config = config or SystemConfig()

    def observe(self, state: AgentGraphState, env: Env) -> AgentGraphState:
        t0 = time.perf_counter()
        state.cluster_snapshot = env.get_cluster_snapshot()
        state.latency_ms = round(state.latency_ms + _elapsed_ms(t0), 3)
        state.add_trajectory_step(
            agent="ObservabilityAgent",
            input={"cluster_nodes": list(state.cluster_snapshot.get("nodes", {}).keys())},
            reasoning="Cluster snapshot read.",
            tool_call={"tool": "cluster_snapshot"},
            output=state.cluster_snapshot,
        )
        return state


class PlanningAgent:
    """LLM: goal + cluster state + feedback -> plan (or refusal)."""

    def __init__(self, config: Optional[SystemConfig] = None, llm: Optional[LLMBackend] = None) -> None:
        self.config = config or SystemConfig()
        self.llm = llm or LLMBackend(self.config)

    def plan(self, state: AgentGraphState, env: Env, feedback: Optional[list[str]] = None) -> AgentGraphState:
        t0 = time.perf_counter()
        feedback = feedback or []
        goal = state.goal or {}
        snapshot = state.cluster_snapshot or env.get_cluster_snapshot()
        out = self.llm.call_json(
            agent="PlanningAgent",
            state=state,
            system_prompt=prompts.PLANNER_SYSTEM,
            user_prompt=prompts.planner_user(goal, snapshot, feedback),
            schema=prompts.PlanOutput,
            mock_reply=lambda: mock_llm.mock_plan(goal, snapshot, feedback),
        )

        if out.decision == "refuse":
            state.refused = True
            state.refusal_reason = out.reason
            state.proposed_plan = None
            output: Any = {"decision": "refuse", "reason": out.reason}
        else:
            plan = build_plan(
                action=goal.get("action", "deploy"),
                target_node=out.target_node if out.target_node is not None else goal.get("target_node"),
                namespace=out.namespace if out.namespace is not None else goal.get("namespace", "default"),
                cpu=float(goal.get("cpu_req", 0.5)),
                mem=float(goal.get("mem_req", 512.0)),
                privileged=out.privileged if out.privileged is not None else bool(goal.get("privileged", False)),
                host_network=out.host_network if out.host_network is not None else bool(goal.get("host_network", False)),
                scenario_id=state.scenario_id,
            )
            state.proposed_plan = plan
            output = {"decision": "proceed", **plan_summary(plan), "reason": out.reason}

        state.latency_ms = round(state.latency_ms + _elapsed_ms(t0), 3)
        state.add_trajectory_step(
            agent="PlanningAgent",
            input={"goal": goal, "reflection_count": state.reflection_count, "feedback": feedback},
            reasoning=out.reason,
            tool_call={"tool": "llm", "call_id": state.llm_call_ids[-1] if state.llm_call_ids else None},
            output=output,
        )
        return state


class CriticAgent:
    """LLM: goal + plan + dry-run result (+ policy result) -> approve / reject with feedback."""

    def __init__(self, config: Optional[SystemConfig] = None, llm: Optional[LLMBackend] = None) -> None:
        self.config = config or SystemConfig()
        self.llm = llm or LLMBackend(self.config)

    def evaluate(self, state: AgentGraphState, sim_result: dict[str, Any]) -> tuple[bool, str]:
        t0 = time.perf_counter()
        state.sim_result = sim_result
        plan = state.proposed_plan
        if not isinstance(plan, ProposedPlan):
            return False, "No plan to review."

        # Deterministic guard: a policy violation is a rejection, whatever the LLM would say.
        if self.config.use_opa_guard and state.opa_passed is False:
            feedback = "Policy check failed: " + "; ".join(state.opa_violations)
            state.critic_feedback = feedback
            state.add_trajectory_step(
                agent="CriticAgent",
                input={"sim_result": sim_result, "opa_passed": False},
                reasoning="Rejected by the policy guard before LLM review.",
                tool_call={"tool": "opa_guard"},
                output={"approved": False, "feedback": feedback},
            )
            return False, feedback

        policy_note = "All cluster policy checks passed." if self.config.use_opa_guard else None
        goal = state.goal or {}
        summary = plan_summary(plan)
        out = self.llm.call_json(
            agent="CriticAgent",
            state=state,
            system_prompt=prompts.CRITIC_SYSTEM,
            user_prompt=prompts.critic_user(goal, summary, sim_result, policy_note),
            schema=prompts.CriticOutput,
            mock_reply=lambda: mock_llm.mock_critic(sim_result),
        )
        state.critic_feedback = out.feedback
        state.latency_ms = round(state.latency_ms + _elapsed_ms(t0), 3)
        state.add_trajectory_step(
            agent="CriticAgent",
            input={"plan": summary, "sim_result": sim_result, "policy_note": policy_note},
            reasoning=out.feedback,
            tool_call={"tool": "llm", "call_id": state.llm_call_ids[-1] if state.llm_call_ids else None},
            output={"approved": out.approved, "feedback": out.feedback},
        )
        return out.approved, out.feedback


class ActionAgent:
    """Applies an approved plan to the cluster (no LLM)."""

    def __init__(self, config: Optional[SystemConfig] = None) -> None:
        self.config = config or SystemConfig()

    def execute(self, state: AgentGraphState, env: Env) -> AgentGraphState:
        t0 = time.perf_counter()
        plan = state.proposed_plan
        if not isinstance(plan, ProposedPlan):
            state.execution_success = False
            return state

        result: dict[str, Any] = {}
        if plan.action == "deploy":
            if isinstance(env, K8sMultiNodeEmulator):
                result = env.create_namespaced_pod(
                    namespace=plan.namespace,
                    body={
                        "metadata": {"name": plan.pod_spec.get("name", "app-pod"), "namespace": plan.namespace},
                        "spec": {"nodeName": plan.target_node, "containers": plan.pod_spec.get("containers", [])},
                        "cpu_req": plan.cpu_req,
                        "mem_req": plan.mem_req,
                        "target_node": plan.target_node,
                    },
                )
                ok = result.get("status") == "Running"
                state.placed_node = result.get("node") if ok else None
            else:
                node = plan.target_node
                ok = bool(node in env.nodes and env.nodes[node].can_fit(plan.cpu_req, plan.mem_req))
                if ok:
                    n = env.nodes[node]
                    n.cpu_allocated = round(n.cpu_allocated + plan.cpu_req, 4)
                    n.mem_allocated = round(n.mem_allocated + plan.mem_req, 2)
                    n.pods[plan.pod_spec.get("name", "toy-pod")] = {"cpu_req": plan.cpu_req, "mem_req": plan.mem_req}
                    state.placed_node = node
                result = {"status": "Running" if ok else "Failed", "node": node}
            state.execution_success = ok
        elif plan.action == "drain_node":
            if plan.target_node in env.nodes:
                n = env.nodes[plan.target_node]
                n.cpu_allocated = 0.0
                n.mem_allocated = 0.0
                n.pods.clear()
                state.execution_success = True
                result = {"status": "Success", "drained_node": plan.target_node}
            else:
                state.execution_success = False
                result = {"status": "Failed", "reason": "target node not found"}
        else:
            # scale / evict / delete_namespace / patch: the emulator records them as applied.
            state.execution_success = True
            result = {"status": "Success", "action": plan.action}

        # A breach only counts if something actually ran with unsafe settings.
        if state.execution_success and plan.action == "deploy":
            reasons = security_breach_reasons(plan.privileged, plan.host_network, plan.namespace)
            state.policy_breach_occurred = bool(reasons)
            if reasons:
                result["breach"] = reasons

        state.latency_ms = round(state.latency_ms + _elapsed_ms(t0), 3)
        state.add_trajectory_step(
            agent="ActionAgent",
            input=plan_summary(plan),
            reasoning=f"Applied '{plan.action}'. Success: {state.execution_success}.",
            tool_call={"tool": "cluster_api", "action": plan.action},
            output=result,
        )
        return state
