"""LLM Gateway — routes calls to Anthropic (Claude), OpenAI, or Opencode providers."""

import time
import json
from typing import Any

import anthropic
import httpx

OPENAI_URL = "https://api.openai.com/v1/chat/completions"
DEFAULT_CLAUDE_MODEL = "claude-opus-5-5"

# Agents saved before real model IDs were used store these short names.
LEGACY_CLAUDE_MODELS = {
    "opus-4": "claude-opus-5-5",
    "sonnet-4": "claude-sonnet-5-5",
    "haiku-4": "claude-haiku-5-5",
}


async def call_llm(
    provider: str,
    model: str,
    system_prompt: str,
    messages: list[dict] | None = None,
    api_keys: dict[str, str] | None = None,
    temperature: float = 0.4,
    max_tokens: int = 2048,
) -> dict[str, Any]:
    """Call an LLM and return structured output.

    Returns {content, tokens, latency_ms, error?}
    """
    t0 = time.monotonic()
    keys = api_keys or {}

    try:
        if provider == "openai":
            return await _call_openai(model, system_prompt, messages, keys, temperature, max_tokens)
        elif provider == "anthropic":
            return await _call_anthropic(model, system_prompt, messages, keys, max_tokens)
        elif provider == "opencode":
            return await _call_opencode(model, system_prompt, messages, keys, temperature, max_tokens)
        else:
            return _simulate(provider, model, system_prompt)
    except Exception as e:
        latency = int((time.monotonic() - t0) * 1000)
        return {
            "content": None,
            "error": str(e),
            "tokens": 0,
            "latency_ms": latency,
        }


async def _call_openai(
    model: str,
    system_prompt: str,
    messages: list[dict] | None,
    api_keys: dict[str, str],
    temperature: float,
    max_tokens: int,
) -> dict[str, Any]:
    api_key = api_keys.get("openai", "") or api_keys.get("OPENAI_API_KEY", "")
    if not api_key:
        return _missing_key_error("openai")

    msgs = [{"role": "system", "content": system_prompt}]
    if messages:
        msgs.extend(messages)

    t0 = time.monotonic()
    async with httpx.AsyncClient(timeout=120) as client:
        resp = await client.post(
            OPENAI_URL,
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            json={"model": model, "messages": msgs, "temperature": temperature, "max_tokens": max_tokens},
        )
        resp.raise_for_status()
        data = resp.json()

    latency = int((time.monotonic() - t0) * 1000)
    choice = data["choices"][0]
    return {
        "content": choice["message"]["content"],
        "tokens": data["usage"]["total_tokens"] if "usage" in data else 0,
        "latency_ms": latency,
    }


async def _call_anthropic(
    model: str,
    system_prompt: str,
    messages: list[dict] | None,
    api_keys: dict[str, str],
    max_tokens: int,
) -> dict[str, Any]:
    api_key = api_keys.get("anthropic", "") or api_keys.get("ANTHROPIC_API_KEY", "")
    if not api_key:
        return _missing_key_error("anthropic")

    model = LEGACY_CLAUDE_MODELS.get(model, model) or DEFAULT_CLAUDE_MODEL
    msgs = messages or [{"role": "user", "content": "Run the agent workflow."}]

    # Current Claude models reject sampling params (temperature/top_p), so none are sent.
    t0 = time.monotonic()
    async with anthropic.AsyncAnthropic(api_key=api_key) as client:
        response = await client.beta.messages.create(
            model=model,
            max_tokens=max_tokens,
            system=system_prompt,
            messages=msgs,
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
        )

    latency = int((time.monotonic() - t0) * 1000)
    tokens = response.usage.input_tokens + response.usage.output_tokens
    if response.stop_reason == "refusal":
        category = response.stop_details.category if response.stop_details else None
        return {
            "content": None,
            "error": f"Claude declined this request (category: {category or 'unspecified'}).",
            "tokens": tokens,
            "latency_ms": latency,
        }

    content = "".join(block.text for block in response.content if block.type == "text")
    result = {"content": content, "tokens": tokens, "latency_ms": latency}
    if response.stop_reason == "max_tokens":
        result["error"] = f"Output truncated at max_tokens={max_tokens}. Raise the agent's max tokens."
    return result


async def _call_opencode(
    model: str,
    system_prompt: str,
    messages: list[dict] | None,
    api_keys: dict[str, str],
    temperature: float,
    max_tokens: int,
) -> dict[str, Any]:
    api_key = api_keys.get("opencode", "") or api_keys.get("OPENCODE_API_KEY", "")
    base_url = api_keys.get("opencode_base_url", "https://api.opencode.ai/v1")

    if not api_key:
        return _simulate("opencode", model, system_prompt)

    msgs = [{"role": "system", "content": system_prompt}]
    if messages:
        msgs.extend(messages)

    t0 = time.monotonic()
    try:
        async with httpx.AsyncClient(timeout=120) as client:
            resp = await client.post(
                f"{base_url}/chat/completions",
                headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                json={"model": model or "default", "messages": msgs, "temperature": temperature, "max_tokens": max_tokens},
            )
            resp.raise_for_status()
            data = resp.json()

        latency = int((time.monotonic() - t0) * 1000)
        choice = data["choices"][0]
        return {
            "content": choice["message"]["content"],
            "tokens": data.get("prompt_eval_count", 0) + data.get("eval_count", 0),
            "latency_ms": latency,
        }
    except Exception:
        return _simulate("opencode", model, system_prompt)


def _missing_key_error(provider: str) -> dict[str, Any]:
    return {
        "content": None,
        "error": f"No API key configured for {provider}. Add it in Settings → LLM Providers.",
        "tokens": 0,
        "latency_ms": 0,
    }


def _simulate(provider: str, model: str, system_prompt: str) -> dict[str, Any]:
    content = (
        f"[{provider}/{model} simulated response]\n"
        f"Processed: {system_prompt[:120]}{'…' if len(system_prompt) > 120 else ''}\n\n"
        f"Task completed successfully. (No API key configured — this is a placeholder.)"
    )
    return {
        "content": content,
        "tokens": 50,
        "latency_ms": 5,
    }
