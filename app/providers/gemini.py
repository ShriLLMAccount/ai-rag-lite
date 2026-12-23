"""Google Gemini Developer API provider using stdlib HTTPS."""

from __future__ import annotations

import http.client
import json
import re
import socket
import urllib.error
import urllib.request
from typing import Any, Callable

from app.services.citations import citation_labels
from app.auth import redact_secrets
from app.config import MAX_PROVIDER_RESPONSE_BYTES
from app.providers.base import (
    InferenceProvider,
    InferenceRequest,
    InferenceResponse,
    ProviderAuthError,
    ProviderConfigError,
    ProviderNetworkError,
    ProviderRateLimitError,
    ProviderResponseError,
    ProviderStatus,
    ProviderTimeoutError,
)

_MODEL_NAME_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
_GEMINI_API_BASE = "https://generativelanguage.googleapis.com/v1beta/models"


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Reject HTTP redirects to prevent credential leakage or scheme downgrade."""

    def redirect_request(
        self, req: urllib.request.Request, fp: Any, code: int, msg: str, headers: Any, newurl: str
    ) -> None:
        raise ProviderResponseError("HTTP redirect blocked from inference endpoint.")


class GeminiProvider(InferenceProvider):
    """Calls the Gemini Developer API generateContent endpoint over HTTPS."""

    name = "gemini"
    display_name = "Google Gemini API"
    is_external = True

    def __init__(
        self,
        *,
        api_key: str,
        model: str,
        max_response_bytes: int = MAX_PROVIDER_RESPONSE_BYTES,
        transport: Callable[[urllib.request.Request, float], Any] | None = None,
    ) -> None:
        self._api_key = (api_key or "").strip()
        self._model = (model or "").strip()
        self._max_response_bytes = max_response_bytes
        self._transport = transport

    def _endpoint_url(self) -> str:
        if not self._model or not _MODEL_NAME_RE.match(self._model):
            raise ProviderConfigError("Configured GEMINI_MODEL name contains invalid characters or is missing.")
        return f"{_GEMINI_API_BASE}/{self._model}:generateContent"

    def status(self) -> ProviderStatus:
        configured = bool(self._api_key) and bool(self._model) and bool(_MODEL_NAME_RE.match(self._model))
        if not self._api_key:
            note = "GEMINI_API_KEY is not configured in the server environment."
        elif not self._model or not _MODEL_NAME_RE.match(self._model):
            note = "GEMINI_MODEL is not configured or invalid."
        else:
            note = "API key configured server-side. External requests require explicit preview and confirmation."
        return ProviderStatus(
            name=self.name,
            display_name=self.display_name,
            is_external=True,
            configured=configured,
            model=self._model or "(unconfigured)",
            note=note,
        )

    def build_http_request(self, request: InferenceRequest) -> urllib.request.Request:
        if not self._api_key:
            raise ProviderConfigError(
                "GEMINI_API_KEY is not configured. Set it in your server environment or .env file."
            )
        url = self._endpoint_url()
        payload: dict[str, Any] = {
            "systemInstruction": {
                "parts": [{"text": request.context.system_instruction}],
            },
            "contents": [
                {
                    "role": "user",
                    "parts": [{"text": request.context.prompt_text}],
                }
            ],
            "generationConfig": {
                "maxOutputTokens": max(32, min(int(request.max_output_tokens), 2048)),
                "temperature": 0.2,
            },
        }
        body = json.dumps(payload).encode("utf-8")
        return urllib.request.Request(
            url,
            data=body,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "x-goog-api-key": self._api_key,
            },
        )

    def _parse_response(self, raw_body: bytes) -> InferenceResponse:
        if not raw_body:
            raise ProviderResponseError("Gemini returned an empty response body.")
        try:
            data = json.loads(raw_body.decode("utf-8"))
            # Escaped lone surrogates can survive JSON decoding and break SQLite writes.
            json.dumps(data, ensure_ascii=False).encode("utf-8")
        except (UnicodeDecodeError, ValueError, RecursionError) as exc:
            raise ProviderResponseError("Gemini returned malformed JSON.") from exc

        if not isinstance(data, dict):
            raise ProviderResponseError("Gemini returned an unexpected response structure.")

        prompt_feedback = data.get("promptFeedback")
        if isinstance(prompt_feedback, dict) and prompt_feedback.get("blockReason"):
            reason = str(prompt_feedback["blockReason"])
            raise ProviderResponseError(f"Gemini blocked the request ({reason}).")

        candidates = data.get("candidates")
        if not isinstance(candidates, list) or not candidates:
            raise ProviderResponseError("Gemini returned no candidate responses.")

        first = candidates[0]
        if not isinstance(first, dict):
            raise ProviderResponseError("Gemini returned an invalid candidate entry.")

        content = first.get("content")
        parts = content.get("parts") if isinstance(content, dict) else None
        if not isinstance(parts, list) or not parts:
            finish_reason = first.get("finishReason")
            if finish_reason:
                raise ProviderResponseError(f"Gemini returned no text content (finishReason={finish_reason}).")
            raise ProviderResponseError("Gemini returned empty response content.")

        text_segments = [
            str(part["text"])
            for part in parts
            if isinstance(part, dict) and isinstance(part.get("text"), str) and part["text"].strip()
        ]
        answer_text = "\n".join(text_segments).strip()
        if not answer_text:
            raise ProviderResponseError("Gemini returned blank response text.")

        raw_finish_reason = first.get("finishReason")
        finish_reason = str(raw_finish_reason).strip() if raw_finish_reason is not None and str(raw_finish_reason).strip() else None
        truncated = finish_reason == "MAX_TOKENS"

        cited = citation_labels(answer_text)
        return InferenceResponse(
            text=answer_text,
            provider=self.name,
            model=self._model,
            cited_labels=cited,
            finish_reason=finish_reason,
            truncated=truncated,
        )

    def generate(self, request: InferenceRequest) -> InferenceResponse:
        http_req = self.build_http_request(request)
        if not http_req.full_url.startswith("https://"):
            raise ProviderConfigError("Gemini endpoint must use HTTPS.")

        timeout = max(1, min(int(request.timeout_seconds), 120))

        def _default_transport(req: urllib.request.Request, t_sec: float) -> Any:
            opener = urllib.request.build_opener(_NoRedirectHandler())
            return opener.open(req, timeout=t_sec)

        transport_fn = self._transport or _default_transport

        resp = None
        try:
            resp = transport_fn(http_req, timeout)
            # HTTPResponse.read(n) can silently return a short body at EOF.
            expected_length = getattr(resp, "length", None)
            raw_body = resp.read(self._max_response_bytes + 1)
            if len(raw_body) > self._max_response_bytes:
                raise ProviderResponseError("Gemini response exceeded the maximum allowed size.")
            if isinstance(expected_length, int) and len(raw_body) < expected_length:
                raise ProviderNetworkError("Incomplete HTTP response from Gemini.")
        except urllib.error.HTTPError as exc:
            try:
                status_code = exc.code
                if status_code in (401, 403):
                    raise ProviderAuthError("Gemini authentication failed. Check GEMINI_API_KEY and model access.") from exc
                if status_code == 429:
                    raise ProviderRateLimitError("Gemini rate limit or quota exceeded. Please try again later.") from exc
                if status_code == 404:
                    raise ProviderConfigError(
                        f"Gemini model '{self._model}' was not found or is unavailable for this API version."
                    ) from exc
                if status_code >= 500:
                    raise ProviderNetworkError(f"Gemini service error (HTTP {status_code}).") from exc
                raise ProviderResponseError(f"Gemini rejected the request (HTTP {status_code}).") from exc
            finally:
                exc.close()
        except http.client.HTTPException as exc:
            safe_msg = redact_secrets(str(exc), (self._api_key,))
            raise ProviderNetworkError(
                f"Incomplete or malformed HTTP response from Gemini: {safe_msg}"
            ) from exc
        except (socket.timeout, TimeoutError) as exc:
            raise ProviderTimeoutError(f"Gemini request timed out after {timeout}s.") from exc
        except urllib.error.URLError as exc:
            if isinstance(exc.reason, (socket.timeout, TimeoutError)):
                raise ProviderTimeoutError(f"Gemini request timed out after {timeout}s.") from exc
            safe_reason = redact_secrets(str(exc.reason), (self._api_key,))
            raise ProviderNetworkError(f"Network error contacting Gemini: {safe_reason}") from exc
        except OSError as exc:
            safe_msg = redact_secrets(str(exc), (self._api_key,))
            raise ProviderNetworkError(f"Network error contacting Gemini: {safe_msg}") from exc
        finally:
            if resp is not None and hasattr(resp, "close"):
                resp.close()

        return self._parse_response(raw_body)
