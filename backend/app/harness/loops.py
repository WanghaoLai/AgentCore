"""Bounded outcome-based loop evidence. No SDK payloads or signatures exported."""

import hashlib
import hmac
import json
import math
import secrets
from collections import deque
from dataclasses import dataclass, field
from enum import StrEnum
from threading import Lock
from time import monotonic

MAX_BYTES = 32768
MAX_NODES = 1024
MAX_DEPTH = 12
MAX_SCOPES = 16
HISTORY_SIZE = 32
MAX_PENDING = 32
POLL_GRACE = 3
POLL_INTERVAL = 0.05


class FingerprintLimitError(ValueError):
    """Arguments cannot be compared safely within bounded work."""


class LoopStateError(RuntimeError):
    """Required loop state is unavailable; never silently bypass it."""


class LoopAction(StrEnum):
    ALLOW = "allow"
    DENY = "deny"
    STOP = "stop"


@dataclass(frozen=True, slots=True)
class LoopAdmission:
    action: LoopAction
    ticket: int | None = None


@dataclass(frozen=True, slots=True)
class LoopSnapshot:
    completed: int
    warnings: int
    denials: int
    hard_stops: int
    rejected_inputs: int
    unknown_outcomes: int
    scopes: int
    history_entries: int
    pending_calls: int


@dataclass(frozen=True, slots=True)
class _Evidence:
    action: bytes
    result: bytes
    category: str
    polled: bool


@dataclass
class _Scope:
    history: deque = field(default_factory=lambda: deque(maxlen=HISTORY_SIZE))
    warned: frozenset | None = None
    blocked: frozenset | None = None
    blocked_score: int = 0
    last_read_at: float | None = None
    epoch: int = 0


def _canonical(value) -> bytes:
    # Preflight BEFORE serialization, including large strings/integers/deep JSON.
    nodes = 0
    size = 0

    def visit(item, depth):
        nonlocal nodes, size
        nodes += 1
        if nodes > MAX_NODES or depth > MAX_DEPTH:
            raise FingerprintLimitError("Loop fingerprint bounds exceeded")
        kind = type(item)
        if item is None or kind is bool:
            size += 5
        elif kind is int:
            if item.bit_length() > 1024:
                raise FingerprintLimitError("Loop fingerprint bounds exceeded")
            size += len(str(item))
        elif kind is float:
            if not math.isfinite(item):
                raise FingerprintLimitError("Loop fingerprint requires finite JSON")
            size += len(repr(item))
        elif isinstance(item, str):
            if len(item) > MAX_BYTES:
                raise FingerprintLimitError("Loop fingerprint bounds exceeded")
            try:
                size += len(item.encode("utf-8")) + 2
            except UnicodeError:
                raise FingerprintLimitError(
                    "Loop fingerprint requires valid JSON"
                ) from None
        elif kind in (list, tuple, dict):
            if len(item) > MAX_NODES:
                raise FingerprintLimitError("Loop fingerprint bounds exceeded")
            size += 2 + len(item)
            for key in item:
                if kind is dict:
                    if type(key) is not str:
                        raise FingerprintLimitError(
                            "Loop fingerprint requires JSON keys"
                        )
                    visit(key, depth + 1)
                    visit(item[key], depth + 1)
                else:
                    visit(key, depth + 1)
        else:
            raise FingerprintLimitError("Loop fingerprint requires JSON values")
        if size > MAX_BYTES:
            raise FingerprintLimitError("Loop fingerprint bounds exceeded")

    visit(value, 0)
    encoded = json.dumps(
        value,
        sort_keys=True,
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
    ).encode("utf-8")
    if len(encoded) > MAX_BYTES:
        raise FingerprintLimitError("Loop fingerprint bounds exceeded")
    return encoded


class LoopDetector:
    def __init__(self, policy, *, clock=monotonic):
        self.policy = policy
        self.clock = clock
        self._key = secrets.token_bytes(32)
        self._lock = Lock()
        self._scopes: dict[str, _Scope] = {}
        self._pending: dict[int, tuple] = {}
        self._sequence = 0
        self._closed = self._halted = False
        self._completed = self._warnings = self._denials = self._stops = 0
        self._rejected = self._unknown = 0

    def _sign(self, domain, value):
        return hmac.digest(
            self._key, domain + b"\0" + _canonical(value), hashlib.sha256
        )

    @staticmethod
    def _pattern(state, next_action=None):
        history = list(state.history)
        if not history:
            return None
        candidates = []
        last = history[-1]

        # Poll timing is evidence metadata, not part of outcome identity.
        def word(record):
            return record.action, record.result, record.category

        n = 1
        while n < len(history) and word(history[-n - 1]) == word(last):
            n += 1
        if n >= 2 and (next_action is None or next_action == last.action):
            candidates.append(history[-n:])
        if len(history) >= 4 and word(history[-1]) != word(history[-2]):
            n = 2
            while n < len(history) and word(history[-n - 1]) == word(
                history[-(n % 2) - 1]
            ):
                n += 1
            if n >= 4 and (next_action is None or next_action == history[-2].action):
                candidates.append(history[-n:])
        if not candidates:
            return None
        records = max(
            candidates,
            key=lambda values: (
                len(values) - min(POLL_GRACE, sum(r.polled for r in values))
            ),
        )
        score = len(records) - min(POLL_GRACE, sum(r.polled for r in records))
        return (
            score,
            frozenset(word(record) for record in records),
            frozenset(record.action for record in records),
        )

    def before(
        self, scope_id: str, identity: str, params, *, read_only: bool
    ) -> LoopAdmission:
        if not self.policy.loop_detection:
            return LoopAdmission(LoopAction.ALLOW)
        if type(scope_id) is not str or not scope_id or len(scope_id) > 128:
            raise LoopStateError("Invalid loop scope")
        try:
            action = self._sign(b"call", [identity, params])
        except FingerprintLimitError:
            with self._lock:
                if self._closed:
                    raise LoopStateError("Loop detector is closed") from None
                self._rejected += 1
            raise
        with self._lock:
            if self._closed:
                raise LoopStateError("Loop detector is closed")
            if self._halted:
                return LoopAdmission(LoopAction.STOP)
            if scope_id not in self._scopes:
                if len(self._scopes) >= MAX_SCOPES:
                    raise LoopStateError("Loop scope capacity exceeded")
                self._scopes[scope_id] = _Scope()
            state = self._scopes[scope_id]
            pattern = self._pattern(state, action)
            if (
                state.blocked is None
                and pattern is not None
                and pattern[0] >= self.policy.loop_deny_after
            ):
                score, _, state.blocked = pattern
                state.blocked_score = min(score, self.policy.loop_stop_after - 2)
            if state.blocked is not None and action in state.blocked:
                state.blocked_score += 1
                self._denials += 1
                if state.blocked_score >= self.policy.loop_stop_after:
                    self._halted = True
                    self._stops += 1
                    return LoopAdmission(LoopAction.STOP)
                return LoopAdmission(LoopAction.DENY)
            if len(self._pending) >= MAX_PENDING:
                raise LoopStateError("Loop pending capacity exceeded")
            now = self.clock()
            polled = (
                read_only
                and state.last_read_at is not None
                and now - state.last_read_at >= POLL_INTERVAL
            )
            if read_only:
                state.last_read_at = now
            self._sequence += 1
            self._pending[self._sequence] = (
                scope_id,
                action,
                read_only,
                polled,
                state.epoch,
            )
            return LoopAdmission(LoopAction.ALLOW, self._sequence)

    def complete(
        self,
        ticket: int | None,
        outcome,
        *,
        error: bool = False,
        error_code: str | None = None,
        exception: bool = False,
    ) -> bool:
        if ticket is None:
            return False
        # Hash only bounded data, never repr(arbitrary_object) or exception text.
        try:
            result = self._sign(
                b"result", ["code", error_code] if error and error_code else outcome
            )
        except FingerprintLimitError:
            result = None
        with self._lock:
            entry = self._pending.pop(ticket, None)
            if entry is None or self._closed:
                return False
            scope_id, action, read_only, polled, epoch = entry
            state = self._scopes[scope_id]
            self._completed += 1
            category = "error" if error or exception else "read"
            if epoch != state.epoch and (read_only or category == "error"):
                self._unknown += 1
                return False
            previous = next(
                (r for r in reversed(state.history) if r.action == action), None
            )
            progress = (
                not error
                and not exception
                and (
                    not read_only
                    or (
                        previous is not None
                        and (previous.category != "read" or previous.result != result)
                    )
                )
            )
            if progress or result is None:
                state.epoch += 1
                state.history.clear()
                state.warned = state.blocked = None
                state.blocked_score = 0
                self._unknown += result is None
                if not read_only or result is None:
                    return False
            state.history.append(
                _Evidence(action, result, category, polled and category == "read")
            )
            pattern = self._pattern(state)
            if (
                pattern is not None
                and pattern[0] >= self.policy.loop_warn_after
                and state.warned != pattern[1]
            ):
                state.warned = pattern[1]
                self._warnings += 1
                return True
            return False

    def abandon(self, ticket: int | None):
        with self._lock:
            self._pending.pop(ticket, None)

    def close(self):
        with self._lock:
            self._closed = True
            self._key = b""
            self._scopes.clear()
            self._pending.clear()

    def snapshot(self) -> LoopSnapshot:
        with self._lock:
            return LoopSnapshot(
                self._completed,
                self._warnings,
                self._denials,
                self._stops,
                self._rejected,
                self._unknown,
                len(self._scopes),
                sum(len(scope.history) for scope in self._scopes.values()),
                len(self._pending),
            )
