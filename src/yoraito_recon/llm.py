"""LLM client for AI summaries and explanations.

This is the ONLY place that decides which LLM is used (the CLI, web app and MCP
server all go through ``get_llm_call``).

**AI is off by default.** A provider is enabled either by the in-app **AI
settings** (saved in ``ai-settings.json`` next to the Recon database) or by
setting ``YORAITO_AI_*`` variables before starting the CLI/MCP server. A
running Ollama is never picked up silently.

Providers: local Ollama, OpenAI (and OpenAI-compatible: Ollama, vLLM, LM Studio),
Anthropic, OpenRouter (one key for many models; set ``OPENROUTER_API_KEY`` on the server and users never need a key). Calls use plain HTTP (``urllib``), so the desktop app needs no extra
SDK packages for any provider.

Server-managed OpenRouter (see ``ai_config``): ``OPENROUTER_API_KEY`` (required), ``OPENROUTER_MODEL`` (default model),
``OPENROUTER_MODELS`` (comma-separated models users may pick). These win over saved settings.

Environment variables (used when no settings are saved):
- YORAITO_AI_PROVIDER: "openai", "anthropic", "ollama", "openrouter" — required to enable AI
- YORAITO_AI_API_KEY: API key (not needed for Ollama)
- YORAITO_AI_BASE_URL: Base URL for OpenAI-compatible endpoints
- YORAITO_AI_MODEL: Model name. If unset: gpt-4o-mini (OpenAI) / claude-sonnet-5-5
  (Anthropic) / the first model installed in your local Ollama or OpenAI-compatible server
- YORAITO_AI_TIMEOUT: seconds to wait for a reply (default 120; local models can be slow)
- YORAITO_AI_PROBE_TTL: seconds a local-server listing stays cached (default 300)
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from typing import Callable
from urllib.parse import urlsplit

from . import ai_config

OLLAMA_URL = "http://localhost:11434"
LOCAL_HOST_HINTS = ("ollama", "localhost", "127.0.0.1")

# Per-session cache of local-server model listings, so the UI and repeated AI
# requests do not re-probe a local server on every call.
_models_cache: dict[str, tuple[float, list[str]]] = {}


def _probe_ttl() -> float:
    try:
        return float(os.environ.get("YORAITO_AI_PROBE_TTL", "300"))
    except ValueError:
        return 300.0


def _timeout() -> float:
    try:
        return float(os.environ.get("YORAITO_AI_TIMEOUT", "120"))
    except ValueError:
        return 120.0


def _is_local(base_url: str) -> bool:
    return any(hint in base_url.lower() for hint in LOCAL_HOST_HINTS)


def _fetch_json(url: str, timeout: float = 2):
    with urllib.request.urlopen(url, timeout=timeout) as resp:
        return json.loads(resp.read())


def _post_json(url: str, body: dict, headers: dict | None = None) -> dict:
    """A small JSON POST over plain HTTP, with a readable error when the provider refuses."""
    request = urllib.request.Request(
        url, data=json.dumps(body).encode("utf-8"), method="POST",
        headers={"Content-Type": "application/json", **(headers or {})})
    try:
        with urllib.request.urlopen(request, timeout=_timeout()) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        detail = ""
        try:
            detail = error.read().decode("utf-8", "replace").strip()[:300]
        except Exception:
            pass
        raise RuntimeError(f"HTTP {error.code}: {detail or error.reason}") from None
    except urllib.error.URLError as error:
        raise RuntimeError(f"Could not reach {url}: {error.reason}") from None


def list_local_models(base_url: str) -> list[str]:
    """Names of models served at a local Ollama / OpenAI-compatible endpoint ([] if unreachable).

    Results are cached per session (``YORAITO_AI_PROBE_TTL``, default 300 s) so a slow
    or absent local server is probed at most once per TTL window.
    """
    now = time.monotonic()
    cached = _models_cache.get(base_url)
    if cached and now - cached[0] < _probe_ttl():
        return cached[1]
    root = base_url.rstrip("/")
    ollama_root = root[:-3] if root.endswith("/v1") else root
    models: list[str] = []
    try:  # Ollama's native listing
        models = [m["name"] for m in _fetch_json(f"{ollama_root}/api/tags").get("models", [])]
    except Exception:
        try:  # OpenAI-compatible listing (vLLM, LM Studio, ...)
            models = [m["id"] for m in _fetch_json(f"{root}/models").get("data", [])]
        except Exception:
            models = []
    _models_cache[base_url] = (now, models)
    return models


def _local_model(base_url: str, fallback: str) -> str:
    """First installed model on a local server, so we never ask for one that isn't there."""
    models = list_local_models(base_url)
    return models[0] if models else fallback


def get_llm_call() -> Callable[[str, str], str] | None:
    """Create an LLM call function from the saved AI settings or environment variables.

    Returns None unless the user explicitly configured a provider (AI is off by
    default: no saved provider, no LLM — even if a local Ollama is running).
    """
    cfg = ai_config.effective_settings()
    if not cfg["enabled"]:
        return None
    provider = cfg["provider"]
    api_key = cfg["api_key"]
    base_url = cfg["base_url"]
    model = cfg["model"]

    if provider == "anthropic":
        return _make_anthropic_call(api_key, model or "claude-sonnet-5-5", base_url)
    elif provider == "ollama":
        base_url = base_url or f"{OLLAMA_URL}/v1"
        model = model or _local_model(base_url, "llama3.2")
        return _make_openai_call(api_key or "ollama", base_url, model)  # Ollama ignores the key
    elif provider == "openai":
        base_url = base_url or "https://api.openai.com/v1"
        if not model:
            model = _local_model(base_url, "gpt-4o-mini") if _is_local(base_url) else "gpt-4o-mini"
        return _make_openai_call(api_key, base_url, model)
    elif provider == "openrouter":
        return _make_openai_call(api_key, base_url, model, _OPENROUTER_HEADERS)
    return None


# OpenRouter shows these in its dashboard; they carry no user data.
_OPENROUTER_HEADERS = {"HTTP-Referer": "https://github.com/YoraitoAI/yoraito-recon", "X-Title": "yoraito-recon"}


def get_chat_call(model_choice: str | None = None) -> Callable[[str, list[dict]], str] | None:
    """A multi-turn chat function ``(system_prompt, [{"role", "content"}, ...]) -> reply``, or None when AI is off.

    ``model_choice`` overrides the configured model; the caller must have checked it against
    ``ai_config.available_models()`` (so users can only pick what the administrator allows).
    """
    cfg = ai_config.effective_settings()
    if not cfg["enabled"]:
        return None
    provider, api_key, base_url, model = cfg["provider"], cfg["api_key"], cfg["base_url"], cfg["model"]
    model = model_choice or model

    if provider == "anthropic":
        root = (base_url or "https://api.anthropic.com").rstrip("/")
        url = root + ("/messages" if root.endswith("/v1") else "/v1/messages")

        def anthropic_chat(system_prompt: str, messages: list[dict]) -> str:
            reply = _post_json(url, {"model": model or "claude-sonnet-5-5", "max_tokens": 1500,
                                     "system": system_prompt, "messages": messages},
                               {"x-api-key": api_key, "anthropic-version": "2023-06-01"})
            return "".join(b.get("text", "") for b in reply.get("content", []) if b.get("type") == "text")
        return anthropic_chat

    if provider == "ollama":
        base_url = base_url or f"{OLLAMA_URL}/v1"
        model = model or _local_model(base_url, "llama3.2")
        api_key = api_key or "ollama"
    elif provider == "openai":
        base_url = base_url or "https://api.openai.com/v1"
        if not model:
            model = _local_model(base_url, "gpt-4o-mini") if _is_local(base_url) else "gpt-4o-mini"
    url = _chat_completions_url(base_url)
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    if provider == "openrouter":
        headers.update(_OPENROUTER_HEADERS)

    def openai_chat(system_prompt: str, messages: list[dict]) -> str:
        reply = _post_json(url, {"model": model, "temperature": 0.3, "max_tokens": 1500,
                                 "messages": [{"role": "system", "content": system_prompt}, *messages]}, headers)
        try:
            return reply["choices"][0]["message"]["content"] or ""
        except (KeyError, IndexError, TypeError):
            err = reply.get("error") if isinstance(reply, dict) else None
            raise RuntimeError((err or {}).get("message") or "The AI provider sent an unexpected reply.") from None
    return openai_chat


def _chat_completions_url(base_url: str) -> str:
    root = base_url.rstrip("/")
    if root.endswith("/v1"):
        return root + "/chat/completions"
    if not urlsplit(root).path.strip("/"):
        return root + "/v1/chat/completions"
    return root + "/chat/completions"


def _make_openai_call(api_key: str, base_url: str, model: str, extra_headers: dict | None = None) -> Callable[[str, str], str]:
    """Create an OpenAI-compatible LLM call over HTTP (works in the packaged app without extra SDKs)."""
    url = _chat_completions_url(base_url)
    headers = {**({"Authorization": f"Bearer {api_key}"} if api_key else {}), **(extra_headers or {})}

    def llm_call(system_prompt: str, user_prompt: str) -> str:
        reply = _post_json(url, {
            "model": model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "temperature": 0.3,
            "max_tokens": 2000,
        }, headers)
        return (((reply.get("choices") or [{}])[0].get("message") or {}).get("content") or "")
    return llm_call


def _make_anthropic_call(api_key: str, model: str, base_url: str = "") -> Callable[[str, str], str]:
    """Create an Anthropic Messages API call over HTTP (no SDK needed)."""
    root = (base_url or "https://api.anthropic.com").rstrip("/")
    url = root + ("/messages" if root.endswith("/v1") else "/v1/messages")

    def llm_call(system_prompt: str, user_prompt: str) -> str:
        reply = _post_json(url, {
            "model": model,
            "max_tokens": 2000,
            "system": system_prompt,
            "messages": [{"role": "user", "content": user_prompt}],
        }, {"x-api-key": api_key, "anthropic-version": "2023-06-01"})
        return "".join(block.get("text", "") for block in reply.get("content", []) if block.get("type") == "text")
    return llm_call


def check_llm_available() -> dict:
    """Check which LLM providers are available and whether one is configured."""
    cfg = ai_config.effective_settings()
    models = list_local_models(OLLAMA_URL)
    return {
        "openai": True,
        "anthropic": True,
        "ollama": bool(models),
        "ollama_models": models,
        "configured": cfg["configured"],
        "enabled": cfg["enabled"],
        "provider": None if cfg["provider"] == "off" else cfg["provider"],
        "model": cfg["model"],
    }
