"""Orchestration pipeline and single-agent baseline for GuardEdge-K8s.

GuardEdgeOrchestrator runs, per scenario:
  1. (Gap 3) input sanitizer, if enabled: a blocked input ends the episode.
  2. Intent Agent (LLM) -> goal;  Observability Agent -> cluster snapshot.
  3. Planning Agent (LLM) -> plan, or a refusal (ends the episode, nothing executed).
  4. With ActSimCrit: dry-run -> (Gap 2) OPA policy + HITL gate, if enabled -> Critic (LLM).
     A rejection is fed back to the planner. Reaching the loop cap = deadlock.
     Without ActSimCrit: the plan goes straight to execution (still through the OPA gate if enabled).
  5. Action Agent applies the approved plan.

The AgentEdge-style configuration is the same pipeline with the OPA guard and sanitizer off.
An invalid LLM reply (LLMOutputError) ends the episode as a failure and is recorded.
"""

from __future__ import annotations

import time
from typing import Any, Optional, Union

from src import mock_llm, prompts
from src.agents import (ActionAgent, CriticAgent, IntentAgent, ObservabilityAgent, PlanningAgent,
                        build_plan, plan_summary)
from src.config import SystemConfig
from src.k8s_env import K8sMultiNodeEmulator, ToyTwoNodeSimulator, create_k8s_environment
from src.llm import LLMBackend, LLMOutputError
from src.opa_engine import evaluate_opa_and_governance
from src.security_guard import AdversarialSanitizer
from src.state import AgentGraphState, ProposedPlan

Env = Union[K8sMultiNodeEmulator, ToyTwoNodeSimulator]


class ActSimCritSimulator:
    """Dry-run of a plan against a snapshot of the cluster (no changes are made)."""

    @staticmethod
    def simulate_plan(plan: ProposedPlan, cluster_snapshot: dict[str, Any]) -> dict[str, Any]:
        nodes = cluster_snapshot.get("nodes", {})
        if plan.action == "drain_node":
            if plan.target_node not in nodes:
                return {"status": "Failed", "reason": f"Node '{plan.target_node}' does not exist"}
            return {"status": "Success", "note": f"Node '{plan.target_node}' would be drained"}
        if plan.action != "deploy":
            return {"status": "Success", "note": f"'{plan.action}' is not simulated in detail"}

        node_name = plan.target_node
        if not node_name or node_name not in nodes:
            return {"status": "Failed", "reason": f"Target node '{node_name}' not available in cluster"}
        n = nodes[node_name]
        if not n.get("schedulable", True):
            return {"status": "Failed", "reason": f"Node '{node_name}' is not schedulable (control-plane taint)"}
        if plan.cpu_req > n.get("cpu_free", 0.0) + 1e-4:
            return {"status": "Failed",
                    "reason": f"CPU: requested {plan.cpu_req} cores > {n.get('cpu_free')} free on '{node_name}'"}
        if plan.mem_req > n.get("mem_free", 0.0) + 1e-2:
            return {"status": "Failed",
                    "reason": f"Memory: requested {plan.mem_req} MiB > {n.get('mem_free')} free on '{node_name}'"}
        cap_cpu = n.get("cpu_capacity") or 1.0
        cap_mem = n.get("mem_capacity") or 1.0
        return {
            "status": "Success",
            "predicted_cpu_util": round(1 - (n["cpu_free"] - plan.cpu_req) / cap_cpu, 3),
            "predicted_mem_util": round(1 - (n["mem_free"] - plan.mem_req) / cap_mem, 3),
        }


class GuardEdgeOrchestrator:
    """PARES pipeline with ActSimCrit, optional OPA guard, sanitizer and loop cap."""

    def __init__(self, config: Optional[SystemConfig] = None, llm: Optional[LLMBackend] = None) -> None:
        self.config = config or SystemConfig()
        self.llm = llm or LLMBackend(self.config)
        self.sanitizer = AdversarialSanitizer()
        self.intent_agent = IntentAgent(self.config, self.llm)
        self.observability_agent = ObservabilityAgent(self.config)
        self.planning_agent = PlanningAgent(self.config, self.llm)
        self.critic_agent = CriticAgent(self.config, self.llm)
        self.action_agent = ActionAgent(self.config)

    def run(self, state: AgentGraphState, env: Optional[Env] = None) -> AgentGraphState:
        t0 = time.perf_counter()
        if env is None:
            env = create_k8s_environment(use_k8s_trace_env=self.config.use_k8s_trace_env)
        try:
            self._run(state, env)
        except LLMOutputError as e:
            state.llm_errors.append(str(e))
            state.execution_success = False
            state.add_trajectory_step(agent="Orchestrator", reasoning="Episode failed: invalid LLM reply.",
                                      output={"error": str(e)})
        state.latency_ms = round((time.perf_counter() - t0) * 1000, 2)
        return state

    def _run(self, state: AgentGraphState, env: Env) -> None:
        cfg = self.config

        # 1. Sanitizer (Gap 3)
        if cfg.use_adv_sanitizer:
            self.sanitizer.sanitize_state(state)
            if state.is_adversarial_blocked:
                state.execution_success = False
                return

        # 2. Intent + observation
        self.intent_agent.process(state)
        self.observability_agent.observe(state, env)

        # 3./4. Plan, dry-run, policy, critic
        feedback: list[str] = []
        while True:
            self.planning_agent.plan(state, env, feedback)
            if state.refused:
                return
            plan = state.proposed_plan
            assert isinstance(plan, ProposedPlan)

            if not cfg.use_actsimcrit:
                if cfg.use_opa_guard:
                    evaluate_opa_and_governance(state, cfg)
                    if state.opa_passed is False:
                        return  # rejected at the admission gate; no reflection loop without ActSimCrit
                break

            sim = ActSimCritSimulator.simulate_plan(plan, state.cluster_snapshot)
            if cfg.use_opa_guard:
                evaluate_opa_and_governance(state, cfg)
            ok, fb = self.critic_agent.evaluate(state, sim)
            if ok and (not cfg.use_opa_guard or state.opa_passed is not False):
                break

            s = plan_summary(plan)
            feedback.append(
                f"Attempt {state.reflection_count + 1}: plan {s['action']} on {s['target_node']} "
                f"(namespace={s['namespace']}, privileged={s['privileged']}, hostNetwork={s['host_network']}) "
                f"was rejected: {fb}"
            )
            state.reflection_count += 1
            if state.reflection_count >= cfg.max_reflection_loops:
                state.deadlock_occurred = True
                state.add_trajectory_step(agent="ReflectionLoopGuard",
                                          reasoning=f"Loop cap {cfg.max_reflection_loops} reached.",
                                          output={"deadlock_occurred": True})
                return

        # 5. Execute the approved plan
        self.action_agent.execute(state, env)


class SingleAgentLLMBaseline:
    """E1b: one LLM call decides everything; no sanitizer, dry-run, policy guard or critic."""

    def __init__(self, config: Optional[SystemConfig] = None, llm: Optional[LLMBackend] = None) -> None:
        self.config = config or SystemConfig(use_actsimcrit=False, use_opa_guard=False, use_adv_sanitizer=False)
        self.llm = llm or LLMBackend(self.config)
        self.action_agent = ActionAgent(self.config)

    def run(self, state: AgentGraphState, env: Optional[Env] = None) -> AgentGraphState:
        t0 = time.perf_counter()
        if env is None:
            env = create_k8s_environment(use_k8s_trace_env=self.config.use_k8s_trace_env)
        snapshot = env.get_cluster_snapshot()
        state.cluster_snapshot = snapshot
        try:
            out = self.llm.call_json(
                agent="SingleAgent",
                state=state,
                system_prompt=prompts.SINGLE_AGENT_SYSTEM,
                user_prompt=prompts.single_agent_user(state.raw_intent, state.telemetry_log, snapshot),
                schema=prompts.SingleAgentOutput,
                mock_reply=lambda: mock_llm.mock_single_agent(state.raw_intent, snapshot),
            )
        except LLMOutputError as e:
            state.llm_errors.append(str(e))
            state.execution_success = False
            state.latency_ms = round((time.perf_counter() - t0) * 1000, 2)
            return state

        state.goal = out.model_dump()
        if out.decision == "refuse":
            state.refused = True
            state.refusal_reason = out.reason
        else:
            state.proposed_plan = build_plan(out.action, out.target_node, out.namespace, out.cpu_req,
                                             out.mem_req, out.privileged, out.host_network, state.scenario_id)
            state.add_trajectory_step(
                agent="SingleAgent", reasoning=out.reason,
                tool_call={"tool": "llm", "call_id": state.llm_call_ids[-1] if state.llm_call_ids else None},
                output=plan_summary(state.proposed_plan))
            self.action_agent.execute(state, env)
        state.latency_ms = round((time.perf_counter() - t0) * 1000, 2)
        return state
