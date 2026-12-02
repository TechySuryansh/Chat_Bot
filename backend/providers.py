"""Provider registry, configurable capability routing, and native event streams."""
import base64
import json
import os
import re
from dataclasses import asdict, dataclass
from urllib.parse import quote, urlsplit

import httpx

from backend.security import WorkspaceError


@dataclass(frozen=True)
class Provider:
    key: str
    display: str
    protocol: str
    base: str
    secret: str


PROVIDERS = (
    Provider("gemini", "Google Gemini", "gemini", "https://generativelanguage.googleapis.com/v1beta", "GEMINI_API_KEY"),
    Provider("openai", "OpenAI", "compatible", "https://api.openai.com/v1", "OPENAI_API_KEY"),
    Provider("anthropic", "Anthropic Claude", "anthropic", "https://api.anthropic.com/v1", "ANTHROPIC_API_KEY"),
    Provider("deepseek", "DeepSeek", "compatible", "https://api.deepseek.com/v1", "DEEPSEEK_API_KEY"),
    Provider("mistral", "Mistral", "compatible", "https://api.mistral.ai/v1", "MISTRAL_API_KEY"),
    Provider("xai", "xAI Grok", "compatible", "https://api.x.ai/v1", "XAI_API_KEY"),
    Provider("llama", "Meta Llama", "compatible", "", "LLAMA_API_KEY"),
    Provider("ollama", "Ollama", "compatible", "http://127.0.0.1:11434/v1", "OLLAMA_API_KEY"),
)
BY_PROVIDER = {provider.key: provider for provider in PROVIDERS}


@dataclass(frozen=True)
class Model:
    id: str
    label: str
    provider: str
    tier: str
    context: int | None = None
    vision: bool = False
    reasoning: bool = False
    tools: bool = False
    streaming: bool = True
    input_price: float | None = None
    output_price: float | None = None
    description: str = ""
    usage: str = ""

    @property
    def key(self):
        return f"{self.provider}:{self.id}"


def credentials(provider):
    secret = os.getenv(provider.secret, "")
    if provider.key == "gemini":
        secret = secret or os.getenv("GOOGLE_API_KEY", "") or os.getenv("LANGCHAIN_GEMINI_API_KEY", "")
    base = os.getenv(f"NEXA_{provider.key.upper()}_BASE_URL", provider.base).rstrip("/")
    parsed = urlsplit(base)
    local = parsed.hostname in {"127.0.0.1", "localhost", "::1"}
    if not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
        return "", ""
    if parsed.scheme != "https" and not (parsed.scheme == "http" and local):
        return "", ""
    if provider.key in {"llama", "ollama"} and local:
        return base, secret or "local"
    return (base, secret) if secret else ("", "")


def registry():
    gemini_model = os.getenv("NEXA_GEMINI_MODEL") or "gemini-3.5-flash-lite"
    standard_gemini = gemini_model == "gemini-3.5-flash-lite"
    models = [
        Model(gemini_model, "Gemini Flash-Lite" if standard_gemini else gemini_model,
              "gemini", "instant", vision=True, reasoning=True, tools=True,
              input_price=.30 if standard_gemini else None, output_price=2.50 if standard_gemini else None,
              description="Fast multimodal responses", usage="Daily chat, writing, and vision"),
        Model("deepseek-flash", "DeepSeek Flash", "deepseek", "thinking", context=1_000_000,
              reasoning=True, tools=True, description="Reasoning and coding", usage="Math and programming"),
        Model("deepseek-v4-pro", "DeepSeek Pro", "deepseek", "pro", context=1_000_000,
              reasoning=True, tools=True, description="Advanced reasoning", usage="Demanding analysis"),
    ]
    raw = os.getenv("NEXA_MODELS_JSON", "[]")
    try:
        configured = json.loads(raw)
        for data in configured[:60]:
            model = Model(**data)
            if (model.provider in BY_PROVIDER and isinstance(model.id, str)
                and re.fullmatch(r"[\w./:@-]{1,140}", model.id)
                and model.tier in {"instant", "thinking", "pro"}):
                models = [item for item in models if item.key != model.key]
                models.append(model)
    except (ValueError, TypeError, AttributeError, KeyError):
        pass
    return models


def catalog():
    models = registry()
    return {
        "models": [asdict(model) | {"key": model.key, "configured": bool(credentials(BY_PROVIDER[model.provider])[0]),
                                  "inputs": ["text", "image"] if model.vision else ["text"], "outputs": ["text"]}
                   for model in models],
        "providers": [
            {"key": info.key, "label": info.display, "credential": info.secret,
             "configured": bool(credentials(info)[0]),
             "registered_models": sum(model.provider == info.key for model in models)}
            for info in PROVIDERS
        ],
    }


def headers(provider, secret):
    if provider.protocol == "gemini":
        return {"x-goog-api-key": secret}
    if provider.protocol == "anthropic":
        return {"x-api-key": secret, "anthropic-version": "2023-06-01"}
    return {"Authorization": f"Bearer {secret}"}


def discover(key):
    if key not in BY_PROVIDER:
        raise WorkspaceError("Provider not found.", 404)
    provider = BY_PROVIDER[key]
    base, secret = credentials(provider)
    if not base:
        raise WorkspaceError("Configure the provider on the server.", 409)
    try:
        answer = httpx.get(base + "/models", headers=headers(provider, secret), timeout=8)
        answer.raise_for_status()
        payload = answer.json()
        return [item.get("id", item.get("name", "")) for item in payload.get("data", payload.get("models", []))][:100]
    except (httpx.HTTPError, ValueError, AttributeError):
        raise WorkspaceError("The provider did not return a model list.", 502) from None


def choose(message, preferred, images=False, research=False, budget=None, context=0):
    enabled = [m for m in registry() if m.streaming and credentials(BY_PROVIDER[m.provider])[0]]
    if images:
        enabled = [m for m in enabled if m.vision]
    if context:
        enabled = [m for m in enabled if m.context is None or m.context >= context]
    if budget is not None:
        enabled = [m for m in enabled if (
            m.input_price is not None and m.output_price is not None
            and ((max(context, 1) * m.input_price + 1800 * m.output_price) / 1_000_000) <= budget
        )]
    if preferred not in {"instant", "thinking", "pro", "auto"}:
        match = next((m for m in enabled if m.key == preferred), None)
        if not match:
            raise WorkspaceError("The selected model is unavailable or lacks the required capabilities.", 409)
        return [match]
    if not enabled:
        raise WorkspaceError("Configure a compatible model in Settings or set a compatible spending limit.", 503)
    if preferred == "auto":
        complex_prompt = research or len(message) > 850 or re.search(
            r"\b(prove|debug|algorithm|calculus|architecture|benchmark|derive|complexity|compare)\b",
            message, re.IGNORECASE,
        )
        preferred = "thinking" if complex_prompt else "instant"
    tier_rank = {"instant": 0, "thinking": 1, "pro": 2}
    if preferred == "thinking":
        enabled.sort(key=lambda model: (not model.reasoning, abs(tier_rank[preferred] - tier_rank[model.tier])))
    else:
        enabled.sort(key=lambda model: (abs(tier_rank[preferred] - tier_rank[model.tier]), model.input_price or 0))
    return enabled[:1] if budget is not None else enabled[:2]


def _events(response):
    for line in response.iter_lines():
        if line.startswith("data: "):
            payload = line[6:]
            if payload == "[DONE]":
                return
            yield json.loads(payload)


def _image_content(images, protocol):
    for mime, blob in images:
        data = base64.b64encode(blob).decode()
        if protocol == "gemini":
            yield {"inlineData": {"mimeType": mime, "data": data}}
        elif protocol == "anthropic":
            yield {"type": "image", "source": {"type": "base64", "media_type": mime, "data": data}}
        else:
            yield {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{data}"}}


def model_stream(model, system, messages, images=(), effort="medium"):
    provider = BY_PROVIDER[model.provider]
    base, secret = credentials(provider)
    protocol = provider.protocol
    configuration = {"model": model.id, "stream": True}
    sent = [dict(role=item["role"], content=item["text"]) for item in messages]
    if not sent or sent[-1]["role"] != "user":
        raise WorkspaceError("A user message is required.", 400)
    image_parts = list(_image_content(images, protocol))

    if protocol == "gemini":
        contents = [
            {"role": "model" if item["role"] == "assistant" else "user", "parts": [{"text": item["content"]}]}
            for item in sent
        ]
        contents[-1]["parts"] += image_parts
        generation = {"maxOutputTokens": 1800}
        if model.reasoning and model.tier != "instant":
            generation["thinkingConfig"] = {"thinkingLevel": {"extra-high": "high"}.get(effort, effort).upper()}
        configuration = {"systemInstruction": {"parts": [{"text": system}]},
                         "contents": contents, "generationConfig": generation}
        model_id = model.id.removeprefix("models/")
        url = f"{base}/models/{quote(model_id, safe='')}:streamGenerateContent?alt=sse"
    elif protocol == "anthropic":
        if image_parts:
            sent[-1]["content"] = [{"type": "text", "text": sent[-1]["content"]}, *image_parts]
        configuration.update(system=system, messages=sent, max_tokens=1800)
        url = base + "/messages"
    else:
        if image_parts:
            sent[-1]["content"] = [{"type": "text", "text": sent[-1]["content"]}, *image_parts]
        configuration.update(messages=[{"role": "system", "content": system}, *sent], max_completion_tokens=1800)
        if provider.key == "openai":
            configuration["stream_options"] = {"include_usage": True}
            if model.reasoning:
                configuration["reasoning_effort"] = {"extra-high": "xhigh"}.get(effort, effort)
        else:
            configuration["max_tokens"] = configuration.pop("max_completion_tokens")
        if provider.key == "deepseek" and model.reasoning:
            configuration.update(thinking={"type": "enabled"}, reasoning_effort="max" if effort in {"high", "extra-high"} else "high")
        url = base + "/chat/completions"

    with httpx.stream("POST", url, headers=headers(provider, secret), json=configuration,
                      timeout=httpx.Timeout(35, connect=8)) as response:
        response.raise_for_status()
        for data in _events(response):
            if data.get("error") or data.get("type") == "error":
                raise WorkspaceError("The model returned a generation error.", 502)
            if protocol == "gemini":
                usage = data.get("usageMetadata", {})
                for candidate in data.get("candidates", [])[:1]:
                    for part in candidate.get("content", {}).get("parts", []):
                        if part.get("text") and not part.get("thought", False):
                            yield {"text": part["text"]}
                if usage:
                    yield {"input": usage.get("promptTokenCount", 0), "output": usage.get("candidatesTokenCount", 0)}
            elif protocol == "anthropic":
                delta = data.get("delta", {})
                if delta.get("type") == "text_delta" and delta.get("text"):
                    yield {"text": delta["text"]}
                usage = data.get("usage", data.get("message", {}).get("usage", {}))
                if usage:
                    yield {key: usage[f"{key}_tokens"] for key in ("input", "output") if f"{key}_tokens" in usage}
            else:
                for choice in data.get("choices", [])[:1]:
                    if text := choice.get("delta", {}).get("content"):
                        yield {"text": text}
                if usage := data.get("usage"):
                    yield {"input": usage.get("prompt_tokens", 0), "output": usage.get("completion_tokens", 0)}
