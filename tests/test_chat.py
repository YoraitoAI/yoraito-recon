"""Tests for the in-app AI assistant, the OpenRouter provider and the server-managed key (no network: calls are faked)."""

import io
import json
import urllib.error

import pytest
from fastapi.testclient import TestClient

import yoraito_recon.chat as chat
import yoraito_recon.llm as llm
from yoraito_recon import ai_config
from yoraito_recon.web.app import app
from conftest import GL_CSV, BANK_CSV

client = TestClient(app)
MSG = [{"role": "user", "content": "hi"}]
MODEL = "test/model-a"


@pytest.fixture(autouse=True)
def no_tool_loop_unless_a_test_wants_it(monkeypatch):
    """By default the chat answers in one plain call, so no test can reach the network by accident."""
    monkeypatch.setattr(chat, "get_tool_chat", lambda model_choice=None: None)


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self):
        return json.dumps(self.payload).encode()


# -- server-managed OpenRouter key -------------------------------------------------

def test_openrouter_key_on_the_server_turns_ai_on(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-secret-123")
    monkeypatch.setenv("OPENROUTER_MODEL", MODEL)
    cfg = ai_config.effective_settings()
    assert (cfg["provider"], cfg["model"], cfg["source"], cfg["enabled"]) == ("openrouter", MODEL, "server", True)
    r = client.get("/api/ai/status")
    body = r.json()
    assert body["configured"] and body["provider"] == "openrouter" and body["managed"] is True
    assert body["api_key_saved"] is False and "secret" not in r.text and "sk-or" not in r.text   # the key never leaves the server


def test_openrouter_key_on_the_server_needs_a_model(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-secret-123")
    cfg = ai_config.effective_settings()
    assert (cfg["provider"], cfg["model"], cfg["source"], cfg["configured"], cfg["enabled"]) == (
        "openrouter", "", "server", False, False)
    body = client.get("/api/ai/status").json()
    assert body["managed"] is True and body["configured"] is False and "OPENROUTER_MODEL" in body["hint"]


def test_users_cannot_change_a_managed_setup(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-x")
    r = client.post("/api/ai/settings", json={"provider": "openai", "api_key": "sk-mine"})
    assert r.status_code == 400 and "managed by the server" in r.json()["detail"]
    assert client.post("/api/ai/settings", json={"provider": "off"}).status_code == 400
    assert client.get("/api/ai/status").json()["provider"] == "openrouter"


def test_model_allow_list(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-x")
    monkeypatch.setenv("OPENROUTER_MODEL", "test/model-b")
    monkeypatch.setenv("OPENROUTER_MODELS", "test/model-a, test/model-b")
    assert ai_config.available_models() == ["test/model-b", "test/model-a"]
    assert client.get("/api/ai/status").json()["models"][0] == "test/model-b"
    seen = {}

    def fake_get(model_choice=None):
        seen["m"] = model_choice
        return lambda s, m: "ok"

    monkeypatch.setattr(chat, "get_chat_call", fake_get)
    assert client.post("/api/chat", json={"messages": MSG, "model": "test/model-a"}).status_code == 200
    assert seen["m"] == "test/model-a"
    assert client.post("/api/chat", json={"messages": MSG, "model": "test/not-allowed"}).status_code == 400   # not allowed: no spend


def test_no_model_picker_for_other_providers(monkeypatch):
    monkeypatch.setenv("YORAITO_AI_PROVIDER", "ollama")
    assert ai_config.available_models() == []


def test_a_saved_openrouter_key_works_on_a_desktop_install():
    assert client.post("/api/ai/settings", json={"provider": "openrouter"}).status_code == 400      # needs a key
    assert client.post("/api/ai/settings", json={"provider": "openrouter", "api_key": "sk-or-mine"}).status_code == 400  # needs a model
    r = client.post("/api/ai/settings", json={"provider": "openrouter", "api_key": "sk-or-mine", "model": MODEL})
    assert r.status_code == 200 and r.json()["configured"] and r.json()["managed"] is False
    assert "sk-or-mine" not in r.text


def test_openrouter_inferred_from_an_sk_or_key(monkeypatch):
    monkeypatch.setenv("YORAITO_AI_API_KEY", "sk-or-v1-abc")
    assert ai_config.effective_settings()["provider"] == "openrouter"


# -- calling OpenRouter ---------------------------------------------------------------

def test_chat_request_goes_to_openrouter_with_the_server_key(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test")
    monkeypatch.setenv("OPENROUTER_MODEL", MODEL)
    seen = {}

    def fake_urlopen(req, timeout):
        seen["url"], seen["headers"], seen["body"] = req.full_url, dict(req.header_items()), json.loads(req.data)
        return FakeResponse({"choices": [{"message": {"content": "hello"}}]})

    monkeypatch.setattr(llm.urllib.request, "urlopen", fake_urlopen)
    assert llm.get_chat_call()("SYS", [{"role": "user", "content": "q"}]) == "hello"
    assert seen["url"] == "https://openrouter.ai/api/v1/chat/completions"
    assert seen["headers"]["Authorization"] == "Bearer sk-or-test" and "X-title" in seen["headers"]
    assert seen["body"]["model"] == MODEL and seen["body"]["messages"][0] == {"role": "system", "content": "SYS"}
    llm.get_chat_call("test/model-b")("SYS", MSG)
    assert seen["body"]["model"] == "test/model-b"


def test_other_ai_features_use_openrouter_too(monkeypatch):
    """explain / anomalies go through the same provider settings, with the OpenRouter headers."""
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test")
    monkeypatch.setenv("OPENROUTER_MODEL", MODEL)
    seen = {}

    def fake_urlopen(req, timeout):
        seen["url"], seen["headers"] = req.full_url, dict(req.header_items())
        return FakeResponse({"choices": [{"message": {"content": "answer"}}]})

    monkeypatch.setattr(llm.urllib.request, "urlopen", fake_urlopen)
    assert llm.get_llm_call()("SYS", "question") == "answer"
    assert seen["url"].startswith("https://openrouter.ai/") and seen["headers"]["Authorization"] == "Bearer sk-or-test"


def test_provider_error_is_readable(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "bad")
    monkeypatch.setenv("OPENROUTER_MODEL", MODEL)

    def boom(req, timeout):
        raise urllib.error.HTTPError(req.full_url, 401, "no", {}, io.BytesIO(b'{"error": {"message": "No auth"}}'))

    monkeypatch.setattr(llm.urllib.request, "urlopen", boom)
    r = client.post("/api/chat", json={"messages": MSG})
    assert r.status_code == 503 and "401" in r.json()["detail"]


# -- the assistant ----------------------------------------------------------------------

def test_chat_is_off_by_default():
    assert llm.get_chat_call() is None
    r = client.post("/api/chat", json={"messages": MSG})
    assert r.status_code == 503 and "AI is off" in r.json()["detail"]


def _seed():
    for name, content, typ in (("gl.csv", GL_CSV, "gl"), ("bank.csv", BANK_CSV, "bank")):
        assert client.post("/api/ingest", data={"source_type": typ, "source_name": typ.upper()},
                           files={"file": (name, io.BytesIO(content.encode()), "text/csv")}).status_code == 200


def test_reply_sends_snapshot_and_history(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test")
    monkeypatch.setenv("OPENROUTER_MODEL", MODEL)
    _seed()
    assert client.post("/api/match").status_code == 200
    seen = {}

    def fake_chat(system, messages):
        seen["system"], seen["messages"] = system, messages
        return "  Two open items.  "

    monkeypatch.setattr(chat, "get_chat_call", lambda model_choice=None: fake_chat)
    msgs = [{"role": "assistant", "content": "stray first"}, {"role": "user", "content": "summarize"}]
    r = client.post("/api/chat", json={"messages": msgs})
    assert r.status_code == 200 and r.json()["reply"] == "Two open items."
    assert seen["messages"] == [{"role": "user", "content": "summarize"}]        # leading assistant turn dropped
    snapshot = json.loads(seen["system"].split("generated by the app just now):\n", 1)[1])
    assert snapshot["has_run"] and {f["name"] for f in snapshot["files"]} == {"GL", "BANK"} and "kpis" in snapshot


def test_context_without_files():
    from yoraito_recon.storage import ReconStore
    with ReconStore() as store:
        ctx = chat.build_context(store)
    assert ctx["has_run"] is False and "No files" in ctx["note"]


def test_bad_requests(monkeypatch):
    monkeypatch.setattr(chat, "get_chat_call", lambda model_choice=None: (lambda s, m: "x"))
    assert client.post("/api/chat", json={"messages": "nope"}).status_code == 400
    assert client.post("/api/chat", json={"messages": [{"role": "assistant", "content": "only bot"}]}).status_code == 400


def test_history_is_capped_and_trimmed():
    many = [{"role": "user" if i % 2 == 0 else "assistant", "content": "x" * 5000} for i in range(40)] + \
           [{"role": "user", "content": "last"}]
    out = chat.clean_messages(many)
    assert len(out) <= chat.MAX_TURNS and out[0]["role"] == "user" and out[-1]["content"] == "last"
    assert all(len(m["content"]) <= chat.MAX_MESSAGE_CHARS for m in out)


def test_rate_limit(monkeypatch):
    monkeypatch.setattr(chat, "get_chat_call", lambda model_choice=None: (lambda s, m: "ok"))
    monkeypatch.setattr(chat, "RATE_LIMIT", 2)
    chat._recent.clear()
    assert [client.post("/api/chat", json={"messages": MSG}).status_code for _ in range(3)] == [200, 200, 429]
    chat._recent.clear()


# -- tools, help excerpts and the figure check -------------------------------------------------------------------------

def _tool_call(name, args, call_id="call_1"):
    return {"choices": [{"message": {"content": None, "tool_calls": [
        {"id": call_id, "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}]}}]}


def _final(text):
    return {"choices": [{"message": {"content": text}}]}


def test_the_model_can_call_a_tool_and_use_its_result(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test")
    monkeypatch.setenv("OPENROUTER_MODEL", MODEL)
    monkeypatch.setattr(chat, "get_tool_chat", llm.get_tool_chat)
    _seed()
    assert client.post("/api/match").status_code == 200
    sent = []

    def fake_urlopen(req, timeout):
        body = json.loads(req.data)
        sent.append(body)
        if len(sent) == 1:
            return FakeResponse(_tool_call("list_open_items", {"limit": 1}))
        tool_msg = [m for m in body["messages"] if m["role"] == "tool"][0]
        top = json.loads(tool_msg["content"])["items"][0]
        return FakeResponse(_final(f"The largest open item is {top['reference'] or top['name']}: {abs(top['amount']):,.2f} in {top['file']}."))

    monkeypatch.setattr(llm.urllib.request, "urlopen", fake_urlopen)
    r = client.post("/api/chat", json={"messages": [{"role": "user", "content": "what is the largest open item?"}]})
    assert r.status_code == 200
    body = r.json()
    assert len(sent) == 2 and "tools" in sent[0] and sent[0]["tool_choice"] == "auto"
    assert sent[1]["messages"][-2]["role"] == "assistant" and sent[1]["messages"][-2]["tool_calls"][0]["id"] == "call_1"
    assert sent[1]["messages"][-1]["tool_call_id"] == "call_1"
    assert "largest open item" in body["reply"]
    assert {"kind": "data", "label": "Open items"} in body["sources"] and body["sources"][0]["kind"] == "snapshot"
    assert body["unverified"] == []                                   # the figure came from the tool, so it is verified


def test_the_tool_loop_is_bounded(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test")
    monkeypatch.setenv("OPENROUTER_MODEL", MODEL)
    monkeypatch.setattr(chat, "get_tool_chat", llm.get_tool_chat)
    sent = []

    def forever(req, timeout):
        body = json.loads(req.data)
        sent.append(body)
        return FakeResponse(_tool_call("get_checks", {}) if "tools" in body else _final("done"))

    monkeypatch.setattr(llm.urllib.request, "urlopen", forever)
    r = client.post("/api/chat", json={"messages": MSG})
    assert r.status_code == 200 and r.json()["reply"] == "done", r.text
    assert len(sent) == llm.MAX_TOOL_STEPS + 1 and "tools" not in sent[-1]       # tools are withheld on the last round


def test_a_model_without_tool_support_still_answers(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test")
    monkeypatch.setenv("OPENROUTER_MODEL", MODEL)
    monkeypatch.setattr(chat, "get_tool_chat", llm.get_tool_chat)
    sent = []

    def picky(req, timeout):
        body = json.loads(req.data)
        sent.append(body)
        if "tools" in body:
            raise urllib.error.HTTPError(req.full_url, 400, "bad", {}, io.BytesIO(b'{"error": {"message": "model does not support tools"}}'))
        return FakeResponse(_final("plain answer"))

    monkeypatch.setattr(llm.urllib.request, "urlopen", picky)
    r = client.post("/api/chat", json={"messages": MSG})
    assert r.status_code == 200 and r.json()["reply"] == "plain answer" and "tools" not in sent[-1]


def test_a_real_provider_error_is_not_hidden_by_the_fallback(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test")
    monkeypatch.setenv("OPENROUTER_MODEL", MODEL)
    monkeypatch.setattr(chat, "get_tool_chat", llm.get_tool_chat)

    def down(req, timeout):
        raise urllib.error.HTTPError(req.full_url, 402, "pay", {}, io.BytesIO(b'{"error": {"message": "Insufficient credits"}}'))

    monkeypatch.setattr(llm.urllib.request, "urlopen", down)
    r = client.post("/api/chat", json={"messages": MSG})
    assert r.status_code == 503 and "402" in r.json()["detail"]


def test_anthropic_has_no_tool_loop_and_falls_back_to_plain(monkeypatch):
    monkeypatch.setenv("YORAITO_AI_PROVIDER", "anthropic")
    monkeypatch.setenv("YORAITO_AI_API_KEY", "sk-ant-test")
    assert llm.get_tool_chat() is None and llm.get_chat_call() is not None


def test_help_excerpts_reach_the_prompt_only_when_relevant(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test")
    monkeypatch.setenv("OPENROUTER_MODEL", MODEL)
    prompts = []
    monkeypatch.setattr(chat, "get_chat_call", lambda model_choice=None: (lambda system, msgs: prompts.append(system) or "ok"))
    ask = lambda q: client.post("/api/chat", json={"messages": [{"role": "user", "content": q}]}).json()
    how = ask("what does date too far apart mean?")
    assert chat.HELP_HEADER.strip() in prompts[-1] and "Date too far apart (date_mismatch)" in prompts[-1]
    assert any(s["kind"] == "help" and s["label"].startswith("Exceptions") for s in how["sources"])
    finance = ask("what is accrual accounting?")
    assert chat.HELP_HEADER.strip() not in prompts[-1] and not any(s["kind"] == "help" for s in finance["sources"])
    follow = client.post("/api/chat", json={"messages": [{"role": "user", "content": "how do I approve a run?"},
                                                         {"role": "assistant", "content": "Use the Sign-off tab."},
                                                         {"role": "user", "content": "and reject?"}]}).json()
    assert "Sign-off" in prompts[-1] and follow["reply"] == "ok"           # a short follow-up borrows the earlier question


def test_figures_not_in_the_data_are_flagged(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test")
    monkeypatch.setenv("OPENROUTER_MODEL", MODEL)
    _seed()
    assert client.post("/api/match").status_code == 200
    monkeypatch.setattr(chat, "get_chat_call", lambda model_choice=None: (lambda s, m: "The unknown deposit is 333.33 but the bank holds 9,999.99."))
    body = client.post("/api/chat", json={"messages": [{"role": "user", "content": "summarize"}]}).json()
    assert body["unverified"] == [9999.99]                                  # 333.33 is an open item in the snapshot, 9,999.99 is nowhere


def test_the_system_prompt_forbids_writing_and_guessing():
    p = chat.SYSTEM_PROMPT
    assert "never claim to have matched" in p and "call a tool" in p and "Never invent" in p
