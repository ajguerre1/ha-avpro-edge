"""The interface both wires satisfy, and the one helper their disconnects share.

Declarations, plus :func:`async_stop_task`. No I/O, no Home Assistant imports.

The coordinator talks to a ``Transport`` and never to a telnet or HTTP client directly, so adding
the second wire changed no code above this line. ``subscribe`` exists on both implementations even
though only telnet ever calls back: the coordinator polls when ``pushes`` is False and treats a
push as an early result when it is True, rather than branching on which transport it holds.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from .report import DeviceReport


class TransportError(Exception):
    """A wire failed. The base every transport's connection failure must derive from.

    **This exists because its absence cost an outage its diagnosis.** The coordinator caught
    ``AvProConnectionError`` and ``UnsupportedCommand`` -- both HTTP-path types, written when HTTP
    was the only wire -- and telnet's ``TelnetError`` was not in the list. Telnet then became the
    primary transport and nobody revisited the handler, so on the wire that carries almost every
    installation, a device being switched off raised straight through: no ``UpdateFailed``, no
    once-per-outage warning, and a full traceback logged at ERROR reading ``Unexpected error
    fetching data`` -- which describes a bug in the integration, not a matrix somebody unplugged.

    Measured 2026-08-31, by cutting power to the real unit. The entities did go unavailable, so
    the fault was invisible from the outside; only the log said what had happened, and it said the
    wrong thing.

    The coordinator holds a ``Transport``. It is not supposed to know which wire it has, so it
    cannot be expected to name each wire's exceptions -- naming them is what let one go missing.
    Catching this base means the next transport is covered before it is written.
    """


@dataclass(frozen=True, slots=True)
class TransportCapabilities:
    """What this wire can actually do, so entities are created from fact rather than hope.

    Extends the mechanism the HTTP transport already uses for endpoints a firmware lacks: a
    capability that is absent means no entity, rather than an entity that reads unknown forever.
    """

    #: State-key kinds this transport can read. ``{"video_route", "stream", ...}``
    readable: frozenset[str] = field(default_factory=frozenset)
    #: State-key kinds this transport can write. Usually the same set, but not necessarily --
    #: signal is readable and not writable, and on some firmware the reverse happens.
    writable: frozenset[str] = field(default_factory=frozenset)
    #: True when the device volunteers changes rather than having to be asked.
    pushes: bool = False

    def can_read(self, kind: str) -> bool:
        return kind in self.readable

    def can_write(self, kind: str) -> bool:
        return kind in self.writable

    def without(self, *kinds: str) -> TransportCapabilities:
        """A copy with some kinds removed, for a firmware that turns out to lack them."""
        dropped = frozenset(kinds)
        return TransportCapabilities(
            readable=self.readable - dropped,
            writable=self.writable - dropped,
            pushes=self.pushes,
        )


@runtime_checkable
class Transport(Protocol):
    """What the coordinator may assume, whichever wire is in use."""

    @property
    def name(self) -> str:
        """Short identifier for logs and diagnostics: ``"telnet"`` or ``"http"``."""

    @property
    def host(self) -> str: ...

    @property
    def capabilities(self) -> TransportCapabilities: ...

    @property
    def pushes(self) -> bool:
        """Whether the device volunteers changes on this wire."""

    @property
    def connected(self) -> bool:
        """Whether this transport is currently usable.

        On a wire that holds a socket this is a real question. On a stateless one it is always
        true, and saying so is better than leaving the attribute off: a caller should be able to
        ask without first working out which wire it is holding.
        """

    async def async_connect(self) -> None:
        """Prepare to talk to the device. A no-op for a stateless transport."""

    async def async_disconnect(self) -> None:
        """Release anything held. Must be safe to call when never connected."""

    async def async_read_all(self) -> DeviceReport:
        """Read everything this transport can, as a census."""

    async def async_refresh(self) -> DeviceReport:
        """Read whatever is due now.

        For a pushing transport this is the periodic safety net; for a polling one it is the
        tiered poll. Either way the caller does not need to know which.
        """

    async def async_command(self, key: str, value: Any) -> None:
        """Set one canonical state key. Raises on refusal or transport failure."""

    def subscribe(self, on_report: Callable[[DeviceReport], None]) -> Callable[[], None]:
        """Register a callback for unsolicited reports. Returns an unsubscribe callable.

        A transport that never pushes still accepts a subscriber and simply never calls it, so
        the coordinator has no special case.
        """


async def async_stop_task(task: asyncio.Task[Any]) -> None:
    """Cancel a background task and wait for it to end, without hiding the caller's cancellation.

    The CancelledError the stopped task ends with is expected, and is swallowed. The caller's own
    is not. Both disconnects used to wait inside ``contextlib.suppress(asyncio.CancelledError)``,
    and if the caller was cancelled during the wait (Home Assistant cancelling an unload that ran
    too long, say), asyncio passed that cancellation on to the task being awaited. It came back
    as the same CancelledError the task was always going to end with, the suppression swallowed
    both, and the caller carried on as if it had never been cancelled. ``cancelling()`` tells the
    two apart: it counts the caller's pending cancellation requests, and stopping the task never
    adds to it.

    A task can also absorb the cancellation passed on to it and return normally, and then the
    wait returns without raising. The count still holds the request, so it is checked after a
    normal return too.

    Anything else the task ended with propagates, as it did before. Callers do their own cleanup
    in ``finally``, so it still happens when this raises.
    """
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        if _cancelling():
            raise
        return
    if _cancelling():
        raise asyncio.CancelledError


def _cancelling() -> bool:
    """Whether the running task has a cancellation request still pending."""
    current = asyncio.current_task()
    return current is not None and current.cancelling() > 0
