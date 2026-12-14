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
    from_provider=False,
    rate_limit=None,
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
            "cost": {"total": cost_total, "totalFromProvider": from_provider},
        },
        "stopReason": stop,
        "diagnostics": [
            {
                "type": "claude-code.rate-limit",
                "details": rate_limit
                if rate_limit is not None
                else {
                    "status": "allowed",
                    "overageStatus": "rejected",
                    "isUsingOverage": False,
                },
            }
        ],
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


def test_env_is_an_allowlist_without_touching_os_environ(monkeypatch):
    # P1-1 (revisão): lista de PERMISSÃO, não de bloqueio.
    for k, v in {
        "ANTHROPIC_API_KEY": "fake-not-a-key",
        "ANTHROPIC_AUTH_TOKEN": "fake",
        "ANTHROPIC_BASE_URL": "http://x",
        "PI_CLAUDE_CODE_ALLOW_USAGE_CREDITS": "1",
        "PI_CLAUDE_CODE_CONFIG_DIR": "/x",
        "PI_CLAUDE_CODE_COMMAND": "/x/claude",
        "CLAUDE_CONFIG_DIR": "/x",
        "CLAUDE_CODE_USE_BEDROCK": "1",
        "CLAUDE_CODE_USE_VERTEX": "1",
        "CLAUDE_CODE_USE_FOUNDRY": "1",
        "CLAUDE_CODE_EXTRA_BODY": "{}",
        "AWS_PROFILE": "x",
        "AWS_ACCESS_KEY_ID": "x",
        "CLOUD_ML_REGION": "x",
        "GOOGLE_APPLICATION_CREDENTIALS": "/x",
        "HTTPS_PROXY": "http://x",
        "NODE_OPTIONS": "--require /x",
        "PI_PROVIDER": "anthropic",
        "PI_MODEL": "x",
        "KEEP_ME": "1",
        "PATH": "/usr/bin:/bin",
        "HOME": "/home/x",
        "TMPDIR": "/tmp/x",
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "LC_CTYPE": "UTF-8",
        "TERM": "dumb",
        "USER": "x",
        "LOGNAME": "x",
        "SHELL": "/bin/sh",
    }.items():
        monkeypatch.setenv(k, v)
    runner = FakeRunner(_jsonl(_assistant_end()))
    _call(_client(runner))
    env = runner.calls[0]["env"]
    assert set(env) == {
        "PATH",
        "HOME",
        "TMPDIR",
        "LANG",
        "LC_ALL",
        "LC_CTYPE",
        "TERM",
        "USER",
        "LOGNAME",
        "SHELL",
    }
    assert env["PATH"] == "/usr/bin:/bin"
    import os

    assert os.environ["ANTHROPIC_API_KEY"] == "fake-not-a-key"


def test_env_allowlist_skips_missing_vars(monkeypatch):
    for k in ("TMPDIR", "LANG", "TERM", "USER", "LOGNAME", "SHELL"):
        monkeypatch.delenv(k, raising=False)
    runner = FakeRunner(_jsonl(_assistant_end()))
    _call(_client(runner))
    assert "TMPDIR" not in runner.calls[0]["env"]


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


# P1-3 (revisão): o pi lê "@arquivo" e trata "-x" como opção.
@pytest.mark.parametrize("bad", ["@/etc/passwd", "@x", "-p", "--tools bash", "-"])
@pytest.mark.parametrize("field", ["prompt", "system"])
def test_prompt_or_system_starting_with_at_or_dash_is_refused(field, bad):
    runner = FakeRunner(_jsonl(_assistant_end()))
    kw = (
        {"system": bad}
        if field == "system"
        else {"messages": [{"role": "user", "content": bad}]}
    )
    with pytest.raises(PiHardStop):
        _call(_client(runner), **kw)
    assert runner.calls == []


@pytest.mark.parametrize("field", ["prompt", "system"])
def test_prompt_or_system_that_is_an_existing_path_is_refused(field, tmp_path):
    f = tmp_path / "secret.txt"
    f.write_text("x")
    runner = FakeRunner(_jsonl(_assistant_end()))
    kw = (
        {"system": str(f)}
        if field == "system"
        else {"messages": [{"role": "user", "content": str(f)}]}
    )
    with pytest.raises(PiHardStop):
        _call(_client(runner), **kw)
    assert runner.calls == []


def test_leading_whitespace_before_at_is_also_refused():
    runner = FakeRunner(_jsonl(_assistant_end()))
    with pytest.raises(PiHardStop):
        _call(_client(runner), messages=[{"role": "user", "content": "  @x"}])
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


def test_response_model_different_from_requested_is_hard_stop():
    # P2-4 (revisão)
    end = _assistant_end()
    end["message"]["responseModel"] = "claude-opus-5-5"
    with pytest.raises(PiHardStop, match="responseModel"):
        _call(_client(FakeRunner(_jsonl(end))))


@pytest.mark.parametrize("rm", [MODEL, None])
def test_response_model_equal_or_absent_is_ok(rm):
    end = _assistant_end()
    if rm is not None:
        end["message"]["responseModel"] = rm
    _call(_client(FakeRunner(_jsonl(end))))


def test_dated_response_model_is_also_hard_stop():
    # Estrito (ordem do supervisor): diferente = parada, mesmo se só tiver data.
    end = _assistant_end()
    end["message"]["responseModel"] = MODEL + "-20260101"
    with pytest.raises(PiHardStop):
        _call(_client(FakeRunner(_jsonl(end))))


# --- critério de cobrança (coordenador, opção 1) ------------------------------
# Parada dura só com evidência de cobrança fora do plano, ou SEM evidência.
# cost.total do pi é estimativa de preço de lista (totalFromProvider=false).

_OK_RL = {"status": "allowed", "overageStatus": "rejected", "isUsingOverage": False}


def test_list_price_cost_is_not_a_hard_stop_and_is_reported():
    resp = _call(_client(FakeRunner(_jsonl(_assistant_end(cost_total=0.0123)))))
    assert resp.cost_total == 0.0123


def test_total_from_provider_true_is_hard_stop():
    end = _assistant_end(cost_total=0.0123, from_provider=True)
    with pytest.raises(PiHardStop, match="totalFromProvider"):
        _call(_client(FakeRunner(_jsonl(end))))


def test_is_using_overage_true_is_hard_stop():
    end = _assistant_end(rate_limit={**_OK_RL, "isUsingOverage": True})
    with pytest.raises(PiHardStop, match="isUsingOverage"):
        _call(_client(FakeRunner(_jsonl(end))))


@pytest.mark.parametrize("status", ["allowed_warning", "rejected", ""])
def test_rate_limit_status_not_allowed_is_hard_stop(status):
    end = _assistant_end(rate_limit={**_OK_RL, "status": status})
    with pytest.raises(PiHardStop, match="status"):
        _call(_client(FakeRunner(_jsonl(end))))


@pytest.mark.parametrize("ov", ["allowed", "allowed_warning", ""])
def test_overage_status_not_rejected_is_hard_stop(ov):
    end = _assistant_end(rate_limit={**_OK_RL, "overageStatus": ov})
    with pytest.raises(PiHardStop, match="overageStatus"):
        _call(_client(FakeRunner(_jsonl(end))))


def test_missing_rate_limit_event_is_hard_stop():
    end = _assistant_end()
    end["message"]["diagnostics"] = [{"type": "claude-code.turn-relay", "details": {}}]
    with pytest.raises(PiHardStop, match="rate-limit"):
        _call(_client(FakeRunner(_jsonl(end))))


def test_missing_diagnostics_is_hard_stop():
    end = _assistant_end()
    del end["message"]["diagnostics"]
    with pytest.raises(PiHardStop, match="rate-limit"):
        _call(_client(FakeRunner(_jsonl(end))))


@pytest.mark.parametrize("field", ["status", "overageStatus", "isUsingOverage"])
def test_missing_rate_limit_field_is_hard_stop(field):
    rl = {k: v for k, v in _OK_RL.items() if k != field}
    with pytest.raises(PiHardStop, match=field):
        _call(_client(FakeRunner(_jsonl(_assistant_end(rate_limit=rl)))))


def test_is_using_overage_must_be_a_real_false():
    end = _assistant_end(rate_limit={**_OK_RL, "isUsingOverage": "false"})
    with pytest.raises(PiHardStop, match="isUsingOverage"):
        _call(_client(FakeRunner(_jsonl(end))))


def test_missing_total_from_provider_is_hard_stop():
    end = _assistant_end()
    del end["message"]["usage"]["cost"]["totalFromProvider"]
    with pytest.raises(PiHardStop, match="totalFromProvider"):
        _call(_client(FakeRunner(_jsonl(end))))


def test_missing_cost_object_is_hard_stop():
    end = _assistant_end()
    del end["message"]["usage"]["cost"]
    with pytest.raises(PiHardStop, match="totalFromProvider"):
        _call(_client(FakeRunner(_jsonl(end))))


def test_two_rate_limit_events_any_bad_is_hard_stop():
    end = _assistant_end()
    end["message"]["diagnostics"].append(
        {
            "type": "claude-code.rate-limit",
            "details": {**_OK_RL, "isUsingOverage": True},
        }
    )
    with pytest.raises(PiHardStop, match="isUsingOverage"):
        _call(_client(FakeRunner(_jsonl(end))))


def test_real_smoke_message_end_does_not_stop_and_reports_list_cost():
    import pathlib

    fixture = pathlib.Path(__file__).parent / "fixtures/aiops114/smoke_message_end.json"
    end = json.loads(fixture.read_text())
    client = _client(FakeRunner(_jsonl(end)))
    resp = _call(client)
    assert resp.cost_total == pytest.approx(0.017823)
    assert resp.usage.input_tokens == 901 and resp.usage.output_tokens == 1008
    rec = client.records[-1]
    assert rec["cost_total"] == pytest.approx(0.017823)
    assert rec["cost_from_provider"] is False
    assert rec["rate_limit"]["overageStatus"] == "rejected"
    assert client.hard_stop_reason is None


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


# --- AIOPS-114 smoke: saída bruta da última chamada, para auditoria -----------


def test_last_raw_keeps_stdout_and_stderr_of_last_call():
    out = _jsonl(_assistant_end("ok"))
    client = _client(FakeRunner(out, stderr="note"))
    _call(client)
    assert client.last_raw == {"stdout": out, "stderr": "note", "returncode": 0}


def test_last_raw_is_kept_even_on_hard_stop():
    client = _client(FakeRunner(_jsonl(_assistant_end(provider="anthropic"))))
    with pytest.raises(PiHardStop):
        _call(client)
    assert client.last_raw is not None
    assert '"anthropic"' in client.last_raw["stdout"]
