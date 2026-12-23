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
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from contextlib import suppress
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


def _retry_hint(headers):
    value = (headers or {}).get("Retry-After", "").strip()
    if value.isascii() and value.isdigit() and len(value) <= 9:
        seconds = int(value)
    else:
        try:
            seconds = max(0, int((parsedate_to_datetime(value) - datetime.now(timezone.utc)).total_seconds()) + 1)
        except (TypeError, ValueError, OverflowError):
            return " Check quota and try again later."
    return f" Retry after {seconds} seconds."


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
        if self._api_key and self._api_key in self._model:
            self._model = ""
        if not self._api_key.isascii() or not self._api_key.isprintable() or " " in self._api_key:
            self._api_key = ""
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
            capabilities=("grounded_text", "token_limit", "usage", "truncation"),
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
            raise ProviderResponseError("Gemini returned malformed JSON.") from None

        if not isinstance(data, dict):
            raise ProviderResponseError("Gemini returned an unexpected response structure.")

        prompt_feedback = data.get("promptFeedback")
        if isinstance(prompt_feedback, dict) and prompt_feedback.get("blockReason"):
            raise ProviderResponseError("Gemini blocked the request. Review your question and excerpts.")

        candidates = data.get("candidates")
        if not isinstance(candidates, list) or not candidates:
            raise ProviderResponseError("Gemini returned no candidate responses.")

        first = candidates[0]
        if not isinstance(first, dict):
            raise ProviderResponseError("Gemini returned an invalid candidate entry.")

        finish_reason = first.get("finishReason")
        if finish_reason not in (None, "STOP", "MAX_TOKENS"):
            raise ProviderResponseError("Gemini blocked or interrupted the answer. Review the request.")
        truncated = finish_reason == "MAX_TOKENS"
        content = first.get("content")
        parts = content.get("parts") if isinstance(content, dict) else None
        if not isinstance(parts, list) or not parts:
            raise ProviderResponseError("Gemini returned no answer. Check the output token budget.")
        segments = []
        for part in parts:
            if not isinstance(part, dict) or not isinstance(part.get("text"), str):
                raise ProviderResponseError("Gemini returned an unexpected content part.")
            if not part.get("thought"):
                segments.append(part["text"])
        answer_text = "\n".join(segments).strip()
        if not answer_text or self._api_key in answer_text:
            raise ProviderResponseError("Gemini returned blank or unsafe text. Review the request.")
        metadata = data.get("usageMetadata")
        usage = {key: metadata[key] for key in ("promptTokenCount", "candidatesTokenCount", "totalTokenCount")
                 if isinstance(metadata, dict) and type(metadata.get(key)) is int and metadata[key] >= 0}

        cited = citation_labels(answer_text)
        return InferenceResponse(
            text=answer_text,
            provider=self.name,
            model=self._model,
            cited_labels=cited,
            finish_reason=finish_reason,
            truncated=truncated,
            usage=usage or None,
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
                if status_code == 400:
                    raise ProviderResponseError("Gemini rejected the request. Check key, model and token settings.") from None
                if status_code in (401, 403):
                    raise ProviderAuthError("Gemini authentication failed. Check GEMINI_API_KEY and model access.") from None
                if status_code == 429:
                    raise ProviderRateLimitError("Gemini rate limit or quota exceeded." + _retry_hint(exc.headers)) from None
                if status_code == 404:
                    raise ProviderConfigError(
                        f"Gemini model '{self._model}' was not found or is unavailable for this API version."
                    ) from None
                if status_code >= 500:
                    raise ProviderNetworkError(f"Gemini service error (HTTP {status_code}).") from None
                raise ProviderResponseError(f"Gemini rejected the request (HTTP {status_code}).") from None
            finally:
                exc.close()
        except http.client.HTTPException as exc:
            raise ProviderNetworkError("Incomplete or malformed Gemini HTTP response.") from None
        except (socket.timeout, TimeoutError):
            raise ProviderTimeoutError(f"Gemini request timed out after {timeout}s.") from None
        except urllib.error.URLError as exc:
            if isinstance(exc.reason, TimeoutError):
                raise ProviderTimeoutError("Gemini request timed out.") from None
            raise ProviderNetworkError("Cannot reach Gemini. Check your network connection.") from None
        except OSError:
            raise ProviderNetworkError("Gemini connection interrupted. Check your network.") from None
        finally:
            if resp is not None and hasattr(resp, "close"):
                with suppress(OSError, http.client.HTTPException):
                    resp.close()

        return self._parse_response(raw_body)
