"""Local runtime fixes: fallback bench, @file cap, visual-only verify nudge, GLM output cap."""
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from agent import fallback_cooldown as fc
from agent import verification_stop
from agent.context_references import preprocess_context_references
from agent.error_classifier import FailoverReason
from providers import get_provider_profile
from run_agent import AIAgent


@pytest.fixture(autouse=True)
def _clear_bench():
    fc._benched_fallbacks.clear()
    yield
    fc._benched_fallbacks.clear()


@pytest.mark.parametrize("reason,benched", [
    (FailoverReason.billing, True), (FailoverReason.timeout, True),
    (FailoverReason.content_policy_blocked, False), (None, False)])
def test_only_backend_failures_bench(reason, benched):
    fc.bench_failed_fallback(("p", "m", ""), reason)
    assert fc.fallback_is_benched(("p", "m", "")) is benched


def test_bench_expires(monkeypatch):
    fc.bench_failed_fallback(("p", "m", ""), FailoverReason.timeout)
    later = fc.hermes_time.deadline_clock() + 601
    monkeypatch.setattr(fc.hermes_time, "deadline_clock", lambda: later)
    assert not fc.fallback_is_benched(("p", "m", ""))


def test_large_file_is_referenced_not_inlined(tmp_path):
    (tmp_path / "big.txt").write_text("line of text\n" * 20000)
    (tmp_path / "small.txt").write_text("hello-small\n")
    result = preprocess_context_references("@file:big.txt @file:small.txt", cwd=tmp_path, context_length=1_000_000)
    assert result.injected_tokens < 2000
    assert "too large to inline" in result.message and "hello-small" in result.message
    assert (tmp_path / "big.txt").stat().st_size > 200_000


def _nudge(monkeypatch, paths, commands):
    monkeypatch.setattr(verification_stop, "_verification_snapshot",
                        lambda **k: ({"status": "unverified"}, {"verifyCommands": commands}))
    monkeypatch.setattr(verification_stop, "last_unattributed_run", lambda **k: None)
    return verification_stop.build_verify_on_stop_nudge(session_id="s", changed_paths=paths)


def test_visual_only_edit_is_not_nudged(monkeypatch):
    assert _nudge(monkeypatch, ["/x/lab.html", "/x/a.css"], []) is None


def test_code_or_declared_check_still_nudges(monkeypatch):
    assert _nudge(monkeypatch, ["/x/lab.html", "/x/app.py"], [])
    assert _nudge(monkeypatch, ["/x/lab.html"], ["npm test"])


def test_glm_on_nvidia_gets_more_output_room():
    nvidia = get_provider_profile("nvidia")
    assert nvidia.get_max_tokens("z-ai/glm-5.3-flash") == 32768
    assert nvidia.get_max_tokens("nvidia/nemotron-3-ultra-550b-a55b") == 16384


def test_next_turn_skips_the_fallbacks_that_just_failed():
    """The 2026-12-23 session: quota-spent entry, then a stalled one, retried on every turn."""
    chain = [{"provider": "openai", "model": "quota-spent"}, {"provider": "openai", "model": "stalls"},
             {"provider": "zai", "model": "works"}]
    with (patch("tools.schemas.get_tool_definitions", return_value=[]),
          patch("tools.schemas.check_toolset_requirements", return_value={}),
          patch("agent.process_bootstrap.OpenAI")):
        agent = AIAgent(api_key="k", base_url="https://openrouter.ai/api/v1", quiet_mode=True,
                        skip_context_files=True, skip_memory=True, fallback_model=chain)
    client = MagicMock(base_url="https://openrouter.ai/api/v1", api_key="fb")
    with patch("agent.auxiliary_client.resolve_provider_client", return_value=(client, "r")):
        assert agent._try_activate_fallback()
        assert agent._try_activate_fallback(reason=FailoverReason.billing)
        assert agent._try_activate_fallback(reason=FailoverReason.timeout)
        assert agent.model == "works"
        # next turn: the chain is walked from the top again
        agent._fallback_index, agent._fallback_activated = 0, False
        agent.model, agent.provider = "primary", "openrouter"
        assert agent._try_activate_fallback()
        assert agent.model == "works"


def test_bench_never_empties_the_chain():
    for model in ("a", "b"):
        fc.bench_failed_fallback(("openai", model, ""), FailoverReason.timeout)
    with (patch("tools.schemas.get_tool_definitions", return_value=[]),
          patch("tools.schemas.check_toolset_requirements", return_value={}),
          patch("agent.process_bootstrap.OpenAI")):
        agent = AIAgent(api_key="k", base_url="https://openrouter.ai/api/v1", quiet_mode=True,
                        skip_context_files=True, skip_memory=True,
                        fallback_model=[{"provider": "openai", "model": "a"}, {"provider": "openai", "model": "b"}])
    client = MagicMock(base_url="https://openrouter.ai/api/v1", api_key="fb")
    with patch("agent.auxiliary_client.resolve_provider_client", return_value=(client, "r")):
        assert agent._try_activate_fallback()
