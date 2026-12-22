"""
app/ai/providers/ollama.py — Local LLM provider (Ollama).

WHY THIS EXISTS
  Groq/Gemini/OpenRouter are third parties: every /fix ships your source code
  off-box. For private or regulated repos that is unacceptable data egress.
  Ollama runs the model on hardware you control, so code never leaves your
  infrastructure. Enable it and (optionally) pin the router to local-only mode
  so NO cloud provider is ever contacted — see app/ai/router.py.

CONFIG (env)
  OLLAMA_HOST   Base URL of the Ollama server, e.g. http://localhost:11434
                (unset → provider is inactive; router skips it).
  OLLAMA_MODEL  Model tag, default "llama3.1:8b".

PRIVACY GUARANTEE
  cost_usd is always 0 and no usage is reported to any external service. The
  only network call is to OLLAMA_HOST, which you own.
"""

from app.core.redaction import redact_secrets
import logging
import os

import requests as http_requests

import app.ai.circuit_breaker as cb
from app.ai.providers.base import (
    LLMProvider,
    LLMResponse,
    client_error_detail,
    truncated_error,
    was_cut_off,
)

log = logging.getLogger(__name__)

DEFAULT_MODEL = "llama3.1:8b"
OLLAMA_MODEL_ENV = "OLLAMA_MODEL"


def ollama_model() -> str:
    """Read per call, like the other providers: it was captured at import, so
    changing OLLAMA_MODEL needed a restart the docs never mentioned."""
    return os.environ.get(OLLAMA_MODEL_ENV, "").strip() or DEFAULT_MODEL


def is_configured() -> bool:
    """True if an Ollama host is configured — router uses this to skip it cleanly."""
    return bool(os.environ.get("OLLAMA_HOST", "").strip())


class OllamaProvider(LLMProvider):
    def __init__(self, model: str = "", min_timeout: int = 120):
        self._pinned = model
        # Local inference on CPU can be slow, so review-sized calls get at
        # least this long. The triage gate passes 0: GATEKEEPER_TIMEOUT is
        # documented as how long the PR handler waits for it, and this floor
        # turned a configured 8 seconds into 120.
        self._min_timeout = min_timeout

    @property
    def _model(self) -> str:
        # Per call: the router caches this provider for the process lifetime.
        return self._pinned or ollama_model()

    @property
    def provider_key(self) -> str:
        return "ollama"

    @property
    def model_name(self) -> str:
        return self._model

    def call_raw(
        self,
        system: str,
        user: str,
        max_tokens: int,
        temperature: float,
        timeout: int,
    ) -> LLMResponse:
        breaker = cb.get_breaker(self.provider_key)
        if not breaker.is_available():
            return LLMResponse(
                text="",
                provider="ollama",
                model=self._model,
                error=f"Circuit OPEN for {self._model}",
            )

        host = os.environ.get("OLLAMA_HOST", "").strip().rstrip("/")
        if not host:
            return LLMResponse(
                text="",
                provider="ollama",
                model=self._model,
                error="OLLAMA_HOST not set",
            )

        body = {
            "model": self._model,
            "stream": False,
            "options": {
                "temperature": temperature,
                "num_predict": max_tokens,
            },
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
        }

        try:
            # Local inference on CPU can be slow — give it more headroom.
            # nosec B113 — a timeout IS set; bandit cannot evaluate max(...).
            r = http_requests.post(  # nosec B113
                f"{host}/api/chat", json=body, timeout=max(timeout, self._min_timeout)
            )

            try:
                status = int(r.status_code)
            except (TypeError, ValueError):
                status = 0
            if status >= 500:
                breaker.record_failure(f"server_error_{status}")
                return LLMResponse(
                    text="",
                    provider="ollama",
                    model=self._model,
                    error=f"Server error {status}",
                )

            # A 4xx is configuration, not an outage: Ollama answers a model that
            # was never pulled with 404 "model 'x' not found". That used to go
            # through raise_for_status into the generic handler and charge the
            # breaker, so three requests opened the circuit and the error read
            # like a crashed server instead of "run `ollama pull`".
            if 400 <= status < 500:
                detail = client_error_detail(
                    r, status, self._model, "OLLAMA_HOST", OLLAMA_MODEL_ENV
                )
                log.error(f"ollama.configuration_error status={status} model={self._model}")
                return LLMResponse(
                    text="",
                    provider="ollama",
                    model=self._model,
                    error=detail,
                )

            r.raise_for_status()
            data = r.json()

            # Ollama /api/chat → {"message": {"content": "..."}, "prompt_eval_count", "eval_count"}
            text = (data.get("message") or {}).get("content") or ""
            p_tok = int(data.get("prompt_eval_count", 0) or 0)
            c_tok = int(data.get("eval_count", 0) or 0)

            breaker.record_success()
            return LLMResponse(
                text=text,
                provider="ollama",
                model=self._model,
                prompt_tokens=p_tok,
                completion_tokens=c_tok,
                total_tokens=p_tok + c_tok,
                cost_usd=0.0,  # local — always free, always private
                error=truncated_error(max_tokens) if was_cut_off(data.get("done_reason")) else None,
            )

        except http_requests.exceptions.Timeout:
            breaker.record_failure("timeout")
            return LLMResponse(
                text="",
                provider="ollama",
                model=self._model,
                error="Local inference timed out — model too large or host overloaded",
            )
        except http_requests.exceptions.ConnectionError:
            breaker.record_failure("connection")
            return LLMResponse(
                text="",
                provider="ollama",
                model=self._model,
                error=redact_secrets(f"Cannot reach Ollama at {host} — is it running?"),
            )
        except Exception as e:
            breaker.record_failure(redact_secrets(str(e))[:60])
            return LLMResponse(
                text="",
                provider="ollama",
                model=self._model,
                error=redact_secrets(str(e))[:200],
            )
