"""Where a command's object goes on standard output, in the format the caller chose."""

import json
from collections.abc import Mapping
from typing import TextIO

from agents_dispatcher.application.reply import Payload, ReplyError, ResultWith, unframed
from agents_dispatcher.interfaces.cli.text_view import render_text

JSON = "json"
TEXT = "text"
FORMATS = (JSON, TEXT)


class Output:
    """Standard output with a format: JSON for a program, text for a person."""

    def __init__(self, stream: TextIO, *, text: bool = False) -> None:
        """Keep the stream and whether objects are shown as text."""
        self._stream = stream
        self._text = text
        self._answered = False

    @property
    def answered(self) -> bool:
        """Return whether an object went out, whole or possibly in part."""
        return self._answered

    def emit(self, result: ResultWith[Payload, ReplyError]) -> None:
        """Print one result."""
        value = unframed(result)
        if self._text:
            self._write(render_text(value))
        else:
            self._write(json.dumps(value, indent=2) + "\n")

    def stored(self, raw_json: str, parsed: Mapping[str, object]) -> None:
        """Print a stored report: its own text as stored in JSON, the rendered object as text."""
        if self._text:
            self._write(render_text(parsed))
        else:
            self._write(raw_json + "\n")

    def _write(self, text: str) -> None:
        """Mark the answer as begun, then write: a half-written object is never followed."""
        self._answered = True
        try:
            self._stream.write(text)
        except UnicodeEncodeError:  # the text is encoded whole, so nothing of it went out
            self._answered = False
            raise
