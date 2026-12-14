"""The signal supplement (T-E5): telnet, plus the one thing it cannot read.

Against the fake matrix over real sockets on both wires at once, which is exactly the arrangement
this class creates in production.

The premise was established on hardware rather than assumed. Two probe rounds tried 32 command
spellings for a telnet signal query -- ``GET IN1 SIG``, ``SIGNAL``, ``STA``, ``HDMI``, ``RES``,
``5V``, ``HPD``, ``CONNECT``, ``ACTIVE``, ``LINK``, and the ``OUT``/bare variants -- and every one
answered ``CMD ERR`` against known-good controls (``GET IN1 EDID`` -> ``IN1 EDID 30``,
``GET OUT1 STREAM`` -> ``OUT1 STREAM ON``). ``GET STA`` carries no signal line either: 50 lines,
of which the 6 the grammar drops are all network configuration.
"""

from __future__ import annotations

import asyncio
import logging
import sys
from pathlib import Path

import aiohttp
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

from avpro.client import AvProClient
from avpro.supplement import SupplementedTransport
from avpro.telnet_client import TelnetTransport
from fake_avpro import FakeMatrix

pytestmark = pytest.mark.enable_socket


@pytest.fixture
async def session():
    async with aiohttp.ClientSession() as s:
        yield s


async def _supplemented(session, fake: FakeMatrix, *, interval: float = 3600) -> tuple:
    """A connected supplement. The default interval is long enough never to fire on its own."""
    telnet = TelnetTransport(f"127.0.0.1:{fake.telnet_port}")
    supplemented = SupplementedTransport(telnet, AvProClient(session, fake.host), interval=interval)
    await supplemented.async_connect()
    return supplemented, telnet


# ---------------------------------------------------------------------------------------------
# The gap it exists to close
# ---------------------------------------------------------------------------------------------


async def test_telnet_alone_cannot_read_signal(session) -> None:
    """The premise, asserted rather than trusted.

    If a future firmware starts reporting signal over telnet, this fails and the whole class can
    be deleted -- which is the outcome worth noticing.
    """
    async with FakeMatrix() as fake:
        telnet = TelnetTransport(f"127.0.0.1:{fake.telnet_port}")
        await telnet.async_connect()
        try:
            assert not telnet.capabilities.can_read("signal")
            census = await telnet.async_read_all()
            assert not [key for key in census.values if key.startswith("signal_")]
        finally:
            await telnet.async_disconnect()


async def test_the_supplement_makes_signal_readable(session) -> None:
    """T-E5. The capability is what drives entity creation, so it has to change too."""
    async with FakeMatrix() as fake:
        supplemented, _ = await _supplemented(session, fake)
        try:
            assert supplemented.capabilities.can_read("signal")
            # Still not writable: no endpoint on either wire sets a measurement.
            assert not supplemented.capabilities.can_write("signal")
        finally:
            await supplemented.async_disconnect()


async def test_the_census_carries_signal(session) -> None:
    """T-E5. Signal has to arrive with the census, not after it.

    Entities are created from the census. Signal arriving a tick later would mean the capability
    check ran before it was known, and the entities would never exist.
    """
    async with FakeMatrix() as fake:
        supplemented, _ = await _supplemented(session, fake)
        try:
            census = await supplemented.async_read_all()
            assert census.complete is True
            signals = {k: v for k, v in census.values.items() if k.startswith("signal_")}
            assert len(signals) == 4, f"expected four signal keys, got {signals}"
            # And everything telnet contributes is still there.
            assert census.values["video_route_1"] == 1
            assert census.values["stream_1"] is True
        finally:
            await supplemented.async_disconnect()


# ---------------------------------------------------------------------------------------------
# It must not make anything worse
# ---------------------------------------------------------------------------------------------


async def test_a_failing_signal_read_does_not_break_the_census(session) -> None:
    """A supplement that could fail an update would make the transport less reliable than before.

    The web server being unreachable must not take routing unavailable, which telnet is reporting
    perfectly well.
    """
    async with FakeMatrix() as fake:
        telnet = TelnetTransport(f"127.0.0.1:{fake.telnet_port}")
        # A client pointed at a closed port: reachable device, dead HTTP.
        supplemented = SupplementedTransport(
            telnet, AvProClient(session, "127.0.0.1:1"), interval=3600
        )
        await supplemented.async_connect()
        try:
            census = await supplemented.async_read_all()
            assert census.complete is True
            assert census.values["video_route_1"] == 1, "telnet's contribution was lost"
            assert not [k for k in census.values if k.startswith("signal_")]
        finally:
            await supplemented.async_disconnect()


async def test_commands_go_to_the_primary_never_over_http(session) -> None:
    """The supplement reads. Writing is the primary's job, always."""
    async with FakeMatrix() as fake:
        supplemented, _ = await _supplemented(session, fake)
        try:
            fake.requests.clear()
            await supplemented.async_command("video_route_1", 3)
            await asyncio.sleep(0.3)

            assert fake.state.video_routes[0] == 3
            assert fake.requests == [], f"a command leaked onto HTTP: {fake.requests}"
            assert any("SET OUT1 VS IN3" in c.upper() for c in fake.telnet_commands)
        finally:
            await supplemented.async_disconnect()


async def test_the_refresh_picks_up_a_signal_change(session) -> None:
    """A refresh means "read whatever is due", and signal is due on every one.

    The first version of this class left signal out of ``async_refresh``, on the reasoning that a
    timer already polls it. That made the timer the only path to a fresh reading: an explicit
    refresh returned stale signal, and the 60 s safety net stopped covering the one field that
    never pushes. CI caught it as an output still reporting "on" after every source went dark.
    """
    async with FakeMatrix() as fake:
        supplemented, _ = await _supplemented(session, fake)
        try:
            census = await supplemented.async_read_all()
            assert census.values["signal_1"], "the fake should start with a live signal"

            fake.state.signals = ["", "", "", ""]
            report = await supplemented.async_refresh()

            assert not report.values["signal_1"], "the refresh returned a stale signal"
            # And it is still the primary that answers for everything telnet owns.
            assert report.values["video_route_1"] == 1
        finally:
            await supplemented.async_disconnect()


async def test_the_refresh_reads_signal_and_nothing_else_over_http(session) -> None:
    """One endpoint. Anything else would be the hedging the transport rule forbids."""
    async with FakeMatrix() as fake:
        supplemented, _ = await _supplemented(session, fake)
        try:
            fake.requests.clear()
            await supplemented.async_refresh()
            endpoints = {r.split("?")[0] for r in fake.requests}
            assert endpoints == {"INFDivSta.CGI"}, f"unexpected HTTP traffic: {fake.requests}"
        finally:
            await supplemented.async_disconnect()


# ---------------------------------------------------------------------------------------------
# The timer
# ---------------------------------------------------------------------------------------------


async def test_signal_is_polled_on_its_own_interval_and_pushed(session) -> None:
    """T-E5. Signal does not push, so the supplement polls it and pushes the result itself.

    Delivered through the same subscriber path telnet uses, so the coordinator handles it exactly
    like any other push and needs no knowledge that a second wire exists.
    """
    async with FakeMatrix() as fake:
        supplemented, _ = await _supplemented(session, fake, interval=0.2)
        received: list[dict] = []
        supplemented.subscribe(lambda report: received.append(dict(report.values)))
        try:
            for _ in range(30):
                await asyncio.sleep(0.1)
                if any(k.startswith("signal_") for r in received for k in r):
                    break

            signal_reports = [r for r in received if any(k.startswith("signal_") for k in r)]
            assert signal_reports, "the signal poll never delivered anything"
            assert all(r for r in signal_reports), "an empty report was dispatched"
        finally:
            await supplemented.async_disconnect()


async def test_a_telnet_push_still_reaches_subscribers(session) -> None:
    """The supplement wraps the primary, so it must not swallow what the primary volunteers."""
    async with FakeMatrix() as fake:
        supplemented, _ = await _supplemented(session, fake)
        received: list[dict] = []
        supplemented.subscribe(lambda report: received.append(dict(report.values)))
        try:
            await fake.push_telnet("OUT1 VS IN4\r\n")
            for _ in range(30):
                await asyncio.sleep(0.1)
                if any(r.get("video_route_1") == 4 for r in received):
                    break
            assert any(r.get("video_route_1") == 4 for r in received), (
                "a telnet push did not reach subscribers through the supplement"
            )
        finally:
            await supplemented.async_disconnect()


async def test_disconnect_stops_the_poll_and_releases_the_socket(session) -> None:
    """A timer surviving disconnect would keep polling a device nobody is watching."""
    async with FakeMatrix() as fake:
        supplemented, telnet = await _supplemented(session, fake, interval=0.1)
        assert supplemented.connected

        await supplemented.async_disconnect()
        assert not supplemented.connected
        assert not telnet.connected

        fake.requests.clear()
        await asyncio.sleep(0.4)
        assert fake.requests == [], "the signal poll outlived the connection"


# ---------------------------------------------------------------------------------------------
# Disconnecting when the caller is itself cancelled
# ---------------------------------------------------------------------------------------------
#
# `async_disconnect` cancels the poll and waits for it. It used to wait inside
# `contextlib.suppress(asyncio.CancelledError)`, which meant to swallow the poll's own
# CancelledError but also swallowed the caller's, if the caller was cancelled during the wait
# (Home Assistant cancelling an unload that took too long, say). The caller then carried on as if
# nothing had happened. The poll here stands in for one that takes a moment to wind down once
# cancelled, so the caller can be cancelled while it waits.

#: How long the stand-in poll takes to wind down. Only a plain disconnect waits it out: cancelling
#: the caller reaches the poll too, and cuts its wind-down short.
WIND_DOWN = 0.2

#: The two ways a cancelled poll can end: re-raising its CancelledError, or absorbing every
#: cancellation and returning normally. In the second, asyncio hands the caller's cancellation
#: to the poll, the poll absorbs it, and the caller's wait returns without raising. Only the
#: caller's `cancelling()` count still records it.
POLL_ENDINGS = pytest.mark.parametrize(
    "absorbs", [False, True], ids=["poll-ends-cancelled", "poll-absorbs-cancellation"]
)


class _SlowToStop:
    """Runs a background loop, and winds down for a moment once the loop is cancelled."""

    def __init__(self, run, *, absorbs: bool) -> None:
        self._run = run
        self._absorbs = absorbs
        self.running = asyncio.Event()
        self.stopping = asyncio.Event()

    async def __call__(self) -> None:
        self.running.set()
        try:
            await self._run()
        except asyncio.CancelledError:
            self.stopping.set()
            try:
                await asyncio.sleep(WIND_DOWN)
            except asyncio.CancelledError:
                if not self._absorbs:
                    raise
            if not self._absorbs:
                raise


async def _supplemented_slow_to_stop(session, fake: FakeMatrix, monkeypatch, *, absorbs: bool):
    """A connected supplement whose signal poll takes a moment to finish once cancelled.

    Returns once the poll is running: a task cancelled before its first step never runs at all.
    """
    telnet = TelnetTransport(f"127.0.0.1:{fake.telnet_port}")
    supplemented = SupplementedTransport(telnet, AvProClient(session, fake.host), interval=3600)
    poll = _SlowToStop(supplemented._poll_signal, absorbs=absorbs)
    monkeypatch.setattr(supplemented, "_poll_signal", poll)
    await supplemented.async_connect()
    await poll.running.wait()
    return supplemented, telnet, poll


def _assert_disconnected(
    supplemented: SupplementedTransport, telnet: TelnetTransport, poll, writer
):
    """Everything a disconnect has to do: stop the poll, unsubscribe, close the socket."""
    assert poll.done(), "the signal poll is still running"
    assert supplemented._task is None, "the supplement still holds the poll task"
    assert supplemented._unsubscribe_primary is None, "the supplement is still subscribed"
    assert telnet._subscribers == [], "the primary still calls the supplement back"
    assert not telnet.connected
    assert writer.is_closing(), "the telnet socket was never closed"
    assert telnet._writer is None and telnet._reader is None, "the primary holds the socket"
    assert telnet._reader_task is None, "the primary still holds its read loop"


@POLL_ENDINGS
async def test_a_caller_cancelled_during_disconnect_stays_cancelled(
    session, monkeypatch, absorbs: bool
) -> None:
    """The caller's cancellation reaches it, and the disconnect still finishes its cleanup."""
    async with FakeMatrix() as fake:
        supplemented, telnet, stand_in = await _supplemented_slow_to_stop(
            session, fake, monkeypatch, absorbs=absorbs
        )
        poll, writer = supplemented._task, telnet._writer

        caller = asyncio.create_task(supplemented.async_disconnect())
        await stand_in.stopping.wait()  # the poll has been cancelled and is winding down
        caller.cancel()
        await asyncio.wait([caller])

        assert caller.cancelled(), (
            "async_disconnect swallowed its caller's cancellation and returned normally"
        )
        _assert_disconnected(supplemented, telnet, poll, writer)


@POLL_ENDINGS
async def test_a_plain_disconnect_waits_for_the_poll_and_returns(
    session, monkeypatch, absorbs: bool
) -> None:
    """With no cancelled caller, the poll's own CancelledError is swallowed and nothing raises."""
    async with FakeMatrix() as fake:
        supplemented, telnet, stand_in = await _supplemented_slow_to_stop(
            session, fake, monkeypatch, absorbs=absorbs
        )
        poll, writer = supplemented._task, telnet._writer

        await supplemented.async_disconnect()

        assert stand_in.stopping.is_set(), "the poll was never cancelled"
        current = asyncio.current_task()
        assert current is not None and current.cancelling() == 0
        _assert_disconnected(supplemented, telnet, poll, writer)


async def test_the_poll_is_quiet_when_home_assistant_closes_the_session(caplog) -> None:
    """Shutdown is not an error, and the poll must not log one.

    Home Assistant does not unload config entries when it stops. It detaches its shared HTTP
    session at ``EVENT_HOMEASSISTANT_CLOSE``, the last stage of shutdown, and the signal poll,
    a task of this class's own that nothing has cancelled yet, is still ticking when that
    happens. aiohttp answers a closed session with ``RuntimeError``, not a ``ClientError``,
    so it went past the client's mapping and ``_read_signal``'s handler and reached the poll's
    catch-all: ``signal poll raised; continuing`` at ERROR, once per tick until the process
    ended. That was seen twice, 5 s apart, during a restart.

    ``detach()`` is the call Home Assistant makes, so the test makes it too.
    """
    caplog.set_level(logging.DEBUG, logger="avpro")
    session = aiohttp.ClientSession()
    connector = session.connector
    assert connector is not None
    try:
        async with FakeMatrix() as fake:
            supplemented, _ = await _supplemented(session, fake, interval=0.1)
            try:
                session.detach()
                caplog.clear()
                await asyncio.sleep(0.5)

                errors = [r for r in caplog.records if r.levelno >= logging.ERROR]
                assert errors == [], f"shutdown logged an error: {errors[0].getMessage()}"
                # And the poll did tick against the closed session: the failure is recorded,
                # at the level the supplement uses for any HTTP read that fails.
                assert any(
                    r.levelno == logging.DEBUG and "HTTP session closed" in r.getMessage()
                    for r in caplog.records
                ), "the poll never ran after the session closed"
            finally:
                await supplemented.async_disconnect()
    finally:
        await connector.close()


async def test_a_surprise_in_the_poll_is_still_an_error_naming_its_type(
    session, caplog, monkeypatch
) -> None:
    """The quiet shutdown must not cost the loud failure while running.

    Anything other than a failed HTTP read escaping the poll is a defect in this integration,
    since ``_read_signal`` is written never to raise. That stays an ERROR with its traceback,
    and the message names the exception's type, so the line says what happened even where
    the traceback is not shown. The loop also survives it, as before.
    """
    caplog.set_level(logging.DEBUG, logger="avpro")
    async with FakeMatrix() as fake:
        client = AvProClient(session, fake.host)
        telnet = TelnetTransport(f"127.0.0.1:{fake.telnet_port}")
        supplemented = SupplementedTransport(telnet, client, interval=0.1)
        await supplemented.async_connect()

        async def _unforeseen(endpoint):
            raise ValueError("an unforeseen body")

        monkeypatch.setattr(client, "async_read", _unforeseen)
        try:
            for _ in range(30):
                await asyncio.sleep(0.1)
                if len([r for r in caplog.records if r.levelno >= logging.ERROR]) >= 2:
                    break

            errors = [r for r in caplog.records if r.levelno >= logging.ERROR]
            assert len(errors) >= 2, "the poll did not survive the failure, or never logged it"
            assert errors[0].levelno == logging.ERROR
            assert errors[0].exc_info is not None, "the traceback was dropped"
            message = errors[0].getMessage()
            assert "signal poll raised" in message
            assert "ValueError" in message, f"the type is not in the message: {message}"
        finally:
            await supplemented.async_disconnect()


async def test_it_presents_itself_as_the_primary(session) -> None:
    """Diagnostics and the interval logic both branch on this; it must say telnet."""
    async with FakeMatrix() as fake:
        supplemented, telnet = await _supplemented(session, fake)
        try:
            assert supplemented.name == "telnet"
            assert supplemented.pushes is True
            assert supplemented.host == telnet.host
        finally:
            await supplemented.async_disconnect()
