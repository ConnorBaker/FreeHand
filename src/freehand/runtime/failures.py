"""Classify provider failures consistently before retries, history repair or dispatch."""
from __future__ import annotations

import json
import re
from typing import Any

if __package__:
    from . import auth as _auth, compaction as _compaction
else:  # standalone runtime
    import auth as _auth
    import compaction as _compaction

CONVERSATION_STOP = "misalignment_policy_violation"
POLICY_STOPS = {CONVERSATION_STOP, "content_policy_violation", "cyber_policy"}
USAGE_LIMIT_CODE = "subscription_sharing_usage_limit_exceeded"
BILLING_STOPS = {"credit_balance_exhausted", "organization_spend_limit_exceeded", "billing_hard_limit_reached"}
QUOTA_STOPS = {"insufficient_quota", "quota_exceeded", "usage_limit_reached", USAGE_LIMIT_CODE}
# Error codes retrying cannot fix (Sign in with ChatGPT, API quota/auth, and rejected requests).
NON_RETRYABLE_CODES = {
    "subscription_sharing_user_not_eligible",
    "subscription_sharing_unsupported_capability", "subscription_sharing_route_not_supported",
    "subscription_sharing_invalid_user", "chatpass_v2_scope_not_authorized",
    "chatpass_v2_invalid_authorization_context", "invalid_api_key",
    "authentication_error", "permission_error", "invalid_request_error", "context_length_exceeded",
    "model_not_found", "invalid_prompt", "reasoning_deadline_exceeded", *POLICY_STOPS, *BILLING_STOPS, *QUOTA_STOPS,
}

# The APIs' answers to a tool call without a result (Messages, Responses, Chat Completions).
UNPAIRED = re.compile(r"`tool_use` ids were found without `tool_result` blocks|No tool output found for function call|"
                      r"must be followed by tool messages responding to each|number of function response parts|"
                      r"not the same number of function calls and responses", re.I)


PROMPT_FLAGGED = "your prompt was flagged as potentially violating"


class ModelError(Exception):
    """An API call that failed for good. *status* 0: no answer at all (the connection, not the service)."""

    def __init__(self, status: int, body: str, code: str | None = None):
        super().__init__(f"HTTP {status}: {body[:2000]}" if status else body[:2000])
        self.status = status
        self.body = body
        self.code = code or _auth.error_code(body)
        self.retried_s = 0.0
        # Stream event, gateway and upstream codes may differ. A terminal decision at any layer
        # rules out not just retries, but also authentication refresh, repairs and further summaries.
        self.codes = _error_codes(body)
        if isinstance(self.code, str):
            self.codes.add(self.code)
        self.policy = bool(self.codes & POLICY_STOPS) or PROMPT_FLAGGED in error_detail(body).lower()
        self.billing = bool(self.codes & BILLING_STOPS)
        self.quota = status == 402 or bool(self.codes & QUOTA_STOPS)
        self.terminal = self.policy or self.billing or self.quota or "invalid_prompt" in self.codes

    def prompt_rejected(self) -> bool:
        # invalid_prompt alone doesn't say why. Keep ambiguous rejections local-only, but
        # report explicit schema/parameter validation as an error, not a policy decision.
        if self.policy:
            return True
        if self.billing or "invalid_prompt" not in self.codes:
            return False
        return not ("validation_error" in self.codes or _compaction.overflow(self) or re.search(
            r"\b(?:missing required (?:parameter|field|argument)|invalid (?:type|format|schema|value)|"
            r"(?:message content|input|messages|prompt) (?:cannot|must not) be empty|"
            r"(?:unknown|unsupported|unrecognized) (?:parameter|field|role)|(?:schema|type) validation failed|"
            r"expected (?:a |an )?(?:string|array|object|integer)|must be (?:a |an )?(?:string|array|object))\b",
            error_detail(self.body), re.I))

    def resendable_rejection(self) -> bool:
        """A usage-policy flag on the prompt is often a false positive: the identical request can succeed on
        a resend, so call_model retries it within the stream budget (Swival retries these too). Structured
        policy stops, billing and quota limits are decisions about the content, and a rejection that blames
        an image belongs to the image repair, which drops the image instead of resending it."""
        if not self.policy or self.codes & POLICY_STOPS or self.billing or self.quota:
            return False
        return not image_input_error(self.body)

    def rejects_transcript_edit(self) -> bool:
        if self.status == 400:
            return True
        if self.status == 422:
            # Only content-schema diagnostics identify the edited history, not tool definitions or model settings.
            message = error_detail(self.body)
            return bool(re.search(r"\b(?:messages|input)(?:\[\d+\]|\.\d+)(?:\.content)?(?=\s|:|$)", message, re.I)
                        and re.search(r"\b(?:missing field|invalid type|unknown variant|unknown field)\b",
                                      message, re.I))
        # A gateway can accept the HTTP request and reject its tool history inside the stream.
        if self.status != 200 or self.code not in ("validation_error", "invalid_request_error"):
            return False
        message = error_detail(self.body)
        return ("no tool call found for function call output" in message.lower()
                or bool(UNPAIRED.search(message)))


def image_input_error(body: str) -> bool:
    """Some gateways report image validation as an HTTP 200 stream with an unknown error code."""
    # A generic processing failure can also be transient. Only treat an explicit input rejection as permanent.
    if _auth.error_code(body) == "invalid_request_error" and re.fullmatch(
            r"could not process (?:the )?image[.!]?", error_detail(body), re.I):
        return True
    return bool(re.search(r"input_image image_url normalization error|\binvalid_image(?:_[a-z]+)?\b|"
                          r"\binvalid image\b|\bimage data\b.*\b(?:invalid|valid image|decode)\b", body, re.I))


def error_detail(body: str) -> str:
    """The message inside a service's error body: {"error": {"message"}} (OpenAI, Anthropic, most gateways), a list
    of those (Google), {"message"} or {"detail"}; an HTML page by its title; anything else as it came, cut short."""
    text = (body or "").strip()
    try:
        data = json.loads(text)
    except ValueError:
        data = None
    if isinstance(data, list) and data:
        data = data[0]
    if isinstance(data, dict):
        inner = data.get("error", data)
        if isinstance(inner, str):
            return _innermost(inner)
        if isinstance(inner, dict):
            for key in ("message", "detail", "error_description"):
                if isinstance(inner.get(key), str) and inner[key].strip():
                    return _innermost(inner[key])
        if isinstance(data.get("detail"), str):
            return _innermost(data["detail"])
    title = re.search(r"<title>(.*?)</title>", text, re.I | re.S)
    if title:
        return title.group(1).strip()[:200]
    text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", text)).strip()
    return text[:400] or "no details"


def _innermost(message: str) -> str:
    """A gateway (LiteLLM, say) puts the service's whole error body inside its own message: "litellm.APIError: …
    {"error": {"message": "You have exceeded your monthly quota"}} … model group failed". The service's message is
    the one that says what is wrong."""
    start = message.find("{")
    if start >= 0:
        try:
            inner, _ = json.JSONDecoder().raw_decode(message[start:])
        except ValueError:
            inner = None
        if isinstance(inner, (dict, list)):
            deeper = error_detail(json.dumps(inner))
            if deeper != "no details" and not deeper.startswith("{"):
                return deeper
    return re.sub(r"\s+", " ", message).strip()[:400]


def _error_codes(body: str) -> set[str]:
    """Collect structured codes from error envelopes, not arbitrary response output or prose."""
    codes: set[str] = set()
    decoder = json.JSONDecoder()

    def visit(data: Any, depth: int = 0) -> None:
        if depth > 12:
            return
        if isinstance(data, list):
            for item in data:
                visit(item, depth + 1)
        elif isinstance(data, dict):
            for key in ("code", "type", "error"):
                value = data.get(key)
                if isinstance(value, str) and value:
                    codes.add(value)
            for key in ("error", "errors", "response", "detail", "message", "cause"):
                if key in data:
                    visit(data[key], depth + 1)
            meta = data.get("metadata")
            if isinstance(meta, dict):
                visit(meta.get("raw"), depth + 1)
        elif isinstance(data, str):
            # Gateways embed one or more upstream JSON objects inside a message.
            pos = data.find("{")
            for _ in range(8):
                if pos < 0:
                    break
                try:
                    nested, end = decoder.raw_decode(data, pos)
                except ValueError:
                    end = pos + 1
                else:
                    visit(nested, depth + 1)
                pos = data.find("{", end)

    try:
        visit(json.loads(body))
    except (ValueError, TypeError):
        pass
    return codes


def non_retryable(err: ModelError) -> bool:
    return err.terminal or bool(NON_RETRYABLE_CODES & err.codes)
