"""Where a command's object goes on standard output, in the format the caller chose."""

import json
from collections.abc import Mapping
from typing import TextIO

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
        """Return whether an object was written, also when the stream failed while writing it."""
        return self._answered

    def emit(self, value: Mapping[str, object]) -> None:
        """Print one object."""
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
        self._stream.write(text)
