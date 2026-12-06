"""Single-attempt Cornell R3 transport for synthetic preflight and later reviews.

Callable interface:
    call(reviewer, prompt, content, request_key) -> dict

`content` is a string or a list of Responses-style content parts. Text parts use
`{"type":"input_text","text":...}`. Images use `{"type":"input_image",
"image_url":"data:image/...;base64,..."}`. Remote images are rejected. The
return includes either parsed JSON in `model_payload` or provider `raw_text`,
plus `receipt_path`. Receipts never contain prompt, content, credentials, or raw
provider output. Each call is one HTTP attempt; errors are checkpointed and are
never retried automatically.
"""
from __future__ import annotations

import base64
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import urllib.error
import urllib.parse
import urllib.request

ROOT = Path(__file__).resolve().parents[2]
SIBLING_ROOT = ROOT.parent / "metaMelanomaTrials"
CATALOG = {"luna": "gpt-6-luna", "haiku": "claude-haiku-5-5"}
LUNA_EFFORT = "xhigh"
HAIKU_EFFORT = "xhigh"
OUT = Path(os.environ.get("METAURO_R3_RUN", Path(__file__).resolve().parent)).resolve() / "receipts"
SAFE_HEADERS = (
    "x-request-id", "anthropic-request-id", "x-litellm-call-id",
    "x-litellm-model-id", "x-litellm-model-group", "x-litellm-version",
    "x-litellm-response-cost", "x-litellm-response-cost-input",
    "x-litellm-response-cost-output", "x-litellm-attempted-retries",
    "x-litellm-attempted-fallbacks", "x-litellm-max-retries",
)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Do not forward Authorization headers to a redirected endpoint."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _now():
    return dt.datetime.now(dt.timezone.utc).isoformat()


def _safe_key(value: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", value):
        raise ValueError("request_key must be 1-100 safe ASCII characters")
    return value


def _settings(timeout_seconds=900):
    # Reuse the sibling's owner-only credential loader and URL validation.
    import sys
    src = SIBLING_ROOT / "src"
    if str(src) not in sys.path:
        sys.path.insert(0, str(src))
    from metamelanoma.gateway import load_settings
    return load_settings(SIBLING_ROOT, timeout_seconds=timeout_seconds)


def _parts(content):
    if isinstance(content, str):
        return [{"type": "input_text", "text": content}]
    if not isinstance(content, list) or not content:
        raise ValueError("content must be a nonempty string or content-part list")
    result = []
    for part in content:
        if not isinstance(part, dict):
            raise ValueError("content part must be an object")
        if part.get("type") == "input_text" and isinstance(part.get("text"), str):
            result.append({"type": "input_text", "text": part["text"]})
        elif part.get("type") == "input_image" and isinstance(part.get("image_url"), str):
            url = part["image_url"]
            if not url.startswith("data:image/") or ";base64," not in url:
                raise ValueError("only base64 data:image URLs are supported")
            header, encoded = url.split(",", 1)
            media_type = header[5:].split(";", 1)[0].lower()
            if media_type not in {"image/jpeg", "image/png", "image/gif", "image/webp"}:
                raise ValueError("unsupported image media type")
            try:
                raw = base64.b64decode(encoded, validate=True)
            except Exception as exc:
                raise ValueError("invalid base64 image data") from exc
            if not raw or len(raw) > 20 * 1024 * 1024:
                raise ValueError("image must be nonempty and at most 20 MiB")
            result.append({"type": "input_image", "image_url": url})
        else:
            raise ValueError("unsupported content part")
    return result


def _chat_content(parts):
    """Translate Responses-style parts to Anthropic Messages content blocks."""
    mapped = []
    for part in parts:
        if part["type"] == "input_text":
            mapped.append({"type": "text", "text": part["text"]})
        else:
            header, encoded = part["image_url"].split(",", 1)
            media_type = header[5:].split(";", 1)[0].lower()
            mapped.append({"type": "image", "source": {
                "type": "base64", "media_type": media_type, "data": encoded,
            }})
    return mapped


def _body(reviewer, prompt, parts, max_output_tokens):
    if not isinstance(prompt, str) or not prompt.strip():
        raise ValueError("prompt must be nonempty text")
    model = CATALOG[reviewer]
    if reviewer == "luna":
        return model, "/v1/responses", {
            "model": model,
            "instructions": prompt,
            "input": [{"role": "user", "content": parts}],
            "reasoning": {"effort": LUNA_EFFORT},
            "store": False,
            "max_output_tokens": max_output_tokens,
            "service_tier": "default",
        }
    return model, "/v1/messages", {
        "model": model,
        "system": prompt,
        "messages": [{"role": "user", "content": _chat_content(parts)}],
        "thinking": {"type": "adaptive"},
        "output_config": {"effort": HAIKU_EFFORT},
        "max_tokens": max_output_tokens,
    }


def _header_map(headers):
    lowered = {str(k).lower(): str(v) for k, v in headers.items()}
    return {name: lowered[name] for name in SAFE_HEADERS if name in lowered}


def _usage(model, payload):
    usage = payload.get("usage") if isinstance(payload, dict) else None
    usage = usage if isinstance(usage, dict) else {}
    if model == CATALOG["luna"]:
        return {
            "input_tokens": usage.get("input_tokens"),
            "output_tokens": usage.get("output_tokens"),
            "reasoning_tokens": (usage.get("output_tokens_details") or {}).get("reasoning_tokens"),
            "cached_input_tokens": (usage.get("input_tokens_details") or {}).get("cached_tokens"),
        }
    if model == CATALOG["haiku"]:
        return {
            "input_tokens": usage.get("input_tokens"),
            "output_tokens": usage.get("output_tokens"),
            "reasoning_tokens": None,
            "cached_input_tokens": usage.get("cache_read_input_tokens"),
            "cache_creation_input_tokens": usage.get("cache_creation_input_tokens"),
        }
    return {
        "input_tokens": usage.get("prompt_tokens"),
        "output_tokens": usage.get("completion_tokens"),
        "reasoning_tokens": (usage.get("completion_tokens_details") or {}).get("reasoning_tokens"),
        "cached_input_tokens": (usage.get("prompt_tokens_details") or {}).get("cached_tokens"),
    }


def call(reviewer, prompt, content, request_key, *, max_output_tokens=16384, timeout_seconds=900):
    """Make exactly one authorized Cornell request and persist a sanitized receipt."""
    if reviewer not in CATALOG:
        raise ValueError("reviewer must be 'luna' or 'haiku'")
    if type(max_output_tokens) is not int or not 16 <= max_output_tokens <= 65536:
        raise ValueError("max_output_tokens must be an integer from 16 through 65536")
    key = _safe_key(request_key)
    parts = _parts(content)
    model, route, body = _body(reviewer, prompt, parts, max_output_tokens)
    wire = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if type(timeout_seconds) is not int or not 1 <= timeout_seconds <= 900:
        raise ValueError("timeout_seconds must be an integer from 1 through 900")
    settings = _settings(timeout_seconds=timeout_seconds)
    base = settings.responses_url.rsplit("/", 1)[0]
    endpoint = base + route.removeprefix("/v1")
    parsed = urllib.parse.urlsplit(endpoint)
    if parsed.scheme != "https" or parsed.hostname != "api.ai.it.cornell.edu":
        raise ValueError("validated Cornell HTTPS endpoint required")
    if settings.api_key.encode() in wire:
        raise ValueError("credential found in request body")
    OUT.mkdir(parents=True, exist_ok=True)
    receipt_path = OUT / f"{key}.json"
    if receipt_path.exists():
        raise FileExistsError("request_key already has a receipt; no replay permitted")
    request_digest = hashlib.sha256(wire).hexdigest()
    receipt = {
        "schema_version": 1,
        "request_key": key,
        "reviewer": reviewer,
        "model_requested": model,
        "reasoning_effort_requested": "xhigh",
        "max_output_tokens_requested": max_output_tokens,
        "endpoint_path": route,
        "request_sha256": request_digest,
        "request_bytes": len(wire),
        "started_at_utc": _now(),
        "attempt_count": 1,
        "status": "prepared",
        "usage": {"input_tokens": None, "output_tokens": None,
                  "reasoning_tokens": None, "cached_input_tokens": None},
        "gateway_cost_usd": {"total": None, "input": None, "output": None},
        "billing_status": "unknown_until_gateway_receipt",
        "safe_headers": {},
    }
    def save():
        tmp = receipt_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(receipt, indent=2) + "\n")
        os.replace(tmp, receipt_path)
    save()
    request = urllib.request.Request(endpoint, data=wire, method="POST", headers={
        "Authorization": "Bearer " + settings.api_key,
        "Content-Type": "application/json", "Accept": "application/json",
        **({"x-api-key": settings.api_key, "anthropic-version": "2023-06-01"}
           if reviewer == "haiku" else {}),
    })
    response = None
    try:
        try:
            opener = urllib.request.build_opener(_NoRedirect)
            response = opener.open(request, timeout=settings.timeout_seconds)
        except urllib.error.HTTPError as exc:
            response = exc
        with response:
            if response.geturl() != endpoint:
                receipt["status"] = "unexpected_endpoint_response"
                receipt["billing_status"] = "unknown_or_gateway_reported"
                receipt["http_status"] = response.status
                receipt["safe_headers"] = _header_map(response.headers)
                receipt["finished_at_utc"] = _now()
                save()
                raise RuntimeError("response endpoint differed from configured endpoint")
            raw = response.read(32 * 1024 * 1024 + 1)
            headers = _header_map(response.headers)
            receipt["http_status"] = response.status
            receipt["safe_headers"] = headers
            if len(raw) > 32 * 1024 * 1024:
                receipt["status"] = "response_too_large"
                receipt["billing_status"] = "unknown_or_gateway_reported"
                save()
                raise RuntimeError("provider response exceeded the 32 MiB cap")
        if settings.api_key.encode() in raw:
            receipt["status"] = "credential_echo_discarded"
            receipt["billing_status"] = "unknown_or_gateway_reported"
            save()
            raise RuntimeError("credential echo discarded")
        total = headers.get("x-litellm-response-cost")
        input_cost = headers.get("x-litellm-response-cost-input")
        output_cost = headers.get("x-litellm-response-cost-output")
        receipt["gateway_cost_usd"] = {"total": total, "input": input_cost, "output": output_cost}
        receipt["billing_status"] = "gateway_reported" if any((total, input_cost, output_cost)) else "response_cost_unreported"
        try:
            payload = json.loads(raw)
        except Exception:
            payload = None
        if not isinstance(payload, dict):
            receipt["status"] = "invalid_json_response"
            receipt["response_sha256"] = hashlib.sha256(raw).hexdigest()
            receipt["finished_at_utc"] = _now()
            save()
            return {"model_payload": None, "raw_text": raw.decode("utf-8", "replace"), "receipt_path": str(receipt_path)}
        receipt["model_returned"] = payload.get("model")
        if response.status >= 400 and isinstance(payload.get("error"), dict):
            err = payload["error"]
            code = str(err.get("code") or err.get("type") or "")
            if re.fullmatch(r"[A-Za-z0-9_.-]{1,90}", code):
                receipt["provider_error_code"] = code
            message = str(err.get("message") or "").lower()
            receipt["provider_error_topics"] = [term for term in
                ("maximum context", "context length", "input tokens", "too many images", "number of images",
                 "request too large", "max_tokens", "image dimensions", "invalid image", "content length")
                if term in message]
        receipt["usage"] = _usage(model, payload)
        if reviewer == "luna":
            receipt["reasoning_effort_reported"] = (payload.get("reasoning") or {}).get("effort")
            text = "".join(part.get("text", "") for item in payload.get("output", [])
                           for part in item.get("content", []) if part.get("type") == "output_text")
        else:
            receipt["reasoning_effort_reported"] = payload.get("reasoning_effort") or (payload.get("usage") or {}).get("reasoning_effort")
            text = "".join(part.get("text", "") for part in payload.get("content", [])
                           if part.get("type") == "text")
        receipt["finish_reason"] = (payload.get("status") if reviewer == "luna"
                                    else payload.get("stop_reason"))
        receipt["completion_status"] = (
            "completed" if reviewer == "luna" and payload.get("status") == "completed"
            else receipt["finish_reason"] if reviewer == "haiku" else payload.get("status")
        )
        receipt["reasoning_effort_attestation"] = (
            "response_echoed_xhigh" if receipt.get("reasoning_effort_reported") == "xhigh"
            else "request_sent_response_did_not_echo_effort"
        )
        receipt["response_sha256"] = hashlib.sha256(raw).hexdigest()
        receipt["finished_at_utc"] = _now()
        receipt["status"] = "received" if 200 <= receipt["http_status"] < 300 else "provider_http_error"
        save()
        try:
            decoded = json.loads(text)
        except Exception:
            decoded = None
        return {"model_payload": decoded, "raw_text": text, "receipt_path": str(receipt_path)}
    except Exception as exc:
        if receipt.get("status") == "prepared":
            receipt["status"] = "transport_or_parse_error"
            receipt["billing_status"] = "unknown_after_transport_error"
            receipt["error_type"] = type(exc).__name__
            receipt["finished_at_utc"] = _now()
            save()
        raise
