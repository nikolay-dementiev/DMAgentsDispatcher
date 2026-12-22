"""Where a command's reply goes on standard output, in the format the caller chose."""

import json
from typing import TextIO, assert_never

from agents_dispatcher.application.attention import AttentionReader
from agents_dispatcher.application.call_warnings import CallWarnings
from agents_dispatcher.application.reply import (
    Answer,
    Failure,
    Reply,
    Result,
    Success,
    error_values,
    reply_to,
)
from agents_dispatcher.domain.views import escape_controls
from agents_dispatcher.interfaces.cli.text_view import render_text

JSON = "json"
TEXT = "text"
FORMATS = (JSON, TEXT)


class Output:
    """Standard output with a format: JSON for a program, text for a person."""

    def __init__(
        self,
        stream: TextIO,
        *,
        text: bool = False,
        operation: str | None = None,
        warnings: CallWarnings | None = None,
        attention: AttentionReader | None = None,
    ) -> None:
        """Keep the stream, the format and the operation the replies are about."""
        self._stream = stream
        self._text = text
        self._operation = operation
        self._warnings = warnings
        self._attention = attention
        self._answered = False

    @property
    def answered(self) -> bool:
        """Return whether a reply went out, whole or possibly in part."""
        return self._answered

    def emit(self, result: Result[Answer]) -> None:
        """Print one reply: the envelope as JSON, or what it says as text."""
        told = self._warnings.taken() if self._warnings is not None else ()
        items, noticed = self._attention.read() if self._attention is not None else (None, ())
        reply = reply_to(self._operation, result, (*told, *noticed), items)
        if self._text:
            self._write(_as_text(reply))
        else:
            self._write(json.dumps(reply.as_dict(), indent=2) + "\n")

    def _write(self, text: str) -> None:
        """Mark the answer as begun, then write: a half-written object is never followed."""
        self._answered = True
        try:
            self._stream.write(text)
        except UnicodeEncodeError:  # the text is encoded whole, so nothing of it went out
            self._answered = False
            raise


def _as_text(reply: Reply) -> str:
    """Return the answer or the error for a person, then each warning; no frame."""
    match reply.result:
        case Success(payload):
            shown = render_text(payload)
        case Failure(error):
            values = error_values(error)
            body = {"code": values.pop("code"), "message": values.pop("message")}
            shown = render_text({"error": body} | values)
        case _ as never:
            assert_never(never)
    lines = [
        escape_controls(f"warning {notice.code}: {notice.message}") + "\n"
        for notice in reply.warnings
    ]
    lines += [
        escape_controls(f"attention {item.code}: {item.message} ({item.remedy})") + "\n"
        for item in reply.attention or ()
    ]
    return shown + "".join(lines)
