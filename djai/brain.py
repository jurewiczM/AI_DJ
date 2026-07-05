"""LLM providers for the brain - one `pick_json(system, prompt, schema) -> dict` seam.

The music director (selector.py) and the radio host (host.py) both need a model
to return strict JSON. This module hides which company's model does it behind a
single call, mirroring tts.py's `create(cfg)` factory so the whole surface is
pluggable from config.

Providers (config `[brain] provider`, default "auto"):

  anthropic   Claude via the official SDK (ANTHROPIC_API_KEY) - the default
  openai      OpenAI /v1/chat/completions (OPENAI_API_KEY) - or ANY
              OpenAI-compatible server via `[brain] base_url` (LM Studio,
              Ollama, vLLM, ...), where a key is optional
  groq        Groq's OpenAI-compatible endpoint (GROQ_API_KEY) - fast + free tier
  xai         xAI Grok, OpenAI-compatible (XAI_API_KEY)
  mistral     Mistral, OpenAI-compatible (MISTRAL_API_KEY)
  gemini      Google Gemini generateContent (GOOGLE_API_KEY)
  auto        first provider whose key is present: anthropic -> openai ->
              groq -> gemini -> xai -> mistral

Every provider returns a parsed dict conforming to the given JSON schema, or
raises. Callers (LLMSelector, Host) catch and fall back to heuristics/templates
so the music never stops - a missing or broken brain is never fatal.
"""

from __future__ import annotations

import json
import os
import urllib.request

# Per-provider presets for the OpenAI-compatible transport: the base URL, the
# env var holding the key, a sensible default model, and whether the endpoint
# accepts response_format json_schema (else we fall back to json_object).
OPENAI_PROVIDERS = {
    "openai": {
        "base_url": "https://api.openai.com/v1",
        "env": "OPENAI_API_KEY",
        "model": "gpt-4o-mini",
        "schema": True,
    },
    "groq": {
        "base_url": "https://api.groq.com/openai/v1",
        "env": "GROQ_API_KEY",
        "model": "llama-3.3-70b-versatile",
        "schema": False,
    },
    "xai": {
        "base_url": "https://api.x.ai/v1",
        "env": "XAI_API_KEY",
        "model": "grok-2-latest",
        "schema": False,
    },
    "mistral": {
        "base_url": "https://api.mistral.ai/v1",
        "env": "MISTRAL_API_KEY",
        "model": "mistral-large-latest",
        "schema": False,
    },
}

ANTHROPIC_DEFAULT_MODEL = "claude-opus-4-8"
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta"
GEMINI_DEFAULT_MODEL = "gemini-2.0-flash"

# Preference order when provider = "auto": whichever key we find first wins.
AUTO_ORDER = ["anthropic", "openai", "groq", "gemini", "xai", "mistral"]


def _schema_hint(schema: dict) -> str:
    """A compact schema instruction embedded in the prompt as a universal fallback.

    Native structured-output modes vary across providers, and some local
    servers ignore them, so stating the contract in the prompt keeps even a
    minimal endpoint parseable.
    """
    return (
        "Respond with a single JSON object, no prose or code fences, matching "
        f"this schema: {json.dumps(schema)}"
    )


def _loads(text: str) -> dict:
    """Parse a model reply into a dict, tolerating stray code fences/whitespace."""
    text = text.strip()
    if text.startswith("```"):
        text = text.split("```")[1] if "```" in text[3:] else text[3:]
        text = text.removeprefix("json").strip()
    return json.loads(text)


class AnthropicBrain:
    """Claude via the official SDK's strict json_schema structured output.

    Keeps the exact request the codebase used before this abstraction existed,
    so an injected `client` (tests) and prompt caching behave identically.
    """

    def __init__(self, model: str | None = None, client=None):
        self.name = "anthropic"
        self.model = model or os.environ.get("DJAI_MODEL") or ANTHROPIC_DEFAULT_MODEL
        if client is not None:
            self.client = client
        else:
            import anthropic  # deferred: optional at runtime

            self.client = anthropic.Anthropic()

    def pick_json(self, system: str, prompt: str, schema: dict, max_tokens: int = 1024) -> dict:
        response = self.client.messages.create(
            model=self.model,
            max_tokens=max_tokens,
            system=system,
            output_config={"format": {"type": "json_schema", "schema": schema}},
            messages=[{"role": "user", "content": prompt}],
        )
        if response.stop_reason not in ("end_turn", "stop_sequence"):
            raise ValueError(f"unexpected stop_reason {response.stop_reason!r}")
        text = next(b.text for b in response.content if b.type == "text")
        return _loads(text)


class OpenAIBrain:
    """Any OpenAI-compatible `/chat/completions` endpoint.

    Covers OpenAI itself, Groq, xAI, Mistral and self-hosted servers (LM Studio,
    Ollama, vLLM, ...) - they all take the same request. `use_schema` picks the
    native structured-output mode; either way the schema is also stated in the
    prompt so weaker endpoints still return valid JSON.
    """

    def __init__(self, name: str, base_url: str, model: str,
                 api_key: str | None, use_schema: bool = False):
        self.name = name
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.api_key = api_key  # optional: local servers usually need none
        self.use_schema = use_schema

    def pick_json(self, system: str, prompt: str, schema: dict, max_tokens: int = 1024) -> dict:
        body = {
            "model": self.model,
            "max_tokens": max_tokens,
            "temperature": 0.7,
            "messages": [
                {"role": "system", "content": f"{system}\n\n{_schema_hint(schema)}"},
                {"role": "user", "content": prompt},
            ],
        }
        if self.use_schema:
            body["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": "reply", "strict": True, "schema": schema},
            }
        else:
            body["response_format"] = {"type": "json_object"}

        headers = {"Content-Type": "application/json", "User-Agent": "djai"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        req = urllib.request.Request(
            f"{self.base_url}/chat/completions", data=json.dumps(body).encode(), headers=headers
        )
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = json.loads(resp.read())
        return _loads(data["choices"][0]["message"]["content"])


class GeminiBrain:
    """Google Gemini via generateContent with a responseSchema.

    Gemini's schema dialect rejects `additionalProperties`, so it is stripped;
    the prompt hint carries the full contract regardless.
    """

    def __init__(self, model: str | None = None, api_key: str | None = None):
        self.name = "gemini"
        self.model = model or GEMINI_DEFAULT_MODEL
        self.api_key = api_key or os.environ.get("GOOGLE_API_KEY")
        if not self.api_key:
            raise RuntimeError("GOOGLE_API_KEY is not set")

    @staticmethod
    def _clean(schema):
        if isinstance(schema, dict):
            return {k: GeminiBrain._clean(v) for k, v in schema.items()
                    if k != "additionalProperties"}
        if isinstance(schema, list):
            return [GeminiBrain._clean(v) for v in schema]
        return schema

    def pick_json(self, system: str, prompt: str, schema: dict, max_tokens: int = 1024) -> dict:
        body = {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {
                "responseMimeType": "application/json",
                "responseSchema": self._clean(schema),
                "maxOutputTokens": max_tokens,
            },
        }
        req = urllib.request.Request(
            f"{GEMINI_URL}/models/{self.model}:generateContent?key={self.api_key}",
            data=json.dumps(body).encode(),
            headers={"Content-Type": "application/json", "User-Agent": "djai"},
        )
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = json.loads(resp.read())
        text = data["candidates"][0]["content"]["parts"][0]["text"]
        return _loads(text)


def _resolve_auto(cfg) -> str | None:
    """Pick a provider by which key is available; None means no brain."""
    for name in AUTO_ORDER:
        if name == "anthropic" and (getattr(cfg, "anthropic_key", None)
                                    or os.environ.get("ANTHROPIC_API_KEY")):
            return "anthropic"
        if name == "gemini" and (getattr(cfg, "google_key", None)
                                 or os.environ.get("GOOGLE_API_KEY")):
            return "gemini"
        if name in OPENAI_PROVIDERS and os.environ.get(OPENAI_PROVIDERS[name]["env"]):
            return name
    return None


def create_brain(cfg):
    """Build the configured LLM brain; None means none is available (heuristics only).

    Raises with an actionable message when a provider is explicitly requested
    but can't start (missing key, missing base_url).
    """
    provider = (getattr(cfg, "brain_provider", None) or "auto").lower()
    model = getattr(cfg, "model", None)
    base_url = getattr(cfg, "brain_base_url", None)

    if provider == "auto":
        resolved = _resolve_auto(cfg)
        if resolved is None:
            # A bare base_url (local server) is a valid "auto" target too.
            if base_url:
                provider = "local"
            else:
                return None
        else:
            provider = resolved

    if provider == "anthropic":
        return AnthropicBrain(model=model)
    if provider == "gemini":
        return GeminiBrain(model=model, api_key=getattr(cfg, "google_key", None))
    if provider in OPENAI_PROVIDERS:
        preset = OPENAI_PROVIDERS[provider]
        key = os.environ.get(preset["env"])
        if not key and not base_url:
            raise RuntimeError(f"{preset['env']} is not set")
        return OpenAIBrain(provider, base_url or preset["base_url"],
                           model or preset["model"], key, use_schema=preset["schema"])
    if provider in ("local", "openai_compat", "compat"):
        if not base_url:
            raise ValueError(
                'brain provider "local" needs [brain] base_url '
                '(e.g. "http://localhost:11434/v1")'
            )
        return OpenAIBrain("local", base_url, model or "local-model",
                           os.environ.get("OPENAI_API_KEY"), use_schema=False)

    raise ValueError(
        f"unknown brain provider {provider!r} "
        "(anthropic|openai|groq|xai|mistral|gemini|local|auto)"
    )
