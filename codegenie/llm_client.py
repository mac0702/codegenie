"""
LLM fallback — ONLY invoked when the free rule engine in rules.py finds no match.
Designed so the app runs perfectly well with LLM_PROVIDER=none and $0 spent.

Supported providers (set via env var LLM_PROVIDER):
  - "none"   : disabled. Rule engine misses are reported as low-confidence, no LLM call. DEFAULT.
  - "groq"   : free-tier fast inference on open models (https://console.groq.com)
  - "gemini" : Google Gemini free tier
  - "openrouter": access to several free open-weight models

You only need to set an API key for the provider you actually choose. Nothing here calls a paid model.
"""

import os
import json
import time
from typing import Optional

import httpx

from .models import WishResult, ProjectMap

LLM_PROVIDER = os.getenv("LLM_PROVIDER", "none").lower()
LLM_API_KEY = os.getenv("LLM_API_KEY", "")
LLM_TIMEOUT_SECONDS = float(os.getenv("LLM_TIMEOUT_SECONDS", 20))

PROVIDER_CONFIG = {
    "groq": {
        "url": "https://api.groq.com/openai/v1/chat/completions",
        "model": os.getenv("LLM_MODEL", "llama-3.1-8b-instant"),
    },
    "gemini": {
        "url": "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={key}",
        "model": os.getenv("LLM_MODEL", "gemini-2.0-flash"),
    },
    "openrouter": {
        "url": "https://openrouter.ai/api/v1/chat/completions",
        "model": os.getenv("LLM_MODEL", "meta-llama/llama-3.1-8b-instruct:free"),
    },
}

SYSTEM_PROMPT = """You are a diagnostic assistant for a developer tool called Code Genie.
You will be given a project map and an error log. The built-in rule engine found NO known match,
meaning this is likely a novel or project-specific issue.

Respond ONLY with valid JSON, no markdown fences, matching this exact shape:
{
  "root_cause": "<concise explanation, 1-3 sentences>",
  "confidence": <integer 0-100, be honest — most novel issues deserve 40-65, not 90+>,
  "affected_component": "<short label>",
  "fix_commands": ["<command or instruction>", "..."],
  "prevention_tip": "<one concrete, specific tip>"
}

If you cannot determine a plausible cause from the given context, set confidence below 40 and
say so plainly in root_cause rather than guessing confidently.
"""


def _build_user_prompt(log_text: str, project_map: ProjectMap) -> str:
    return json.dumps({
        "tech_stack": project_map.tech_stack,
        "dependencies": project_map.dependencies,
        "dev_dependencies": project_map.dev_dependencies,
        "warnings": project_map.warnings,
        "error_log_excerpt": (log_text or "")[:4000],  # keep cost/context bounded
    })


def _call_openai_style(url: str, model: str, system_prompt: str, user_prompt: str, extra_headers: dict) -> str:
    headers = {"Authorization": f"Bearer {LLM_API_KEY}", "Content-Type": "application/json", **extra_headers}
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        "temperature": 0.2,
        "max_tokens": 600,
    }
    resp = httpx.post(url, headers=headers, json=payload, timeout=LLM_TIMEOUT_SECONDS)
    resp.raise_for_status()
    data = resp.json()
    return data["choices"][0]["message"]["content"]


def _call_gemini(url_template: str, model: str, system_prompt: str, user_prompt: str) -> str:
    url = url_template.format(model=model, key=LLM_API_KEY)
    payload = {
        "contents": [{"parts": [{"text": system_prompt + "\n\n" + user_prompt}]}],
        "generationConfig": {"temperature": 0.2, "maxOutputTokens": 600},
    }
    resp = httpx.post(url, json=payload, timeout=LLM_TIMEOUT_SECONDS)
    resp.raise_for_status()
    data = resp.json()
    return data["candidates"][0]["content"]["parts"][0]["text"]


def _safe_parse_llm_json(raw: str) -> Optional[dict]:
    raw = raw.strip()
    # Strip accidental markdown fences defensively
    if raw.startswith("```"):
        raw = raw.strip("`")
        raw = raw.replace("json\n", "", 1) if raw.lower().startswith("json\n") else raw
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return None


def diagnose_with_llm(log_text: str, project_map: ProjectMap) -> Optional[WishResult]:
    if LLM_PROVIDER == "none" or not LLM_API_KEY:
        return None  # zero-cost default — caller handles the "no match" case

    if LLM_PROVIDER not in PROVIDER_CONFIG:
        return None

    cfg = PROVIDER_CONFIG[LLM_PROVIDER]
    user_prompt = _build_user_prompt(log_text, project_map)

    try:
        if LLM_PROVIDER == "groq":
            raw = _call_openai_style(cfg["url"], cfg["model"], SYSTEM_PROMPT, user_prompt, {})
        elif LLM_PROVIDER == "openrouter":
            raw = _call_openai_style(cfg["url"], cfg["model"], SYSTEM_PROMPT, user_prompt,
                                      {"HTTP-Referer": "https://codegenie.local", "X-Title": "Code Genie"})
        elif LLM_PROVIDER == "gemini":
            raw = _call_gemini(cfg["url"], cfg["model"], SYSTEM_PROMPT, user_prompt)
        else:
            return None
    except (httpx.HTTPError, KeyError, IndexError):
        return None  # fail closed — never crash the pipeline because the LLM call failed

    parsed = _safe_parse_llm_json(raw)
    if not parsed:
        return None

    try:
        return WishResult(
            matched_rule_id=None,
            root_cause=parsed["root_cause"],
            confidence=int(parsed["confidence"]),
            affected_component=parsed.get("affected_component"),
            fix_commands=parsed.get("fix_commands", []),
            prevention_tip=parsed.get("prevention_tip"),
            source="llm",
        )
    except (KeyError, ValueError, TypeError):
        return None


# --------------------------------------------------------------------------- #
# Tool-calling chat (used by the terminal agent in cli_agent.py)
# --------------------------------------------------------------------------- #
# The agent uses OpenAI-compatible function calling, which Groq and OpenRouter
# both support. (Gemini uses a different function-calling shape and is not yet
# wired up for the agent loop — pick groq/openrouter for the CLI agent.)
TOOL_CALLING_PROVIDERS = {"groq", "openrouter"}


class LLMConfigError(Exception):
    """Raised when the agent is started without a usable LLM provider/key."""


class LLMError(Exception):
    """Raised for runtime LLM failures (network, auth, rate limit, server) with a
    user-friendly, secret-free message. Never contains the API key."""


# Number of times to retry transient failures (429 rate limit, 5xx, timeouts).
LLM_MAX_RETRIES = int(os.getenv("LLM_MAX_RETRIES", 4))
# Generous default: a coding agent may emit a whole file's contents in a single
# write_file tool call, so a low cap would truncate generated files mid-content.
LLM_MAX_TOKENS = int(os.getenv("LLM_MAX_TOKENS", 4096))


def _friendly_http_error(status: int, body: str) -> str:
    """Map an HTTP status to a clear, secret-free explanation."""
    snippet = (body or "").strip()[:300]
    if status == 401:
        return ("Authentication failed (401). Your LLM_API_KEY is missing, invalid, or revoked. "
                "Double-check the key for your provider.")
    if status == 403:
        return "Access forbidden (403). The key may lack permission for this model."
    if status == 404:
        return f"Model or endpoint not found (404). Check LLM_MODEL. Details: {snippet}"
    if status == 429:
        return "Rate limit hit (429) and retries were exhausted. Wait a bit, or set a smaller/free model."
    if status == 400:
        return (f"The provider rejected the request (400). Often this means the conversation grew too long "
                f"for the model's context window — try /reset. Details: {snippet}")
    if 500 <= status < 600:
        return f"The LLM provider had a server error ({status}) and retries were exhausted. Try again shortly."
    return f"LLM request failed (HTTP {status}). Details: {snippet}"


def agent_provider_ready() -> tuple[bool, str]:
    """Return (ok, message) describing whether the agent can talk to an LLM."""
    if LLM_PROVIDER == "none":
        return False, (
            "LLM_PROVIDER is 'none'. The terminal agent needs a real provider. "
            "Set LLM_PROVIDER=groq (or openrouter) and LLM_API_KEY in your environment."
        )
    if LLM_PROVIDER not in TOOL_CALLING_PROVIDERS:
        return False, (
            f"LLM_PROVIDER='{LLM_PROVIDER}' does not support tool calling in the agent yet. "
            f"Supported: {sorted(TOOL_CALLING_PROVIDERS)}."
        )
    if not LLM_API_KEY:
        return False, f"LLM_API_KEY is not set for provider '{LLM_PROVIDER}'."
    return True, f"Using provider '{LLM_PROVIDER}' with model '{PROVIDER_CONFIG[LLM_PROVIDER]['model']}'."


def chat_with_tools(messages: list[dict], tools: list[dict]) -> dict:
    """
    Send a conversation + tool schemas to an OpenAI-compatible chat endpoint and
    return the raw assistant message dict (which may contain 'tool_calls').

    Retries transient failures (429 rate limits, 5xx, timeouts, connection
    errors) with exponential backoff, honouring a Retry-After header when the
    provider sends one. Raises:
      - LLMConfigError if no usable provider is configured.
      - LLMError (with a clear, secret-free message) on any unrecoverable failure.
    """
    ok, msg = agent_provider_ready()
    if not ok:
        raise LLMConfigError(msg)

    cfg = PROVIDER_CONFIG[LLM_PROVIDER]
    headers = {
        "Authorization": f"Bearer {LLM_API_KEY}",
        "Content-Type": "application/json",
    }
    if LLM_PROVIDER == "openrouter":
        headers["HTTP-Referer"] = "https://codegenie.local"
        headers["X-Title"] = "Code Genie CLI"

    payload = {
        "model": cfg["model"],
        "messages": messages,
        "tools": tools,
        "tool_choice": "auto",
        "temperature": 0.1,
        "max_tokens": LLM_MAX_TOKENS,
    }

    timeout = max(LLM_TIMEOUT_SECONDS, 60)
    last_error = "unknown error"

    for attempt in range(LLM_MAX_RETRIES + 1):
        try:
            resp = httpx.post(cfg["url"], headers=headers, json=payload, timeout=timeout)
        except (httpx.TimeoutException, httpx.TransportError) as e:
            # Network blip — retry. Never include headers/key in the message.
            last_error = f"network error contacting the provider ({type(e).__name__})"
            if attempt < LLM_MAX_RETRIES:
                time.sleep(_backoff_seconds(attempt))
                continue
            raise LLMError(f"Could not reach the LLM provider after {LLM_MAX_RETRIES + 1} attempts: {last_error}.")

        if resp.status_code == 200:
            try:
                data = resp.json()
                return data["choices"][0]["message"]
            except (json.JSONDecodeError, KeyError, IndexError):
                raise LLMError("The provider returned a response in an unexpected shape.")

        # Retry on rate limit and server errors; fail fast on client errors.
        if resp.status_code == 429 or 500 <= resp.status_code < 600:
            if attempt < LLM_MAX_RETRIES:
                retry_after = _parse_retry_after(resp.headers.get("Retry-After"))
                time.sleep(retry_after if retry_after is not None else _backoff_seconds(attempt))
                continue

        raise LLMError(_friendly_http_error(resp.status_code, resp.text))

    raise LLMError(f"LLM request failed after retries: {last_error}.")


def _backoff_seconds(attempt: int) -> float:
    """Exponential backoff: 1s, 2s, 4s, 8s ... capped at 30s."""
    return min(2.0 ** attempt, 30.0)


def _parse_retry_after(value: Optional[str]) -> Optional[float]:
    if not value:
        return None
    try:
        return max(0.0, float(value))
    except (TypeError, ValueError):
        return None
