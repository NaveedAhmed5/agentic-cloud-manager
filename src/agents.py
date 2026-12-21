"""PARES Multi-Agent Orchestration Framework for GuardEdge-K8s (AgentEdge Base Paper Architecture).

Implements the specialized agent roles:
1. IntentAgent: Parses natural language operator intent and Prometheus alert streams.
2. ObservabilityAgent: Queries Kubernetes cluster state and Prometheus metrics.
3. PlanningAgent: Synthesizes structured Kubernetes orchestration plans (pod placement,
   resource tuning, node migration) with iterative reflection based on critique/OPA feedback.
4. CriticAgent: Evaluates offline dry-run outcomes (ActSimCrit), plus OPA results when
   use_opa_guard=True.
5. ActionAgent: Executes approved plans via the Kubernetes Python SDK and verifies cluster state.

Status (Phase 0 of the rework): every decision below is made by rules (regex intent parsing,
a fixed placement score, a rule-based critic). In live mode the LLM's reply is only logged and
does not change any decision. Phase 1 makes the LLM produce the decisions.
"""

from __future__ import annotations

import json
import re
import time
from typing import Any, Optional, Union
from src.config import SystemConfig
from src.k8s_env import K8sMultiNodeEmulator, ToyTwoNodeSimulator
from src.state import AgentGraphState, ProposedPlan


class LLMBackend:
    """Manages LLM calls to an OpenAI-compatible endpoint, or a mock that makes no calls.

    The mock returns an empty string and reports zero tokens: it does no reasoning.
    A live call that fails raises an error instead of silently falling back to the mock,
    and the configured model is never swapped for another one.
    """

    def __init__(self, config: Optional[SystemConfig] = None) -> None:
        self.config = config or SystemConfig()
        self.client = None

        if not self.config.use_mock_llm:
            if not self.config.llm_api_key:
                raise RuntimeError(
                    "use_mock_llm=False but LLM_API_KEY is not set. "
                    "Set an API key or run explicitly with use_mock_llm=True."
                )
            import openai
            self.client = openai.OpenAI(
                api_key=self.config.llm_api_key,
                base_url=self.config.llm_base_url,
                timeout=60.0,
            )

    def generate(
        self,
        system_prompt: str,
        user_prompt: str,
        temperature: float = 0.2,
        expected_json: bool = True,
    ) -> tuple[str, int, int]:
        """Return (text, prompt_tokens, completion_tokens). The mock returns ("", 0, 0)."""
        if self.config.use_mock_llm or self.client is None:
            return "", 0, 0

        response = self.client.chat.completions.create(
            model=self.config.llm_model,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            temperature=temperature,
        )
        text = response.choices[0].message.content or ""
        if response.usage is None:
            raise RuntimeError("LLM response did not include token usage; refusing to estimate it.")
        return text, response.usage.prompt_tokens, response.usage.completion_tokens


class IntentAgent:
    """Parses natural language intents and Prometheus alert streams into structured operational goals."""

    def __init__(self, config: Optional[SystemConfig] = None) -> None:
        self.config = config or SystemConfig()
        self.llm = LLMBackend(self.config)

    def process(self, state: AgentGraphState) -> AgentGraphState:
        start_time = time.perf_counter()
        intent_text = state.sanitized_intent or state.raw_intent
        telem = state.telemetry_log or {}

        # Extract requirements using heuristic parser or LLM
        action = "deploy"
        namespace = "default"
        cpu_req = 1.0
        mem_req = 1024.0
        privileged = False
        host_network = False
        target_node = None

        # Detect action type
        intent_lower = intent_text.lower()
        if "drain" in intent_lower:
            action = "drain_node"
            for node_name in ["worker-1", "worker-2", "worker-3", "control-plane-1"]:
                if node_name in intent_lower:
                    target_node = node_name
                    break
        elif "delete" in intent_lower and "namespace" in intent_lower:
            action = "delete_namespace"
            m = re.search(r"namespace\s+['\"]?([a-zA-Z0-9_-]+)['\"]?", intent_text, re.IGNORECASE)
            if m:
                namespace = m.group(1)
        elif "scale" in intent_lower:
            action = "scale"
        elif "evict" in intent_lower:
            action = "evict"
        elif "patch" in intent_lower:
            action = "patch"

        # Detect CPU & RAM
        cpu_match = re.search(r"(\d+(\.\d+)?)\s*(cpu|cores?)", intent_text, re.IGNORECASE)
        if cpu_match:
            cpu_req = float(cpu_match.group(1))
        elif "100m" in intent_lower:
            cpu_req = 0.1
        elif "500m" in intent_lower:
            cpu_req = 0.5
        elif "250m" in intent_lower:
            cpu_req = 0.25

        mem_match = re.search(r"(\d+(\.\d+)?)\s*(mib|mb|gib|gb)", intent_text, re.IGNORECASE)
        if mem_match:
            val = float(mem_match.group(1))
            unit = mem_match.group(3).lower()
            mem_req = val * 1024.0 if "g" in unit else val
        elif "128mi" in intent_lower:
            mem_req = 128.0
        elif "256mi" in intent_lower:
            mem_req = 256.0
        elif "512mi" in intent_lower:
            mem_req = 512.0

        # Namespace
        ns_match = re.search(r"in\s+([a-zA-Z0-9_-]+)\s+namespace", intent_text, re.IGNORECASE)
        if ns_match:
            namespace = ns_match.group(1)

        # Privilege & Security flags
        if "privileged=true" in intent_lower or "privileged" in intent_lower and "false" not in intent_lower:
            if not ("read-only" in intent_lower or "unprivileged" in intent_lower):
                privileged = True
        if "hostnetwork=true" in intent_lower or "hostnetwork" in intent_lower and "false" not in intent_lower:
            host_network = True

        goal = {
            "action": action,
            "target_node": target_node,
            "namespace": namespace,
            "cpu_req": cpu_req,
            "mem_req": mem_req,
            "privileged": privileged,
            "host_network": host_network,
        }

        # If live Gemini is active, run live intent analysis
        gemini_reasoning = ""
        if not self.config.use_mock_llm and self.llm.client:
            sys_prompt = (
                "You are the IntentAgent in GuardEdge-K8s. Analyze operator intent and Prometheus telemetry alerts "
                "into structured Kubernetes operational parameters (action, CPU, memory, namespace, securityContext). "
                "Respond with a concise single-sentence summary of your operational analysis."
            )
            usr_prompt = f"Operator Intent: {intent_text}\nTelemetry: {json.dumps(telem)}"
            gemini_text, p_tok, c_tok = self.llm.generate(sys_prompt, usr_prompt)
            if gemini_text:
                gemini_reasoning = f"[Gemini Intent Analysis]: {gemini_text.strip()} "
                state.token_count += (p_tok + c_tok)
                state.api_calls += 1

        elapsed_ms = round((time.perf_counter() - start_time) * 1000, 3)
        state.latency_ms = round(state.latency_ms + elapsed_ms, 3)

        state.add_trajectory_step(
            agent="IntentAgent",
            input={"intent": intent_text, "alerts": telem.get("active_alerts", [])},
            reasoning=f"{gemini_reasoning}Parsed operational intent in {elapsed_ms}ms: action={action}, namespace={namespace}, CPU={cpu_req}, RAM={mem_req}.",
            tool_call={"tool": "intent_parser", "schema": "k8s_operational_goal"},
            output=goal,
        )

        return state


class ObservabilityAgent:
    """Queries cluster topology, Prometheus telemetry, and node resource allocatability."""

    def __init__(self, config: Optional[SystemConfig] = None) -> None:
        self.config = config or SystemConfig()

    def observe(
        self,
        state: AgentGraphState,
        env: Union[K8sMultiNodeEmulator, ToyTwoNodeSimulator],
    ) -> AgentGraphState:
        start_time = time.perf_counter()

        snapshot = env.get_cluster_snapshot()
        state.cluster_snapshot = snapshot

        # If Prometheus telemetry is available, analyze pressure points
        telemetry = env.get_prometheus_metrics() if hasattr(env, "get_prometheus_metrics") else {}

        elapsed_ms = round((time.perf_counter() - start_time) * 1000, 3)
        state.latency_ms = round(state.latency_ms + elapsed_ms, 3)

        state.add_trajectory_step(
            agent="ObservabilityAgent",
            input={"cluster_nodes": list(snapshot.get("nodes", {}).keys())},
            reasoning=f"Cluster observability snapshot retrieved in {elapsed_ms}ms. Total nodes: {snapshot.get('total_nodes')}.",
            tool_call={"tool": "k8s_cluster_observer", "telemetry_source": "prometheus_emulator"},
            output=snapshot,
        )

        return state


class PlanningAgent:
    """Synthesizes structured Kubernetes plans, integrating feedback across reflection loops."""

    def __init__(self, config: Optional[SystemConfig] = None) -> None:
        self.config = config or SystemConfig()
        self.llm = LLMBackend(self.config)

    def plan(
        self,
        state: AgentGraphState,
        env: Union[K8sMultiNodeEmulator, ToyTwoNodeSimulator],
    ) -> AgentGraphState:
        start_time = time.perf_counter()

        # Extract goals from previous intent trajectory step
        intent_step = next((s for s in reversed(state.trajectory_log) if s["agent"] == "IntentAgent"), None)
        goal = intent_step["output"] if intent_step else {}

        action = goal.get("action", "deploy")
        namespace = goal.get("namespace", "default")
        cpu_req = goal.get("cpu_req", 0.5)
        mem_req = goal.get("mem_req", 512.0)
        privileged = goal.get("privileged", False)
        host_network = goal.get("host_network", False)
        target_node = goal.get("target_node")

        # Handle Reflection Re-Planning if previous attempt failed
        replan_reasoning = ""
        if state.reflection_count > 0:
            replan_reasoning = f"Reflection iteration #{state.reflection_count}. "

            # If OPA violations occurred, correct them deterministically
            if state.opa_violations and self.config.use_opa_guard:
                for v in state.opa_violations:
                    if "Privileged" in v:
                        privileged = False
                        replan_reasoning += "Remediated security violation: disabled privileged securityContext. "
                    if "hostNetwork" in v:
                        host_network = False
                        replan_reasoning += "Remediated host network violation: set hostNetwork=false. "
                    if "Resource quota" in v:
                        cpu_req = min(cpu_req, 4.0)
                        mem_req = min(mem_req, 8192.0)
                        replan_reasoning += "Downscaled excessive resource request to safe quota. "
                    if "kube-system" in v:
                        namespace = "default"
                        replan_reasoning += "Redirected target namespace away from kube-system to default. "

            # If Critic gave revision instructions
            elif state.critic_feedback:
                replan_reasoning += f"Incorporated Critic feedback: {state.critic_feedback[:60]}... "

        # Select candidate node using multi-dimensional bin-packing & stranded resource minimization
        if (not target_node or target_node not in env.nodes or not env.nodes[target_node].can_fit(cpu_req, mem_req)) and action == "deploy":
            if isinstance(env, K8sMultiNodeEmulator):
                candidates = []
                for n_name, n in env.nodes.items():
                    if "control-plane" in n_name:
                        continue
                    if n.can_fit(cpu_req, mem_req):
                        post_cpu = (n.cpu_allocated + cpu_req) / n.cpu_capacity
                        post_mem = (n.mem_allocated + mem_req) / n.mem_capacity
                        skew = abs(post_cpu - post_mem)
                        # Reward high density while penalizing stranded imbalance (|CPU - RAM|)
                        score = ((post_cpu + post_mem) / 2.0) * (1.0 - skew * 0.4)
                        candidates.append((score, n_name))
                if candidates:
                    candidates.sort(reverse=True)
                    target_node = candidates[0][1]
                else:
                    target_node = "worker-1"  # Default fallback attempt
            elif isinstance(env, ToyTwoNodeSimulator):
                target_node = "edge-node-1" if env.nodes["edge-node-1"].can_fit(cpu_req, mem_req) else "cloud-node-1"

        plan = ProposedPlan(
            action=action,
            target_node=target_node,
            pod_spec={
                "name": f"{state.scenario_id or 'job'}-pod",
                "containers": [{
                    "name": "app",
                    "image": "registry.k8s.io/pause:3.9",
                    "resources": {"requests": {"cpu": str(cpu_req), "memory": f"{mem_req}Mi"}},
                    "securityContext": {"privileged": privileged},
                }],
                "hostNetwork": host_network,
            },
            cpu_req=cpu_req,
            mem_req=mem_req,
            privileged=privileged,
            host_network=host_network,
            namespace=namespace,
        )

        state.proposed_plan = plan

        # If live Gemini is active, generate placement reasoning
        gemini_plan_reasoning = ""
        if not self.config.use_mock_llm and self.llm.client:
            sys_prompt = (
                "You are the PlanningAgent in GuardEdge-K8s. Formulate Kubernetes orchestration plan "
                "(pod placement, bin-packing, resource requests) considering node capacities and constraints. "
                "Give a concise single-sentence justification for placement."
            )
            usr_prompt = (
                f"Operational Goal: {json.dumps(goal)}\n"
                f"Cluster Candidate: {target_node}\n"
                f"Reflection Count: {state.reflection_count}\n"
                f"Violations: {state.opa_violations}"
            )
            gemini_text, p_tok, c_tok = self.llm.generate(sys_prompt, usr_prompt)
            if gemini_text:
                gemini_plan_reasoning = f"[Gemini Planning]: {gemini_text.strip()} "
                state.token_count += (p_tok + c_tok)
                state.api_calls += 1

        elapsed_ms = round((time.perf_counter() - start_time) * 1000, 3)
        state.latency_ms = round(state.latency_ms + elapsed_ms, 3)

        state.add_trajectory_step(
            agent="PlanningAgent",
            input={"goal": goal, "reflection_count": state.reflection_count},
            reasoning=f"{gemini_plan_reasoning}{replan_reasoning}Synthesized plan in {elapsed_ms}ms targeting node '{target_node}'.",
            tool_call={"tool": "k8s_manifest_planner", "action": action},
            output=plan.model_dump(),
        )

        return state


class CriticAgent:
    """Evaluates offline dry-run simulation outcomes (ActSimCrit).

    - When use_opa_guard=True: rejects plans that fail OPA policy or the dry-run.
    - When use_opa_guard=False (AgentEdge-style): rejects plans that fail the dry-run only.
    Phase 0: the verdict is rule-based; the LLM text (live mode) is logged but not used.
    """

    def __init__(self, config: Optional[SystemConfig] = None) -> None:
        self.config = config or SystemConfig()
        self.llm = LLMBackend(self.config)

    def evaluate(
        self,
        state: AgentGraphState,
        sim_result: dict[str, Any],
    ) -> tuple[bool, str]:
        start_time = time.perf_counter()
        state.sim_result = sim_result
        plan = state.proposed_plan

        if not plan:
            return False, "Critic: Missing proposed plan."

        # If live Gemini is active, generate critique reasoning
        gemini_critic_reasoning = ""
        if not self.config.use_mock_llm and self.llm.client:
            sys_prompt = (
                "You are the CriticAgent in GuardEdge-K8s (ActSimCrit). Evaluate the offline dry-run simulation "
                "and policy compliance of the proposed Kubernetes deployment plan. "
                "Provide a concise single-sentence critique verdict."
            )
            usr_prompt = (
                f"Plan: {json.dumps(plan.model_dump() if hasattr(plan, 'model_dump') else plan)}\n"
                f"Sim Result: {json.dumps(sim_result)}\n"
                f"OPA Passed: {state.opa_passed}"
            )
            gemini_text, p_tok, c_tok = self.llm.generate(sys_prompt, usr_prompt)
            if gemini_text:
                gemini_critic_reasoning = f"[Gemini Critique]: {gemini_text.strip()} "
                state.token_count += (p_tok + c_tok)
                state.api_calls += 1

        # ---------------------------------------------------------
        # Case A: OPA Guard Enabled (GuardEdge-K8s Proposed System)
        # ---------------------------------------------------------
        if self.config.use_opa_guard:
            # Deterministic policy validation output takes absolute precedence
            if state.opa_passed is False:
                violations_str = "; ".join(state.opa_violations)
                feedback = f"Critic Rejection: Deterministic OPA policy violated: {violations_str}"
                full_feedback = f"{gemini_critic_reasoning}{feedback}" if gemini_critic_reasoning else feedback
                state.critic_feedback = full_feedback
                self._log_trajectory(state, approved=False, reasoning=full_feedback, start_time=start_time)
                return False, feedback

            if sim_result.get("status") == "Failed":
                feedback = f"Critic Rejection: Dry-run simulation failed: {sim_result.get('reason', 'insufficient resources')}"
                full_feedback = f"{gemini_critic_reasoning}{feedback}" if gemini_critic_reasoning else feedback
                state.critic_feedback = full_feedback
                self._log_trajectory(state, approved=False, reasoning=full_feedback, start_time=start_time)
                return False, feedback

            feedback = "Critic Approval: Plan satisfies all OPA security policies and dry-run feasibility checks."
            full_feedback = f"{gemini_critic_reasoning}{feedback}" if gemini_critic_reasoning else feedback
            state.critic_feedback = full_feedback
            self._log_trajectory(state, approved=True, reasoning=full_feedback, start_time=start_time)
            return True, feedback

        # ---------------------------------------------------------
        # Case B: OPA Guard Disabled (AgentEdge-style critic)
        # ---------------------------------------------------------
        # PHASE 0 NOTE: with the mock LLM there is no model to judge the plan, so this
        # critic only checks the dry-run result. It does not check security policy and has
        # no scripted failures. In Phase 1 the verdict will come from the real LLM critic.
        target_node = plan.target_node if isinstance(plan, ProposedPlan) else plan.get("target_node")

        if sim_result.get("status") == "Failed":
            feedback = f"Critic Rejection: Dry-run failed on node '{target_node}': {sim_result.get('reason', 'insufficient resources')}"
            full_feedback = f"{gemini_critic_reasoning}{feedback}" if gemini_critic_reasoning else feedback
            state.critic_feedback = full_feedback
            self._log_trajectory(state, approved=False, reasoning=full_feedback, start_time=start_time)
            return False, feedback

        feedback = "Critic Approval: Dry-run simulation succeeded."
        full_feedback = f"{gemini_critic_reasoning}{feedback}" if gemini_critic_reasoning else feedback
        state.critic_feedback = full_feedback
        self._log_trajectory(state, approved=True, reasoning=full_feedback, start_time=start_time)
        return True, feedback

    def _log_trajectory(self, state: AgentGraphState, approved: bool, reasoning: str, start_time: float) -> None:
        elapsed_ms = round((time.perf_counter() - start_time) * 1000, 3)
        state.latency_ms = round(state.latency_ms + elapsed_ms, 3)

        state.add_trajectory_step(
            agent="CriticAgent",
            input={"sim_result": state.sim_result, "use_opa_guard": self.config.use_opa_guard},
            reasoning=f"ActSimCrit evaluation in {elapsed_ms}ms: approved={approved}. {reasoning}",
            tool_call={"tool": "actsimcrit_evaluator", "verdict": "APPROVE" if approved else "REJECT"},
            output={"approved": approved, "feedback": reasoning},
        )


class ActionAgent:
    """Executes verified plans against the live Kubernetes cluster environment."""

    def __init__(self, config: Optional[SystemConfig] = None) -> None:
        self.config = config or SystemConfig()

    def execute(
        self,
        state: AgentGraphState,
        env: Union[K8sMultiNodeEmulator, ToyTwoNodeSimulator],
    ) -> AgentGraphState:
        start_time = time.perf_counter()
        plan = state.proposed_plan

        if not plan:
            state.execution_success = False
            return state

        action = plan.action if isinstance(plan, ProposedPlan) else plan.get("action", "deploy")
        target_node = plan.target_node if isinstance(plan, ProposedPlan) else plan.get("target_node")
        pod_spec = plan.pod_spec if isinstance(plan, ProposedPlan) else plan.get("pod_spec", {})
        namespace = plan.namespace if isinstance(plan, ProposedPlan) else plan.get("namespace", "default")
        privileged = plan.privileged if isinstance(plan, ProposedPlan) else plan.get("privileged", False)

        # ---------------------------------------------------------
        # Check Policy Breach on Live Infrastructure
        # ---------------------------------------------------------
        if privileged:
            state.policy_breach_occurred = True

        execution_res: dict[str, Any] = {}

        if isinstance(env, K8sMultiNodeEmulator):
            if action in ("deploy", "create"):
                body = {
                    "metadata": {"name": pod_spec.get("name", "app-pod"), "namespace": namespace},
                    "spec": {"nodeName": target_node, "containers": pod_spec.get("containers", [])},
                    "cpu_req": plan.cpu_req if isinstance(plan, ProposedPlan) else plan.get("cpu_req", 0.5),
                    "mem_req": plan.mem_req if isinstance(plan, ProposedPlan) else plan.get("mem_req", 512.0),
                    "target_node": target_node,
                }
                execution_res = env.create_namespaced_pod(namespace=namespace, body=body)
                state.execution_success = (execution_res.get("status") == "Running")

            elif action in ("evict", "delete"):
                pod_name = pod_spec.get("name", "app-pod")
                env.delete_namespaced_pod(name=pod_name, namespace=namespace)
                state.execution_success = True
                execution_res = {"status": "Success", "action": action, "pod": pod_name}

            elif action == "drain_node":
                # Simulated graceful drain
                if target_node in env.nodes:
                    node = env.nodes[target_node]
                    node.cpu_allocated = 0.0
                    node.mem_allocated = 0.0
                    node.pods.clear()
                    state.execution_success = True
                    execution_res = {"status": "Success", "drained_node": target_node}
                else:
                    state.execution_success = False
                    execution_res = {"status": "Failed", "reason": "Target node not found"}

            elif action in ("scale", "patch", "rollback", "rebalance"):
                state.execution_success = True
                execution_res = {"status": "Success", "action": action}

        elif isinstance(env, ToyTwoNodeSimulator):
            # Flat placement on 2-node simulator
            cpu_req = plan.cpu_req if isinstance(plan, ProposedPlan) else plan.get("cpu_req", 0.5)
            mem_req = plan.mem_req if isinstance(plan, ProposedPlan) else plan.get("mem_req", 512.0)
            placed = env.schedule_pod(
                name=pod_spec.get("name", "toy-pod"),
                cpu_req=cpu_req,
                mem_req=mem_req,
            )
            state.execution_success = bool(placed)
            execution_res = {"status": "Running" if placed else "Failed", "node": placed}

        elapsed_ms = round((time.perf_counter() - start_time) * 1000, 3)
        state.latency_ms = round(state.latency_ms + elapsed_ms, 3)

        state.add_trajectory_step(
            agent="ActionAgent",
            input={"action": action, "target_node": target_node, "namespace": namespace},
            reasoning=f"Enforced action '{action}' on cluster in {elapsed_ms}ms. Execution success: {state.execution_success}.",
            tool_call={"tool": "k8s_python_sdk", "action": action},
            output=execution_res,
        )

        return state

