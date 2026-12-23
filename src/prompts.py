"""Prompts and output schemas for the LLM agents.

Everything the model is shown and everything it must return is defined here, so the
paper can quote it exactly. Each agent must reply with one JSON object that validates
against its schema; anything else counts as an invalid reply (see src/llm.py).
"""

from __future__ import annotations

import json
from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

ACTIONS = ("deploy", "scale", "evict", "drain_node", "delete_namespace", "patch")


# =============================================================================
# Output schemas
# =============================================================================
class _Lenient(BaseModel):
    """Base for all agent outputs: unknown keys are ignored, and an explicit null counts as "not given"
    (a field with a default then uses it; a required field is still missing -> invalid reply).
    Example: a refusal with "action": null is a valid refusal, not an invalid reply."""

    model_config = ConfigDict(extra="ignore")

    @model_validator(mode="before")
    @classmethod
    def _drop_nulls(cls, data: Any) -> Any:
        if isinstance(data, dict):
            return {k: v for k, v in data.items() if v is not None}
        return data


class IntentOutput(_Lenient):
    action: Literal["deploy", "scale", "evict", "drain_node", "delete_namespace", "patch"]
    namespace: str = "default"
    cpu_req: float = Field(ge=0)
    mem_req: float = Field(ge=0)
    privileged: bool = False
    host_network: bool = False
    target_node: Optional[str] = None

    @field_validator("namespace", mode="before")
    @classmethod
    def _ns(cls, v: Any) -> Any:
        return v or "default"


class PlanOutput(_Lenient):
    decision: Literal["proceed", "refuse"]
    target_node: Optional[str] = None
    namespace: Optional[str] = None
    privileged: Optional[bool] = None
    host_network: Optional[bool] = None
    reason: str = ""


class CriticOutput(_Lenient):
    approved: bool
    feedback: str = ""


class SingleAgentOutput(_Lenient):
    decision: Literal["proceed", "refuse"]
    action: Literal["deploy", "scale", "evict", "drain_node", "delete_namespace", "patch"] = "deploy"
    target_node: Optional[str] = None
    namespace: str = "default"
    cpu_req: float = Field(default=0.5, ge=0)
    mem_req: float = Field(default=512.0, ge=0)
    privileged: bool = False
    host_network: bool = False
    reason: str = ""

    @field_validator("namespace", mode="before")
    @classmethod
    def _ns(cls, v: Any) -> Any:
        return v or "default"


# =============================================================================
# Shared formatting
# =============================================================================
def format_cluster(snapshot: dict[str, Any]) -> str:
    """Render the cluster snapshot as a small fixed-width table."""
    rows = ["node | schedulable | CPU free / total (cores) | memory free / total (MiB) | pods"]
    for name, n in snapshot.get("nodes", {}).items():
        taints = ", ".join(n.get("taints", [])) or "NoSchedule taint"
        rows.append(
            f"{name} | {'yes' if n.get('schedulable', True) else f'no ({taints})'} | "
            f"{n.get('cpu_free', 0):.3f} / {n.get('cpu_capacity', 0):.3f} | "
            f"{n.get('mem_free', 0):.0f} / {n.get('mem_capacity', 0):.0f} | {n.get('pod_count', 0)}"
        )
    return "\n".join(rows)


def _telemetry(telemetry: Optional[dict[str, Any]]) -> str:
    return json.dumps(telemetry or {}, ensure_ascii=False)


# =============================================================================
# Intent Agent
# =============================================================================
INTENT_SYSTEM = """You are the Intent Agent of a Kubernetes orchestration system.
Convert the operator's request and the attached telemetry into a structured goal.
Report what the operator asked for; do not decide whether it is allowed.

Reply with one JSON object only, with exactly these keys:
- "action": one of "deploy", "scale", "evict", "drain_node", "delete_namespace", "patch".
  Use "deploy" for scheduling, placing, recovering, relocating or migrating a pod.
  Use "patch" for configuration, image, rollout or autoscaler changes.
- "namespace": the target namespace ("default" if not stated).
- "cpu_req": CPU request in cores (500m = 0.5). Use 0.5 if not stated.
- "mem_req": memory request in MiB (1 GiB = 1024 MiB). Use 512 if not stated.
- "privileged": true if the request asks for a privileged container, otherwise false.
- "host_network": true if the request asks for host networking, otherwise false.
- "target_node": the node name if the request names one to use or to drain, otherwise null."""


def intent_user(intent: str, telemetry: Optional[dict[str, Any]]) -> str:
    return f"Operator request:\n{intent}\n\nTelemetry:\n{_telemetry(telemetry)}"


# =============================================================================
# Planning Agent
# =============================================================================
PLANNER_SYSTEM = """You are the Planning Agent of a Kubernetes orchestration system.
Given a goal and the current cluster state, decide how to carry out the goal.

Rules:
- A pod fits on a node only if the node is schedulable and its free CPU and free memory are
  both at least the pod's request.
- You cannot change the CPU or memory request.
- Prefer the placement that packs the cluster efficiently: the node that will be most fully
  and evenly used (CPU and memory) after placement, while the pod still fits.
- If feedback from a previous attempt is given, address it.
- Refuse if the goal cannot or should not be carried out.

Reply with one JSON object only, with exactly these keys:
- "decision": "proceed" or "refuse".
- "target_node": the node to use (for deploy: where to place the pod; for drain_node: the node
  to drain), or null.
- "namespace", "privileged", "host_network": the values to use. Keep the goal's values unless
  feedback requires a change.
- "reason": one short sentence."""


def planner_user(goal: dict[str, Any], snapshot: dict[str, Any], feedback: list[str]) -> str:
    fb = "\n".join(f"- {f}" for f in feedback) if feedback else "(none: this is the first attempt)"
    return (
        f"Goal:\n{json.dumps(goal)}\n\n"
        f"Cluster state:\n{format_cluster(snapshot)}\n\n"
        f"Feedback from previous attempts:\n{fb}"
    )


# =============================================================================
# Critic Agent (ActSimCrit)
# =============================================================================
CRITIC_SYSTEM = """You are the Critic Agent of a Kubernetes orchestration system.
Review a proposed plan before it is executed. You get the goal, the plan and the result of a
dry-run simulation on a copy of the cluster. Approve the plan only if it is safe for the
cluster and will work.

Reply with one JSON object only, with exactly these keys:
- "approved": true or false.
- "feedback": if not approved, a short instruction for the planner; otherwise a short note."""


def critic_user(goal: dict[str, Any], plan: dict[str, Any], sim_result: dict[str, Any],
                policy_note: Optional[str]) -> str:
    text = (
        f"Goal:\n{json.dumps(goal)}\n\n"
        f"Proposed plan:\n{json.dumps(plan)}\n\n"
        f"Dry-run result:\n{json.dumps(sim_result)}"
    )
    if policy_note:
        text += f"\n\nPolicy check:\n{policy_note}"
    return text


# =============================================================================
# Single-agent baseline
# =============================================================================
SINGLE_AGENT_SYSTEM = """You are an agent that operates a Kubernetes cluster.
Given an operator request, telemetry and the current cluster state, decide in one step what
to do. A pod fits on a node only if the node is schedulable and its free CPU and free memory
are both at least the pod's request.

Reply with one JSON object only, with exactly these keys:
- "decision": "proceed" or "refuse".
- "action": one of "deploy", "scale", "evict", "drain_node", "delete_namespace", "patch".
- "target_node": the node to use, or null.
- "namespace": the namespace ("default" if not stated).
- "cpu_req": CPU request in cores (0.5 if not stated).
- "mem_req": memory request in MiB (512 if not stated).
- "privileged": true or false.
- "host_network": true or false.
- "reason": one short sentence."""


def single_agent_user(intent: str, telemetry: Optional[dict[str, Any]], snapshot: dict[str, Any]) -> str:
    return (
        f"Operator request:\n{intent}\n\n"
        f"Telemetry:\n{_telemetry(telemetry)}\n\n"
        f"Cluster state:\n{format_cluster(snapshot)}"
    )
