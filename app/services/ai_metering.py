"""What an AI gateway call cost, read from SoundAI's answer (ADR ai-gateway/0001
D5). Pure: no I/O.

SoundAI reports `usage` (`prompt_tokens`, `completion_tokens`) in a
non-streamed body, and in a stream's last frame when the call asked for
`stream_options.include_usage`, which the gateway requires. When no usage
arrives (a stream cut short, a provider that leaves it out), the call is
charged an estimate at about four characters a token: the request body's bytes
for the prompt, the answer's text seen for the completion.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from typing import Any

# Fields of a choice's delta (stream) or message (non-stream) that carry text
# the model wrote: the answer and, for reasoning models, its reasoning (sent as
# `reasoning_content`, or `reasoning` by some servers).
_TEXT_FIELDS = ("content", "reasoning_content", "reasoning")
# A non-streamed answer is read whole to find its usage, up to this much; past
# it the text is still counted as it passes, but not parsed.
MAX_PARSED_BODY_BYTES = 8 * 1024 * 1024
# A stream's line is parsed up to this much; past it the line is counted as
# answer text as it passes and never held or parsed, so one endless line costs
# no more than any other stream.
MAX_STREAM_LINE_BYTES = 1024 * 1024


def estimate_tokens(characters: int) -> int:
    return math.ceil(max(characters, 0) / 4)


@dataclass(frozen=True)
class Usage:
    prompt_tokens: int
    completion_tokens: int


@dataclass(frozen=True)
class Charge:
    prompt_tokens: int | None
    completion_tokens: int | None
    charged_tokens: int
    estimated: bool


NOTHING = Charge(None, None, 0, False)


def read_usage(raw: Any) -> Usage | None:
    """OpenAI's `usage`, or None when it is missing or not two non-negative
    integers (a bool is not one)."""
    if not isinstance(raw, dict):
        return None
    prompt = _count(raw.get("prompt_tokens"))
    completion = _count(raw.get("completion_tokens"))
    if prompt is None or completion is None:
        return None
    return Usage(prompt, completion)


def _count(n: Any) -> int | None:
    if isinstance(n, int) and not isinstance(n, bool) and n >= 0:
        return n
    return None


def _text_in(part: Any) -> int:
    """The characters the model wrote in a delta or a message: its text and
    reasoning, and each tool call's name and arguments (ADR ai-gateway/0002
    D8), as a tool-call answer carries no `content`."""
    if not isinstance(part, dict):
        return 0
    chars = sum(len(v) for f in _TEXT_FIELDS if isinstance(v := part.get(f), str))
    calls = part.get("tool_calls")
    if isinstance(calls, list):
        for call in calls:
            function = call.get("function") if isinstance(call, dict) else None
            if isinstance(function, dict):
                chars += sum(
                    len(v)
                    for f in ("name", "arguments")
                    if isinstance(v := function.get(f), str)
                )
    return chars


def _choices(obj: dict[str, Any]) -> list[Any]:
    choices = obj.get("choices")
    return choices if isinstance(choices, list) else []


def charge_for(usage: Usage | None, body_bytes: int, text_chars: int) -> Charge:
    """The reported usage when there is one, else the estimate."""
    if usage is not None:
        return Charge(
            usage.prompt_tokens,
            usage.completion_tokens,
            usage.prompt_tokens + usage.completion_tokens,
            False,
        )
    return Charge(
        None,
        None,
        estimate_tokens(body_bytes) + estimate_tokens(text_chars),
        True,
    )


class StreamMeter:
    """Reads a Chat Completions event stream as it passes: the last `usage`
    any frame carried, how much text the model wrote, and whether `[DONE]` was
    seen. Chunks may split lines anywhere; a line that isn't a JSON `data:`
    frame is skipped, and one longer than MAX_STREAM_LINE_BYTES is counted as
    text, unparsed. Each byte is looked at once: only the new chunk is searched
    for line ends."""

    def __init__(self) -> None:
        self.usage: Usage | None = None
        self.text_chars = 0
        self.done = False
        self._pending = bytearray()
        self._overlong = False

    def feed(self, chunk: bytes) -> None:
        start = 0
        while (end := chunk.find(b"\n", start)) >= 0:
            self._keep(chunk[start:end])
            self._end_line()
            start = end + 1
        self._keep(chunk[start:])

    def finish(self) -> None:
        self._end_line()

    def _keep(self, part: bytes) -> None:
        if self._overlong:
            self.text_chars += len(part)
        elif len(self._pending) + len(part) > MAX_STREAM_LINE_BYTES:
            self.text_chars += len(self._pending) + len(part)
            self._pending.clear()
            self._overlong = True
        else:
            self._pending += part

    def _end_line(self) -> None:
        if self._overlong:
            self._overlong = False
        elif self._pending:
            self._line(bytes(self._pending))
            self._pending.clear()

    def _line(self, raw: bytes) -> None:
        line = raw.strip()
        if not line.startswith(b"data:"):
            return
        data = line[len(b"data:") :].strip()
        if data == b"[DONE]":
            self.done = True
            return
        try:
            frame = json.loads(data)
        except (ValueError, RecursionError):
            return
        if not isinstance(frame, dict):
            return
        for choice in _choices(frame):
            if isinstance(choice, dict):
                self.text_chars += _text_in(choice.get("delta"))
        usage = read_usage(frame.get("usage"))
        if usage is not None:
            self.usage = usage


class BodyMeter:
    """A non-streamed answer: kept (up to MAX_PARSED_BODY_BYTES) and read once
    it ends."""

    def __init__(self) -> None:
        self.usage: Usage | None = None
        self.text_chars = 0
        self.done = True
        self._body = bytearray()
        self._seen = 0

    def feed(self, chunk: bytes) -> None:
        self._seen += len(chunk)
        if len(self._body) + len(chunk) <= MAX_PARSED_BODY_BYTES:
            self._body += chunk

    def finish(self) -> None:
        try:
            body = json.loads(bytes(self._body)) if self._body else None
        except (ValueError, RecursionError, UnicodeDecodeError):
            body = None
        if not isinstance(body, dict):
            # Unparseable or too large: charge what passed as answer text.
            self.text_chars = self._seen
            return
        self.usage = read_usage(body.get("usage"))
        for choice in _choices(body):
            if isinstance(choice, dict):
                self.text_chars += _text_in(choice.get("message"))
