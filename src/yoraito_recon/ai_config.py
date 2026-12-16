"""AI provider settings saved on this computer.

The desktop app has no terminal to set environment variables, so the web UI can
store one provider configuration next to the Recon database. The API key is
write-only through the UI: status responses say whether a key is saved but
never return it. AI stays off until a provider is saved, or until the
``YORAITO_AI_*`` environment variables are set for CLI/MCP use.

Hosted use: when the administrator starts the app with ``OPENROUTER_API_KEY`` and ``OPENROUTER_MODEL`` set, AI is
*managed by the server*. Users just switch the assistant on; they never see or type a key, cannot change the provider or
key (saving settings is refused), and may only pick a model from an allow-list (``OPENROUTER_MODELS``). The key is never
sent to the browser.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

PROVIDERS = ("off", "ollama", "openai", "anthropic", "openrouter")
_DEFAULT_BASE = {
    "ollama": "http://localhost:11434/v1",
    "openai": "https://api.openai.com/v1",
    "anthropic": "https://api.anthropic.com",
    "openrouter": "https://openrouter.ai/api/v1",
}
_DEFAULT_MODEL = {
    "ollama": "",
    "openai": "gpt-4o-mini",
    "anthropic": "claude-sonnet-5-5",
    "openrouter": "",  # no default: a model must be chosen explicitly
}
# Extra models users may pick in the chat when OpenRouter is used (the key owner pays, so this is an allow-list).
# Empty by default: set OPENROUTER_MODELS to the model ids the server allows.
OPENROUTER_MODELS: list[str] = []
_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", "[::1]"}


def is_local_url(url: str) -> bool:
    try:
        host = (urlsplit(url.strip()).hostname or "").lower()
    except ValueError:
        return False
    return host in _LOCAL_HOSTS or host.startswith("127.")


def settings_path() -> Path:
    """Where the saved AI settings live (next to the Recon database by default)."""
    override = os.environ.get("YORAITO_AI_SETTINGS_FILE", "").strip()
    if override:
        return Path(override).expanduser()
    db = os.environ.get("YORAITO_DB_PATH", "").strip()
    if db:
        return Path(db).expanduser().parent / "ai-settings.json"
    return Path.home() / ".yoraito-recon" / "ai-settings.json"


def _read_raw() -> dict | None:
    path = settings_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        return {"provider": "off"}
    return data if isinstance(data, dict) else {"provider": "off"}


def _read_saved() -> dict | None:
    raw = _read_raw()
    if raw is None:
        return None
    provider = str(raw.get("provider") or "off").strip().lower()
    if provider == "openai-compatible":
        provider = "openai"
    if provider not in PROVIDERS:
        provider = "off"
    return {
        "provider": provider,
        "model": str(raw.get("model") or "").strip(),
        "base_url": str(raw.get("base_url") or "").strip(),
        "api_key": str(raw.get("api_key") or "").strip(),
    }


def managed_key() -> str:
    """The server-side OpenRouter key (OPENROUTER_API_KEY), or '' when AI is not server-managed."""
    return os.environ.get("OPENROUTER_API_KEY", "").strip()


def is_managed() -> bool:
    return bool(managed_key())


def effective_settings() -> dict:
    """The provider configuration in force, merging saved settings with environment variables."""
    if is_managed():          # server-managed: the administrator's key and model win over anything saved locally
        model = os.environ.get("OPENROUTER_MODEL", "").strip()
        if not model:
            models = [m.strip() for m in os.environ.get("OPENROUTER_MODELS", "").split(",") if m.strip()]
            model = models[0] if models else ""
        configured = bool(model)
        return {"provider": "openrouter", "api_key": managed_key(), "base_url": _DEFAULT_BASE["openrouter"],
                "model": model, "source": "server", "configured": configured, "enabled": configured}
    saved = _read_saved()
    if saved is not None:
        provider = saved["provider"]
        api_key = saved["api_key"] or os.environ.get("YORAITO_AI_API_KEY", "").strip()
        model = saved["model"]
        base_url = saved["base_url"]
        source = "saved"
        if provider == "off":
            return {"provider": "off", "model": "", "base_url": "", "api_key": "", "source": source,
                    "configured": False, "enabled": False}
    else:
        provider = os.environ.get("YORAITO_AI_PROVIDER", "").strip().lower()
        api_key = os.environ.get("YORAITO_AI_API_KEY", "").strip()
        base_url = os.environ.get("YORAITO_AI_BASE_URL", "").strip()
        model = os.environ.get("YORAITO_AI_MODEL", "").strip()
        source = "environment"
        if not provider:
            if api_key.startswith("sk-ant-"):
                provider = "anthropic"
            elif api_key.startswith("sk-or-"):
                provider = "openrouter"
            elif api_key or base_url:
                provider = "openai"
            else:
                return {"provider": "off", "model": "", "base_url": "", "api_key": "", "source": "off",
                        "configured": False, "enabled": False}
    if provider in ("off", "none"):
        return {"provider": "off", "model": "", "base_url": "", "api_key": "", "source": source,
                "configured": False, "enabled": False}
    if provider not in _DEFAULT_BASE:
        return {"provider": "off", "model": "", "base_url": "", "api_key": "", "source": source,
                "configured": False, "enabled": False}
    resolved_base = _DEFAULT_BASE["openrouter"] if provider == "openrouter" else (base_url or _DEFAULT_BASE[provider])
    local = is_local_url(resolved_base)
    needs_key = provider in ("anthropic", "openrouter") or (provider == "openai" and not local)
    resolved_model = model or _DEFAULT_MODEL[provider]
    configured = bool(api_key) if needs_key else True
    if provider == "openrouter" and not resolved_model:
        configured = False
    return {
        "provider": provider,
        "model": resolved_model,
        "base_url": resolved_base,
        "api_key": api_key or ("local" if provider == "openai" and local else ""),
        "source": source,
        "configured": configured,
        "enabled": configured,
    }


def available_models() -> list[str]:
    """Models a user may pick in the chat (OpenRouter only; the other providers use one fixed model)."""
    cfg = effective_settings()
    if cfg["provider"] != "openrouter" or not cfg["enabled"]:
        return []
    raw = os.environ.get("OPENROUTER_MODELS", "")
    models = [m.strip() for m in raw.split(",") if m.strip()] or list(OPENROUTER_MODELS)
    base = cfg["model"]
    return ([base] if base else []) + [m for m in models if m and m != base]


def public_status() -> dict:
    cfg = effective_settings()
    provider = cfg["provider"]
    if cfg["source"] == "server":
        hint = ("AI is provided by this server. Nothing to set up." if cfg["configured"]
                else "The server needs OPENROUTER_MODEL set before the assistant can be used.")
    elif provider == "off":
        hint = "AI is off. Open AI settings to choose a provider."
    elif not cfg["configured"]:
        hint = (f"{provider} needs an API key and model. Open AI settings to add them." if provider == "openrouter"
                else f"{provider} needs an API key. Open AI settings to add it.")
    else:
        hint = None
    return {
        "configured": cfg["configured"],
        "provider": None if provider == "off" else provider,
        "model": cfg["model"],
        "base_url": cfg["base_url"] if provider in ("openai", "ollama") else "",
        "api_key_saved": bool(cfg["api_key"] and cfg["api_key"] != "local") and cfg["source"] != "server",
        "source": cfg["source"],
        "hint": hint,
        "providers": list(PROVIDERS),
        "managed": cfg["source"] == "server",
        "models": available_models(),
    }


def save_settings(provider: str, model: str = "", base_url: str = "", api_key: str = "",
                  clear_api_key: bool = False) -> dict:
    """Validate and store the provider settings. Raises ValueError for an unusable choice."""
    if is_managed():
        raise ValueError("AI is managed by the server administrator and cannot be changed here.")
    provider = (provider or "off").strip().lower()
    if provider == "openai-compatible":
        provider = "openai"
    if provider not in PROVIDERS:
        raise ValueError("Provider must be off, ollama, openai, anthropic or openrouter.")
    if provider == "off":
        _write({"provider": "off"})
        return public_status()

    model = (model or "").strip()
    base_url = (base_url or "").strip()
    if base_url:
        parts = urlsplit(base_url)
        if parts.scheme not in ("http", "https") or not parts.netloc:
            raise ValueError("Base URL must start with http:// or https:// and include a host.")
    if provider in ("anthropic", "openrouter"):
        base_url = ""  # these providers' endpoints are fixed; keys/models are the only settings
    resolved_base = base_url or _DEFAULT_BASE[provider]
    existing = _read_saved() or {}
    if clear_api_key:
        key = ""
    elif (api_key or "").strip():
        key = api_key.strip()
    elif existing.get("provider") == provider:
        key = existing.get("api_key", "")
    else:
        key = ""
    if provider == "ollama":
        key = ""
    if provider == "openai" and not key and not is_local_url(resolved_base):
        raise ValueError("OpenAI needs an API key unless the base URL is on this computer.")
    if provider == "anthropic" and not key:
        raise ValueError("Anthropic needs an API key.")
    if provider == "openrouter" and not key:
        raise ValueError("OpenRouter needs an API key.")
    if provider == "openrouter" and not model:
        raise ValueError("OpenRouter needs a model name.")
    _write({"provider": provider, "model": model, "base_url": base_url, "api_key": key,
            "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds")})
    return public_status()


def _write(payload: dict) -> None:
    path = settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, indent=2)
            fh.write("\n")
        os.replace(tmp, path)
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
