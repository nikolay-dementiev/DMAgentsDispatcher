"""Adds what the run's work log says to the facts a cleanup works from (attribution layer 7)."""

from dataclasses import replace

from agents_dispatcher.application.ports import BootIdentity, ProcessLogReader
from agents_dispatcher.domain.attribution import RunFacts
from agents_dispatcher.domain.run import RunId


def with_logged(
    facts: RunFacts, run_id: RunId, reader: ProcessLogReader | None, boot: BootIdentity | None
) -> tuple[RunFacts, tuple[str, ...]]:
    """Return the facts with the logged processes and the running boot, and notes on a gap.

    Without a reader the layer adds nothing. A log that could not be read whole adds what was
    read and says so; it never widens what is signalled.
    """
    if reader is None:
        return facts, ()
    read = reader.logged(run_id)
    notes = (
        (f"the work log of the run could not be read whole: {read.problem}",)
        if read.problem
        else ()
    )
    boot_id = boot.boot_id() if boot is not None else None
    return replace(facts, logged=read.processes, boot_id=boot_id), notes
