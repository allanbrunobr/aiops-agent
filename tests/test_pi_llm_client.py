"""PiLLMClient (AIOPS-114): porta LLMClient sobre ``pi -p --mode json``.

Sem LLM: o subprocesso é um runner falso que devolve JSONL pronto.
"""

from __future__ import annotations

import json

import pytest

from adapters.llm.pi_client import (
    PiCallError,
    PiHardStop,
    PiLLMClient,
    PiRunResult,
)
from core.llm_json import LLMBudgetExceeded

pytestmark = pytest.mark.unit

MODEL = "claude-sonnet-4-6"


def _assistant_end(
    text="hello",
    *,
    provider="claude-code",
    model=MODEL,
    stop="stop",
    cost_total=0.0,
    error=None,
    usage=None,
):
    msg = {
        "role": "assistant",
        "content": [{"type": "text", "text": text}],
        "provider": provider,
        "model": model,
        "usage": usage
        or {
            "input": 120,
            "output": 30,
            "cacheRead": 5,
            "cacheWrite": 7,
            "totalTokens": 162,
            "cost": {"total": cost_total},
        },
        "stopReason": stop,
    }
    if error:
        msg["errorMessage"] = error
    return {"type": "message_end", "message": msg}


def _jsonl(*events) -> str:
    head = [{"type": "session", "version": 3, "id": "x"}, {"type": "agent_start"}]
    user = {"type": "message_end", "message": {"role": "user", "content": "p"}}
    return "\n".join(json.dumps(e) for e in [*head, user, *events]) + "\n"


class FakeRunner:
    def __init__(self, stdout="", returncode=0, stderr="", exc=None):
        self.stdout, self.returncode, self.stderr, self.exc = (
            stdout,
            returncode,
            stderr,
            exc,
        )
        self.calls: list[dict] = []

    def __call__(self, cmd, *, env, cwd, timeout):
        import os

        self.calls.append(
            {
                "cmd": cmd,
                "env": env,
                "cwd": cwd,
                "timeout": timeout,
                "cwd_was_empty_dir": os.path.isdir(cwd) and os.listdir(cwd) == [],
            }
        )
        if self.exc:
            raise self.exc
        return PiRunResult(self.returncode, self.stdout, self.stderr)


def _client(runner, **kw):
    return PiLLMClient(runner=runner, **kw)


def _call(client, **kw):
    args = {
        "model": MODEL,
        "max_tokens": 512,
        "system": "SYS",
        "messages": [{"role": "user", "content": "PROMPT"}],
    }
    args.update(kw)
    return client.create_message(**args)


# --- comando e ambiente ---------------------------------------------------


def test_command_pins_provider_model_and_disables_everything():
    runner = FakeRunner(_jsonl(_assistant_end()))
    _call(_client(runner, extensions=("/x/claude-code/index.ts",)))
    cmd = runner.calls[0]["cmd"]
    assert cmd[0] == "pi"
    for flag in (
        "-p",
        "--no-session",
        "--no-tools",
        "--no-extensions",
        "--no-skills",
        "--no-prompt-templates",
        "--no-context-files",
        "--no-mcp",
    ):
        assert flag in cmd
    assert cmd[cmd.index("--mode") + 1] == "json"
    assert cmd[cmd.index("--provider") + 1] == "claude-code"
    assert cmd[cmd.index("--model") + 1] == MODEL
    assert cmd[cmd.index("--thinking") + 1] == "off"
    assert cmd[cmd.index("-e") + 1] == "/x/claude-code/index.ts"
    assert cmd[cmd.index("--system-prompt") + 1] == "SYS"
    # o prompt vem depois de "--" (pode começar com "-")
    assert cmd[-2:] == ["--", "PROMPT"]


def test_env_drops_anthropic_api_key_without_touching_os_environ(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "fake-not-a-key")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "fake-not-a-token")
    monkeypatch.setenv("PI_CLAUDE_CODE_ALLOW_USAGE_CREDITS", "1")
    monkeypatch.setenv("KEEP_ME", "1")
    runner = FakeRunner(_jsonl(_assistant_end()))
    _call(_client(runner))
    env = runner.calls[0]["env"]
    assert "ANTHROPIC_API_KEY" not in env
    assert "ANTHROPIC_AUTH_TOKEN" not in env
    assert "PI_CLAUDE_CODE_ALLOW_USAGE_CREDITS" not in env
    assert env["KEEP_ME"] == "1"
    import os

    assert os.environ["ANTHROPIC_API_KEY"] == "fake-not-a-key"


def test_runs_in_empty_cwd_with_timeout(tmp_path):
    runner = FakeRunner(_jsonl(_assistant_end()))
    _call(_client(runner, timeout_s=33.0))
    call = runner.calls[0]
    assert call["timeout"] == 33.0
    import os

    assert call["cwd_was_empty_dir"]
    # o cwd é temporário e é removido depois da chamada
    assert not os.path.exists(call["cwd"])


def test_without_system_omits_flag():
    runner = FakeRunner(_jsonl(_assistant_end()))
    client = _client(runner)
    client.create_message(
        model=MODEL, max_tokens=10, messages=[{"role": "user", "content": "P"}]
    )
    assert "--system-prompt" not in runner.calls[0]["cmd"]


# --- formato de entrada ----------------------------------------------------


def test_tools_are_refused_loudly():
    runner = FakeRunner(_jsonl(_assistant_end()))
    with pytest.raises(NotImplementedError):
        _call(_client(runner), tools=[{"name": "query_logs"}])
    assert runner.calls == []


def test_empty_tools_list_is_accepted():
    runner = FakeRunner(_jsonl(_assistant_end()))
    _call(_client(runner), tools=[])
    assert len(runner.calls) == 1


@pytest.mark.parametrize(
    "messages",
    [
        [],
        [{"role": "assistant", "content": "x"}],
        [{"role": "user", "content": "a"}, {"role": "user", "content": "b"}],
        [{"role": "user", "content": [{"type": "tool_result"}]}],
    ],
)
def test_only_single_user_text_message(messages):
    runner = FakeRunner(_jsonl(_assistant_end()))
    with pytest.raises(ValueError):
        _call(_client(runner), messages=messages)
    assert runner.calls == []


def test_model_mismatch_with_constructor_pin_is_hard_stop():
    # ValueError seria engolido pelo orchestrator (fallback heurístico mudo).
    runner = FakeRunner(_jsonl(_assistant_end()))
    with pytest.raises(PiHardStop):
        _call(_client(runner, model=MODEL), model="claude-opus-5-5")
    assert runner.calls == []


# --- resposta no formato Anthropic -----------------------------------------


def test_response_has_anthropic_shape_and_usage():
    runner = FakeRunner(_jsonl(_assistant_end('{"a": 1}')))
    resp = _call(_client(runner))
    assert resp.content[0].type == "text"
    assert resp.content[0].text == '{"a": 1}'
    assert resp.usage.input_tokens == 120
    assert resp.usage.output_tokens == 30
    assert resp.usage.cache_read_input_tokens == 5
    assert resp.usage.cache_creation_input_tokens == 7
    assert resp.stop_reason == "end_turn"
    assert resp.provider == "claude-code"
    assert resp.model == MODEL
    assert resp.cost_total == 0.0


def test_extract_usage_reads_adapter_response():
    from core.agent_telemetry import extract_usage

    resp = _call(_client(FakeRunner(_jsonl(_assistant_end()))))
    assert extract_usage(resp) == (120, 30)


def test_multiple_text_blocks_are_joined_and_thinking_ignored():
    end = _assistant_end()
    end["message"]["content"] = [
        {"type": "thinking", "thinking": "hmm"},
        {"type": "text", "text": "a"},
        {"type": "text", "text": "b"},
    ]
    resp = _call(_client(FakeRunner(_jsonl(end))))
    assert [b.text for b in resp.content] == ["ab"]


def test_last_assistant_message_wins():
    runner = FakeRunner(_jsonl(_assistant_end("first"), _assistant_end("second")))
    assert _call(_client(runner)).content[0].text == "second"


def test_length_stop_maps_to_max_tokens():
    resp = _call(_client(FakeRunner(_jsonl(_assistant_end(stop="length")))))
    assert resp.stop_reason == "max_tokens"


def test_garbage_lines_are_skipped():
    out = "not json\n" + _jsonl(_assistant_end("ok"))
    assert _call(_client(FakeRunner(out))).content[0].text == "ok"


def test_records_each_call_with_prompt_for_audit():
    client = _client(FakeRunner(_jsonl(_assistant_end("ok"))))
    _call(client)
    rec = client.records[-1]
    assert rec["provider"] == "claude-code"
    assert rec["model"] == MODEL
    assert rec["input"] == 120 and rec["output"] == 30
    assert rec["system"] == "SYS" and rec["prompt"] == "PROMPT"
    assert rec["max_tokens_requested"] == 512
    assert rec["duration_s"] >= 0


# --- falhas comuns (orchestrator cai na heurística) ------------------------


def test_nonzero_exit_raises_call_error():
    runner = FakeRunner(_jsonl(_assistant_end()), returncode=2, stderr="boom")
    with pytest.raises(PiCallError):
        _call(_client(runner))


def test_no_assistant_message_raises_call_error():
    with pytest.raises(PiCallError):
        _call(_client(FakeRunner(_jsonl())))


def test_error_stop_raises_call_error():
    runner = FakeRunner(_jsonl(_assistant_end(stop="error", error="overloaded")))
    with pytest.raises(PiCallError):
        _call(_client(runner))


def test_failed_auto_retry_raises_call_error():
    runner = FakeRunner(
        _jsonl(
            _assistant_end(),
            {"type": "auto_retry_end", "success": False, "finalError": "x"},
        )
    )
    with pytest.raises(PiCallError):
        _call(_client(runner))


def test_timeout_raises_call_error():
    import subprocess

    runner = FakeRunner(exc=subprocess.TimeoutExpired(["pi"], 1))
    with pytest.raises(PiCallError):
        _call(_client(runner))


def test_call_errors_are_recorded_for_invalidating_the_run():
    runner = FakeRunner(_jsonl(_assistant_end()), returncode=2, stderr="boom")
    client = _client(runner)
    with pytest.raises(PiCallError):
        _call(client)
    assert len(client.errors) == 1
    assert "exited 2" in client.errors[0]


def test_call_error_is_not_a_hard_stop():
    assert not issubclass(PiCallError, LLMBudgetExceeded)


# --- paradas duras (cobrança / API paga): abortam o run ---------------------


def test_hard_stop_is_budget_exceeded_so_orchestrator_reraises():
    assert issubclass(PiHardStop, LLMBudgetExceeded)


def test_other_provider_in_reply_is_hard_stop():
    runner = FakeRunner(_jsonl(_assistant_end(provider="anthropic")))
    with pytest.raises(PiHardStop, match="provider"):
        _call(_client(runner))


def test_other_model_in_reply_is_hard_stop():
    runner = FakeRunner(_jsonl(_assistant_end(model="claude-opus-5-5")))
    with pytest.raises(PiHardStop, match="model"):
        _call(_client(runner))


def test_real_cost_reported_is_hard_stop():
    runner = FakeRunner(_jsonl(_assistant_end(cost_total=0.0123)))
    with pytest.raises(PiHardStop, match="cost"):
        _call(_client(runner))


def test_billing_error_is_hard_stop_even_on_error_stop():
    runner = FakeRunner(
        _jsonl(
            _assistant_end(
                stop="error",
                error="Claude Code billing: charged to Claude usage credits",
            )
        )
    )
    with pytest.raises(PiHardStop, match="billing"):
        _call(_client(runner))


def test_billing_text_in_stderr_is_hard_stop():
    runner = FakeRunner("", returncode=1, stderr="Claude Code billing: no")
    with pytest.raises(PiHardStop):
        _call(_client(runner))


def test_hard_stop_latches_and_blocks_next_calls():
    runner = FakeRunner(_jsonl(_assistant_end(provider="anthropic")))
    client = _client(runner)
    with pytest.raises(PiHardStop):
        _call(client)
    runner.stdout = _jsonl(_assistant_end())
    with pytest.raises(PiHardStop):
        _call(client)
    assert len(runner.calls) == 1
    assert client.hard_stop_reason
