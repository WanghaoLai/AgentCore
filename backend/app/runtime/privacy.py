"""Allowlisted public fields and exact credential redaction, including split deltas."""

import os
import re
from collections.abc import Mapping

_SENSITIVE_KEY = re.compile(
    r"api.?key|token|password|passwd|secret|credential|authorization|cookie|headers|^env$",
    re.IGNORECASE,
)
_TOOL_NAME = re.compile(r"[\w.:-]{1,128}\Z", re.ASCII)
_STOP_REASONS = {"stop", "length", "tool_calls", "max_iterations", "end_turn"}
_PUBLIC_NUMERIC_ENV = {"AUTH_TOKEN_MINUTES", "TASK_WORKFLOW_MAX_TOKENS"}


def credential_values(value: object, *, sensitive: bool = False) -> set[str]:
    """Collect values under secret keys, including MCP headers and environment."""
    if isinstance(value, Mapping):
        return set().union(
            *(
                credential_values(
                    item,
                    sensitive=sensitive or bool(_SENSITIVE_KEY.search(str(key))),
                )
                for key, item in value.items()
            )
        )
    if isinstance(value, (list, tuple)):
        return set().union(
            *(credential_values(item, sensitive=sensitive) for item in value)
        )
    if sensitive and isinstance(value, str) and value:
        values = {value}
        if value.lower().startswith(("bearer ", "basic ")):
            values.add(value.split(" ", 1)[1])
        return values - {""}
    return set()


def environment_credential_values() -> set[str]:
    """Platform lifetime and limit settings are public even when their names contain 'token'."""
    return credential_values(
        {
            key: value
            for key, value in os.environ.items()
            if key.upper() not in _PUBLIC_NUMERIC_ENV
            or not (value.strip().isascii() and value.strip().isdecimal())
        }
    )


class TextRedactor:
    """Hold suffixes that could be credentials, so split deltas cannot leak them."""

    def __init__(self, secrets: set[str] | frozenset[str] = frozenset()):
        self.secrets = set(secrets)
        self._pending = ""

    def feed(self, text: str, *, final: bool = False) -> str:
        self._pending += text
        secrets = sorted(self.secrets - {""}, key=len, reverse=True)
        if not secrets:
            output, self._pending = self._pending, ""
            return output
        output = []
        index = 0
        max_length = len(secrets[0])
        while index < len(self._pending):
            if (
                not final
                and len(self._pending) - index < max_length
                and any(
                    len(secret) > len(self._pending) - index
                    and secret.startswith(self._pending[index:])
                    for secret in secrets
                )
            ):
                break
            match = next(
                (
                    secret
                    for secret in secrets
                    if self._pending.startswith(secret, index)
                ),
                None,
            )
            if match is not None:
                output.append("[REDACTED]")
                index += len(match)
            else:
                output.append(self._pending[index])
                index += 1
        self._pending = self._pending[index:]
        return "".join(output)

    def redact(self, text: str) -> str:
        return TextRedactor(self.secrets).feed(text, final=True)

    def tool_name(self, value: object) -> str:
        if not isinstance(value, str) or not _TOOL_NAME.fullmatch(value):
            return "tool"
        return self.redact(value)


def public_usage(value: object) -> dict[str, int] | None:
    if value is None:
        return None
    result = {}
    for key in ("input_tokens", "output_tokens", "total_tokens"):
        count = (
            value.get(key) if isinstance(value, Mapping) else getattr(value, key, None)
        )
        if type(count) is int and count >= 0:
            result[key] = count
    return result or None


def public_stop_reason(value: object) -> str | None:
    return value if isinstance(value, str) and value in _STOP_REASONS else None


def public_error_code(value: object) -> str:
    allowed = {
        "agent_execution_failed",
        "command_not_available",
        "loop_detected",
        "budget_exceeded",
        "deadline_exceeded",
        "usage_unavailable",
        "queue_timeout",
        "cleanup_timeout",
        "worker_unavailable",
    }
    return (
        value
        if isinstance(value, str) and value in allowed
        else "agent_execution_failed"
    )
