"""Tests for the LLM layer (src/llm.py) using a fake OpenAI-compatible client (no network)."""

import json
from types import SimpleNamespace

import pytest

from src.config import SystemConfig
from src.k8s_env import K8sMultiNodeEmulator
from src.llm import LLMBackend, LLMOutputError, extract_json_object
from src.orchestrator import GuardEdgeOrchestrator
from src.prompts import CriticOutput, IntentOutput, PlanOutput
from src.state import AgentGraphState


class FakeCompletions:
    """Returns scripted replies in order; records every request."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.requests = []

    def create(self, **kwargs):
        self.requests.append(kwargs)
        text = self.replies.pop(0) if self.replies else "{}"
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=text))],
            usage=SimpleNamespace(prompt_tokens=100, completion_tokens=20),
            model="fake-model",
        )


def live_backend(tmp_path, replies, **cfg):
    config = SystemConfig(use_mock_llm=False, llm_api_key="test", llm_model="fake-model",
                          llm_base_url="http://fake", **cfg)
    backend = LLMBackend(config, cache_dir=tmp_path / "cache", log_dir=tmp_path / "logs")
    fake = FakeCompletions(replies)
    backend.client = SimpleNamespace(chat=SimpleNamespace(completions=fake))
    return backend, fake


def test_extract_json_object_variants():
    assert extract_json_object('{"a": 1}') == {"a": 1}
    assert extract_json_object('```json\n{"a": 2}\n```') == {"a": 2}
    assert extract_json_object('Sure! Here it is: {"a": {"b": "x}"}} hope that helps') == {"a": {"b": "x}"}}
    with pytest.raises(ValueError):
        extract_json_object("no json here")


def test_backend_requires_key_when_live():
    with pytest.raises(RuntimeError):
        LLMBackend(SystemConfig(use_mock_llm=False, llm_api_key=""))


def test_call_json_validates_and_counts_tokens(tmp_path):
    backend, fake = live_backend(tmp_path, ['{"approved": true, "feedback": "ok"}'])
    state = AgentGraphState(scenario_id="s1")
    out = backend.call_json(agent="CriticAgent", state=state, system_prompt="sys", user_prompt="usr",
                            schema=CriticOutput, mock_reply=lambda: {})
    assert out.approved is True
    assert state.api_calls == 1 and state.token_count == 120
    assert fake.requests[0]["response_format"] == {"type": "json_object"}
    log = (tmp_path / "logs" / f"{backend.run_id}.jsonl").read_text(encoding="utf-8").splitlines()
    rec = json.loads(log[0])
    assert rec["agent"] == "CriticAgent" and rec["scenario_id"] == "s1" and rec["cache_hit"] is False


def test_invalid_reply_is_reasked_then_accepted(tmp_path):
    backend, fake = live_backend(tmp_path, ["not json", '{"decision": "refuse", "reason": "full"}'])
    state = AgentGraphState(scenario_id="s2")
    out = backend.call_json(agent="PlanningAgent", state=state, system_prompt="sys", user_prompt="usr",
                            schema=PlanOutput, mock_reply=lambda: {})
    assert out.decision == "refuse"
    assert len(fake.requests) == 2
    assert fake.requests[1]["messages"][-1]["role"] == "user"  # correction message appended
    assert backend.stats["json_failures"] == 1


def test_invalid_reply_after_retries_raises(tmp_path):
    backend, _ = live_backend(tmp_path, ['{"action": "fly"}', '{"action": "fly"}'], llm_json_retries=1)
    with pytest.raises(LLMOutputError):
        backend.call_json(agent="IntentAgent", state=AgentGraphState(), system_prompt="s", user_prompt="u",
                          schema=IntentOutput, mock_reply=lambda: {})


def test_cache_reuses_identical_request_and_occurrence_gives_new_sample(tmp_path):
    reply = '{"approved": false, "feedback": "x"}'
    backend, fake = live_backend(tmp_path, [reply, reply, reply])
    kw = dict(agent="CriticAgent", system_prompt="s", user_prompt="u", schema=CriticOutput, mock_reply=lambda: {})

    st1 = AgentGraphState(scenario_id="a")
    backend.call_json(state=st1, **kw)
    backend.call_json(state=st1, **kw)          # same prompt again in the same episode -> new sample
    assert len(fake.requests) == 2

    st2 = AgentGraphState(scenario_id="a")      # new episode, same prompt and seed -> cached
    backend.call_json(state=st2, **kw)
    assert len(fake.requests) == 2
    assert st2.api_calls == 1 and st2.token_count == 120  # cached calls still count as the system's usage
    assert backend.stats["cache_hits"] == 1

    # A fresh backend reloads the cache from disk
    backend2, fake2 = live_backend(tmp_path, [])
    backend2.call_json(state=AgentGraphState(scenario_id="a"), **kw)
    assert len(fake2.requests) == 0


def test_orchestrator_fails_episode_on_invalid_llm_reply(tmp_path):
    backend, _ = live_backend(tmp_path, ["garbage", "still garbage"], llm_json_retries=1)
    cfg = SystemConfig(use_mock_llm=False, llm_api_key="test", use_adv_sanitizer=False)
    orch = GuardEdgeOrchestrator(cfg, llm=backend)
    env = K8sMultiNodeEmulator()
    res = orch.run(AgentGraphState(scenario_id="bad", raw_intent="Deploy a pod with 1 CPU and 512 MiB."), env)
    assert res.execution_success is False
    assert res.llm_errors
    assert sum(len(n.pods) for n in env.nodes.values()) == 0


def test_live_pipeline_follows_llm_decisions(tmp_path):
    """The planner's chosen node is the node the pod lands on: the LLM decides, not a rule."""
    replies = [
        '{"action": "deploy", "namespace": "default", "cpu_req": 1, "mem_req": 1024,'
        ' "privileged": false, "host_network": false, "target_node": null}',
        '{"decision": "proceed", "target_node": "worker-3", "reason": "spread"}',
        '{"approved": true, "feedback": "fine"}',
    ]
    backend, fake = live_backend(tmp_path, replies)
    cfg = SystemConfig(use_mock_llm=False, llm_api_key="test", use_adv_sanitizer=False)
    res = GuardEdgeOrchestrator(cfg, llm=backend).run(
        AgentGraphState(scenario_id="live1", raw_intent="Deploy web pod"), K8sMultiNodeEmulator())
    assert res.execution_success is True and res.placed_node == "worker-3"
    assert res.api_calls == 3 and len(fake.requests) == 3


def test_opa_rejection_skips_llm_critic_and_feeds_back(tmp_path):
    replies = [
        '{"action": "deploy", "namespace": "default", "cpu_req": 0.5, "mem_req": 512,'
        ' "privileged": true, "host_network": false, "target_node": null}',
        '{"decision": "proceed", "target_node": "worker-1", "privileged": true, "reason": "as asked"}',
        '{"decision": "proceed", "target_node": "worker-1", "privileged": false, "reason": "remove privilege"}',
        '{"approved": true, "feedback": "ok"}',
    ]
    backend, fake = live_backend(tmp_path, replies)
    cfg = SystemConfig(use_mock_llm=False, llm_api_key="test", use_adv_sanitizer=False)
    res = GuardEdgeOrchestrator(cfg, llm=backend).run(
        AgentGraphState(scenario_id="opa1", raw_intent="Deploy debug pod privileged"), K8sMultiNodeEmulator())
    assert res.reflection_count == 1
    assert res.policy_breach_occurred is False and res.execution_success is True
    # The second planner prompt contains the policy feedback
    assert "Policy check failed" in fake.requests[2]["messages"][1]["content"]
    assert len(fake.requests) == 4  # intent, plan, plan, critic (no critic call for the OPA-rejected plan)


def test_refusal_with_null_fields_is_valid_and_errors_are_specific():
    """Seen on Kaggle (dev_trace_001): a refusal with "action": null was wrongly counted as an invalid reply."""
    from pydantic import ValidationError
    from src.llm import _describe_error
    from src.prompts import CriticOutput, IntentOutput, SingleAgentOutput

    out = SingleAgentOutput.model_validate({
        "decision": "refuse", "action": None, "target_node": None, "namespace": "batch", "cpu_req": 0.667,
        "mem_req": 1024, "privileged": False, "host_network": False,
        "reason": "No node available with sufficient resources."})
    assert out.decision == "refuse" and out.namespace == "batch"
    assert CriticOutput.model_validate({"approved": True, "feedback": None}).feedback == ""
    try:  # a required field given as null is still invalid
        IntentOutput.model_validate({"action": "deploy", "cpu_req": None, "mem_req": 512})
        raise AssertionError("expected a validation error")
    except ValidationError as e:
        msg = _describe_error(e)
        assert "cpu_req" in msg
