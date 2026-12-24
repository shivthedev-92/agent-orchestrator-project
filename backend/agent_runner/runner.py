"""Agent runner — executed inside a Docker container per agent step."""
import json
import os
import sys
import time

import anthropic
import httpx


OPENAI_URL = "https://api.openai.com/v1/chat/completions"


def main():
    payload = json.loads(sys.stdin.read())

    provider = payload.get("provider", "anthropic")
    model = payload.get("model", "claude-opus-5-5")
    system_prompt = payload.get("system_prompt", "")
    messages = payload.get("messages")
    temperature = payload.get("temperature", 0.4)
    max_tokens = payload.get("max_tokens", 2048)
    api_key = payload.get("api_key", "")

    t0 = time.monotonic()

    try:
        if provider == "openai":
            result = _call_openai(api_key, model, system_prompt, messages, temperature, max_tokens)
        elif provider == "anthropic":
            result = _call_anthropic(api_key, model, system_prompt, messages, max_tokens)
        elif provider == "opencode":
            result = _call_opencode(api_key, model, system_prompt, messages, temperature, max_tokens)
        else:
            result = {"content": f"[{provider}] Unknown provider. Using simulation.", "tokens": 0}

        latency = int((time.monotonic() - t0) * 1000)
        result["latency_ms"] = latency
        print(json.dumps(result))
        sys.exit(0)

    except Exception as e:
        latency = int((time.monotonic() - t0) * 1000)
        print(json.dumps({"content": None, "error": str(e), "tokens": 0, "latency_ms": latency}))
        sys.exit(1)


def _call_openai(api_key, model, system_prompt, messages, temperature, max_tokens):
    if not api_key:
        return {"content": None, "error": "No API key configured for openai."}
    msgs = [{"role": "system", "content": system_prompt}]
    if messages:
        msgs.extend(messages)
    resp = httpx.post(
        OPENAI_URL,
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        json={"model": model, "messages": msgs, "temperature": temperature, "max_tokens": max_tokens},
        timeout=120,
    )
    resp.raise_for_status()
    data = resp.json()
    choice = data["choices"][0]
    return {"content": choice["message"]["content"], "tokens": data.get("usage", {}).get("total_tokens", 0)}


def _call_anthropic(api_key, model, system_prompt, messages, max_tokens):
    if not api_key:
        return {"content": None, "error": "No API key configured for anthropic."}
    msgs = messages or [{"role": "user", "content": "Run the agent workflow."}]
    client = anthropic.Anthropic(api_key=api_key)
    response = client.beta.messages.create(
        model=model,
        max_tokens=max_tokens,
        system=system_prompt,
        messages=msgs,
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
    )
    tokens = response.usage.input_tokens + response.usage.output_tokens
    if response.stop_reason == "refusal":
        return {"content": None, "error": "Claude declined this request.", "tokens": tokens}
    content = "".join(b.text for b in response.content if b.type == "text")
    return {"content": content, "tokens": tokens}


def _call_opencode(api_key, model, system_prompt, messages, temperature, max_tokens):
    if not api_key:
        return {"content": f"[opencode/{model}] No key — simulated: {system_prompt[:80]}", "tokens": 0}
    base_url = os.environ.get("OPENCODE_BASE_URL", "https://api.opencode.ai/v1")
    msgs = [{"role": "system", "content": system_prompt}]
    if messages:
        msgs.extend(messages)
    try:
        resp = httpx.post(
            f"{base_url}/chat/completions",
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            json={"model": model or "default", "messages": msgs, "temperature": temperature, "max_tokens": max_tokens},
            timeout=120,
        )
        resp.raise_for_status()
        data = resp.json()
        choice = data["choices"][0]
        return {"content": choice["message"]["content"], "tokens": data.get("usage", {}).get("total_tokens", 0)}
    except Exception:
        return {"content": f"[opencode/{model}] Simulated: {system_prompt[:80]}", "tokens": 0}


if __name__ == "__main__":
    main()
