"""The telnet transport, against the fake matrix over real sockets (T-N7..T-N13).

Real asyncio streams, real TCP, the real line grammar. The fake serves both wires from one
in-memory model, so a telnet write is visible to an HTTP read -- which is what makes the fallback
path testable at all.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

from avpro.models import AudioDelay, BindMode, ImageEnhancement, LcdTimeout, ScalerMode
from avpro.report import DeviceReport
from avpro.telnet_client import TelnetBusy, TelnetError, TelnetTransport
from fake_avpro import FakeMatrix

pytestmark = pytest.mark.enable_socket


async def _connected(fake: FakeMatrix, **kwargs) -> TelnetTransport:
    transport = TelnetTransport(f"127.0.0.1:{fake.telnet_port}", **kwargs)
    await transport.async_connect()
    return transport


# ---------------------------------------------------------------------------------------------
# T-N8 -- one command reads the whole device
# ---------------------------------------------------------------------------------------------


async def test_get_sta_returns_a_complete_census() -> None:
    async with FakeMatrix() as fake:
        transport = await _connected(fake)
        try:
            report = await transport.async_read_all()
        finally:
            await transport.async_disconnect()

    assert report.complete
    assert report.get("video_route_1") == 1
    assert report.get("bind_mode") is BindMode.MATRIX
    # The five kinds HTTP has no status endpoint for -- the reason telnet is primary.
    assert report.get("stream_1") is True
    assert report.get("input_power_1") is True
    assert report.get("key_lock") is False
    assert report.get("lcd_timeout") is LcdTimeout.SECONDS_30
    assert report.get("address") == "00"


async def test_the_census_arrives_as_one_report_not_forty_five() -> None:
    """Lines are gathered until the stream quiets, so a multi-line dump is a single update."""
    async with FakeMatrix() as fake:
        transport = await _connected(fake)
        try:
            report = await transport.async_read_all()
        finally:
            await transport.async_disconnect()
    assert len(report.values) > 40


async def test_the_edid_index_decodes_to_the_same_option_key_as_http() -> None:
    async with FakeMatrix() as fake:
        transport = await _connected(fake)
        try:
            report = await transport.async_read_all()
        finally:
            await transport.async_disconnect()
    assert report.get("edid_1") == "user_1"  # telnet 30 == HTTP EDIDU1


# ---------------------------------------------------------------------------------------------
# T-N9 -- pushes
# ---------------------------------------------------------------------------------------------


async def test_a_change_is_pushed_and_names_only_what_moved() -> None:
    async with FakeMatrix() as fake:
        transport = await _connected(fake)
        received: list[DeviceReport] = []
        transport.subscribe(received.append)
        try:
            await transport.async_read_all()
            await transport.async_command("video_route_1", 3)
            await asyncio.sleep(0.3)
        finally:
            await transport.async_disconnect()

    pushes = [r for r in received if "video_route_1" in r]
    assert pushes, "no push arrived for the change"
    assert pushes[-1].get("video_route_1") == 3
    assert not pushes[-1].complete  # a push is partial, not a census
    assert set(pushes[-1].values) == {"video_route_1"}


async def test_unsubscribing_stops_the_callbacks() -> None:
    async with FakeMatrix() as fake:
        transport = await _connected(fake)
        received: list[DeviceReport] = []
        unsubscribe = transport.subscribe(received.append)
        unsubscribe()
        try:
            await transport.async_command("video_route_1", 2)
            await asyncio.sleep(0.3)
        finally:
            await transport.async_disconnect()
    assert received == []


# ---------------------------------------------------------------------------------------------
# T-N13 / the faults
# ---------------------------------------------------------------------------------------------


async def test_a_taken_socket_is_reported_as_busy_not_as_a_failure() -> None:
    """The real unit accepts the TCP connection and then says nothing while its slot is held.

    The distinction matters: busy means fall back to HTTP, failure means the device is not there.
    """
    async with FakeMatrix(faults={"telnet-busy"}) as fake:
        transport = TelnetTransport(f"127.0.0.1:{fake.telnet_port}")
        # Shorten the wait; the behaviour under test is which exception, not how long.
        import avpro.telnet_client as tc

        original, tc.CONNECT_TIMEOUT = tc.CONNECT_TIMEOUT, 0.5
        try:
            with pytest.raises(TelnetBusy):
                await transport.async_connect()
        finally:
            tc.CONNECT_TIMEOUT = original


async def test_nothing_listening_is_a_plain_error_not_busy() -> None:
    async with FakeMatrix(faults={"telnet-refused"}) as fake:
        assert fake.telnet_port is None
        transport = TelnetTransport("127.0.0.1:1")
        with pytest.raises(TelnetError) as caught:
            await transport.async_connect()
        assert not isinstance(caught.value, TelnetBusy)


async def test_a_dropped_idle_connection_is_noticed_and_recovered() -> None:
    """The client must not sit on a dead socket believing it is connected.

    This asserted that the next read **raises**, which was the honest description of the client
    at the time and is no longer the behaviour worth having. Noticing was only ever half the job:
    the client noticed and then stayed dead, so on the real matrix a reboot left every entity
    unavailable until somebody reloaded the entry by hand (P2).

    A read against a dropped session now reconnects and returns data. The failure this guards
    against is the same one either way -- a read hanging for ever on a socket nobody is on the
    other end of.
    """
    async with FakeMatrix(faults={"telnet-drops-idle"}) as fake:
        transport = await _connected(fake)
        try:
            await asyncio.sleep(2.5)  # past the fake's idle cutoff
            assert not transport.connected, "sat on a dead socket believing it was connected"

            report = await transport.async_read_all()
            assert report.values, "noticed the drop and then gave up rather than reconnecting"
        finally:
            await transport.async_disconnect()


async def test_a_garbled_line_does_not_corrupt_its_neighbours() -> None:
    async with FakeMatrix(faults={"telnet-garbled"}) as fake:
        transport = await _connected(fake)
        try:
            report = await transport.async_read_all()
        finally:
            await transport.async_disconnect()
    assert report.get("video_route_1") == 1
    assert report.get("stream_1") is True


async def test_a_missed_push_is_caught_by_the_periodic_read() -> None:
    """The safety net, and the reason push is an optimisation rather than the whole design."""
    async with FakeMatrix(faults={"telnet-no-push"}) as fake:
        transport = await _connected(fake)
        received: list[DeviceReport] = []
        transport.subscribe(received.append)
        try:
            await transport.async_read_all()
            await transport.async_command("video_route_1", 4)
            await asyncio.sleep(0.3)
            assert not [r for r in received if "video_route_1" in r], "fault did not suppress"

            # The safety net sees it anyway.
            catch_up = await transport.async_refresh()
        finally:
            await transport.async_disconnect()
    assert catch_up.get("video_route_1") == 4


# ---------------------------------------------------------------------------------------------
# Writes
# ---------------------------------------------------------------------------------------------


async def test_a_command_changes_the_device() -> None:
    async with FakeMatrix() as fake:
        transport = await _connected(fake)
        try:
            await transport.async_command("video_route_2", 4)
            await asyncio.sleep(0.2)
        finally:
            await transport.async_disconnect()
    assert fake.state.video_routes[1] == 4


async def test_the_controls_http_cannot_reach_are_writable_here() -> None:
    """Output stream and input power have no CGI status endpoint at all."""
    async with FakeMatrix() as fake:
        transport = await _connected(fake)
        try:
            await transport.async_command("stream_1", False)
            await transport.async_command("input_power_2", False)
            await asyncio.sleep(0.2)
            report = await transport.async_read_all()
        finally:
            await transport.async_disconnect()
    assert fake.state.stream[0] is False
    assert report.get("stream_1") is False
    assert report.get("input_power_2") is False


async def test_the_device_level_controls_round_trip_too() -> None:
    """Key lock and the LCD timeout, which are not indexed by a port.

    Offline and over a real socket, because the absence of this test is precisely why a broken
    fake reached CI. It accepted ``SET KEY LOCK`` without storing it and ignored ``SET LCD ON``
    entirely, so the only thing that noticed was a Home Assistant test -- which cannot run on the
    development box, making a two-minute round trip out of a two-second one.
    """
    async with FakeMatrix() as fake:
        transport = await _connected(fake)
        try:
            await transport.async_command("key_lock", True)
            await transport.async_command("lcd_timeout", LcdTimeout.ALWAYS_ON)
            await asyncio.sleep(0.2)
            report = await transport.async_read_all()
        finally:
            await transport.async_disconnect()

    assert fake.state.key_lock is True
    assert fake.state.lcd_timeout == 0
    assert report.get("key_lock") is True
    assert report.get("lcd_timeout") is LcdTimeout.ALWAYS_ON


async def test_the_fake_refuses_an_lcd_value_the_hardware_refuses() -> None:
    """T0-T3 accepted, T4 refused. Measured on the live matrix, so the fake enforces it.

    A fake that accepted anything would let a select offer a fifth option that fails silently on
    real hardware -- the failure mode a fake exists to prevent rather than to hide.
    """
    async with FakeMatrix() as fake:
        transport = await _connected(fake)
        try:
            await transport._send("SET LCD ON T4")
            await asyncio.sleep(0.2)
            report = await transport.async_read_all()
        finally:
            await transport.async_disconnect()

    assert fake.state.lcd_timeout == 2, "the out-of-range value was accepted"
    assert report.get("lcd_timeout") is LcdTimeout.SECONDS_30


async def test_writes_can_be_disabled_entirely() -> None:
    async with FakeMatrix() as fake:
        transport = await _connected(fake, allow_writes=False)
        try:
            fake.telnet_commands.clear()
            with pytest.raises(TelnetError):
                await transport.async_command("video_route_1", 3)
            await asyncio.sleep(0.1)
        finally:
            await transport.async_disconnect()
    assert not [c for c in fake.telnet_commands if c.upper().startswith("SET")]


# ---------------------------------------------------------------------------------------------
# The command vocabulary -- pure, no socket needed
# ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("key", "value", "expected"),
    [
        ("video_route_1", 3, "SET OUT1 VS IN3"),
        ("audio_route_2", 4, "SET OUT2 AS IN4"),
        ("extracted_audio_3", True, "SET OUT3 EXA EN"),
        ("extracted_audio_3", False, "SET OUT3 EXA DIS"),
        ("audio_delay_1", AudioDelay.MS_630, "SET OUT1 EXADL PH7"),
        ("bind_mode", BindMode.MATRIX, "SET EXAMX MODE2"),
        # No space before the digit. The device's spelling, not a typo.
        ("scaler_2", ScalerMode.DOWNSCALE_4K_TO_2K, "SET OUT2 VIDEO2"),
        ("image_enhancement_4", ImageEnhancement.STRONG, "SET OUT4 IMAGE ENH 3"),
        ("test_pattern_1", True, "SET OUT1 SGM EN"),
        ("stream_1", False, "SET OUT1 STREAM OFF"),
        ("input_power_3", True, "SET IN3 TMDS ON"),
        ("key_lock", True, "SET KEY LOCK ON"),
        ("lcd_timeout", LcdTimeout.SECONDS_30, "SET LCD ON T2"),
        ("edid_1", "user_1", "SET IN1 EDID 30"),
        ("edid_2", "preset_1", "SET IN2 EDID 0"),
        # A different command shape, not an index.
        ("edid_3", "copy_output_2", "SET IN3 EDID CY OUT2"),
    ],
)
def test_command_vocabulary(key: str, value: object, expected: str) -> None:
    assert TelnetTransport.command_for(key, value) == expected


def test_a_key_this_wire_cannot_set_is_refused() -> None:
    with pytest.raises(TelnetError):
        TelnetTransport.command_for("output_name_1", "Kitchen")


# ---------------------------------------------------------------------------------------------
# Capabilities and backoff
# ---------------------------------------------------------------------------------------------


def test_telnet_reads_everything_http_can_and_five_kinds_more() -> None:
    from avpro.http_decode import HTTP_READABLE
    from avpro.telnet_client import TELNET_READABLE

    only_telnet = TELNET_READABLE - HTTP_READABLE
    assert only_telnet == {"stream", "input_power", "key_lock", "lcd_timeout", "address"}


def test_port_names_are_the_one_thing_this_wire_cannot_do() -> None:
    from avpro.telnet_client import TELNET_WRITABLE

    assert "output_name" not in TELNET_WRITABLE
    assert "input_name" not in TELNET_WRITABLE


def test_it_declares_that_it_pushes() -> None:
    assert TelnetTransport("127.0.0.1:1").capabilities.pushes is True


# ---------------------------------------------------------------------------------------------
# T-N7 -- the terminator the device requires
# ---------------------------------------------------------------------------------------------


class _Recorder:
    """A writer that keeps the exact bytes, so the terminator can be asserted on."""

    def __init__(self) -> None:
        self.written = b""

    def write(self, data: bytes) -> None:
        self.written += data

    async def drain(self) -> None:
        pass

    def is_closing(self) -> bool:
        return False


async def test_commands_are_terminated_with_a_carriage_return_and_newline() -> None:
    """T-N7. Without the return the device does nothing and reports nothing.

    That is a confusing way to fail -- the socket is open, the write succeeds, and the matrix is
    simply silent -- so it is worth pinning at the byte level rather than inferring it from the
    fake, which strips whitespace before matching and would accept a bare newline.
    """
    transport = TelnetTransport("127.0.0.1:1")
    recorder = _Recorder()
    transport._writer = recorder  # type: ignore[assignment]

    await transport._send("GET STA")

    assert recorder.written == b"GET STA\r\n"


async def test_every_command_carries_the_terminator_not_just_the_first() -> None:
    """T-N7. Two commands must be two lines, not one run-on."""
    transport = TelnetTransport("127.0.0.1:1")
    recorder = _Recorder()
    transport._writer = recorder  # type: ignore[assignment]

    await transport._send("SET OUT1 VS IN2")
    await transport._send("GET STA")

    assert recorder.written == b"SET OUT1 VS IN2\r\nGET STA\r\n"


# ---------------------------------------------------------------------------------------------
# T-N10 -- a push is never mistaken for a command response (C6)
# ---------------------------------------------------------------------------------------------
#
# Driven through _dispatch directly rather than over a socket, deliberately. The hazard lives
# entirely in that method's branch, and reproducing it on the wire means winning a race against
# the 250 ms batching window -- a test that passes or fails on how busy the CI runner is proves
# nothing either way. Here the interleaving is stated rather than hoped for.


def _pending_census(transport: TelnetTransport) -> asyncio.Future[DeviceReport]:
    """Put the transport in the state ``async_read_all`` holds while awaiting a reply."""
    future: asyncio.Future[DeviceReport] = asyncio.get_running_loop().create_future()
    transport._census = future
    return future


async def test_a_push_arriving_during_a_command_does_not_satisfy_the_census() -> None:
    """T-N10. Replies and pushes share one stream; only a census may answer ``GET STA``.

    If any inbound block could resolve the waiting future, a routine push landing in the gap
    would return a one-key report as though it were the whole device. ``census_done`` would be
    set from it, and every entity would be created from that single value -- the rest of the
    matrix simply absent, with nothing anywhere reporting a fault.
    """
    transport = TelnetTransport("127.0.0.1:1")
    future = _pending_census(transport)

    pushed: list[DeviceReport] = []
    transport.subscribe(pushed.append)

    transport._dispatch(["OUT1 VS IN4\r\n"])

    assert not future.done(), "a push resolved the pending census"
    assert [r.values for r in pushed] == [{"video_route_1": 4}]
    assert pushed[0].complete is False


async def test_the_census_still_arrives_after_a_push_has_gone_by() -> None:
    """T-N10. The push must not consume the reply the caller is still waiting for."""
    async with FakeMatrix() as fake:
        transport = TelnetTransport("127.0.0.1:1")
        future = _pending_census(transport)
        transport.subscribe(lambda _report: None)

        transport._dispatch(["OUT1 VS IN4\r\n"])
        transport._dispatch([fake.telnet_status()])

        assert future.done()
        census = future.result()
        assert census.complete is True
        assert len(census.values) > 20, "the census resolved with something smaller than a census"


async def test_a_push_batched_into_the_census_block_is_kept_not_dropped() -> None:
    """T-N10, the other half. Arriving together is the case that actually happens.

    The device appends routing dumps to command responses -- ``GET ADDR`` came back with four
    route lines attached -- so a block genuinely can carry both. Merging is the right answer:
    every line is truth about the device. What must not happen is the push being discarded
    because the block was classified as a census.
    """
    async with FakeMatrix() as fake:
        transport = TelnetTransport("127.0.0.1:1")
        future = _pending_census(transport)

        transport._dispatch([fake.telnet_status(), "KEY LOCK ON\r\n"])

        census = future.result()
        assert census.complete is True
        assert census.values["key_lock"] is True, "the trailing push was dropped"


def test_backoff_climbs_and_is_jittered_per_client() -> None:
    """T-N12. Never random.seed(): two matrices must not reconnect in lockstep."""
    a = TelnetTransport("127.0.0.1:1", seed="a")
    b = TelnetTransport("127.0.0.1:1", seed="b")
    first = [a.backoff_delay() for _ in range(4)]
    assert first == sorted(first)  # climbing
    assert a.backoff_delay() != b.backoff_delay()


async def test_backoff_resets_after_a_successful_connect() -> None:
    """Async, deliberately.

    An earlier version was a sync test calling ``asyncio.run``, which creates a loop and then
    **closes** it. Under pytest-homeassistant-custom-component the loop is session-managed, so
    closing it broke every test collected afterwards with "no current event loop" -- 59 errors,
    and only in CI, because that plugin is not installed on the development box.
    """
    async with FakeMatrix() as fake:
        transport = TelnetTransport(f"127.0.0.1:{fake.telnet_port}")
        for _ in range(5):
            transport.backoff_delay()
        await transport.async_connect()
        try:
            assert transport.backoff_delay() < 2.0  # back to the bottom of the ladder
        finally:
            await transport.async_disconnect()


# ---------------------------------------------------------------------------------------------
# Surviving a device that goes away -- the reconnect that was declared and never wired
# ---------------------------------------------------------------------------------------------
#
# `BACKOFF` and `backoff_delay()` shipped with this client and nothing ever called them. The read
# loop returned on EOF, silence or error and no code path restarted it, so losing the session was
# permanent: a matrix that rebooted left the coordinator raising `not connected` every 60 s
# for ever, on the transport it had chosen, without falling back and without recovering.
#
# Found by cutting power to the real unit (P2). Entities recovered once and went unavailable
# again 80 s later. The transport never fell back to HTTP, so `async_watch_for_telnet` -- which
# starts only after a fallback -- was not running either. Nothing was watching, because
# everything believed it was still connected.


async def test_the_session_is_reported_dead_once_the_peer_stops_talking() -> None:
    """`connected` used to describe only our end of the socket.

    A device losing power sends no FIN and may send nothing at all, so our writer stays open and
    un-closing while the matrix is unplugged. The read loop is what finds out -- and it used to
    keep that to itself and simply return.
    """
    async with FakeMatrix(faults={"telnet-drops-idle"}) as fake:
        transport = await _connected(fake)
        try:
            assert transport.connected

            # The fault closes the session after ~2 s of quiet, which is what a device going away
            # looks like from here.
            for _ in range(60):
                await asyncio.sleep(0.1)
                if not transport.connected:
                    break

            assert not transport.connected, "the transport still claims a session that is gone"
        finally:
            await transport.async_disconnect()


async def test_a_refresh_reconnects_rather_than_failing_for_ever() -> None:
    """The behaviour P2 exists to prove, and the one that was missing.

    The coordinator polls this wire on a 60 s safety net and the backoff ladder tops out at 60 s,
    so the poll *is* the retry clock -- no background task, no new lifecycle. What matters is that
    a refresh against a dropped session comes back with data instead of raising for ever.
    """
    async with FakeMatrix() as fake:
        transport = await _connected(fake)
        try:
            # Kill the session underneath it, exactly as a power cut would.
            await fake.drop_telnet_session()
            for _ in range(60):
                await asyncio.sleep(0.1)
                if not transport.connected:
                    break
            assert not transport.connected

            report = await transport.async_refresh()

            assert transport.connected, "the refresh did not re-establish the session"
            assert report.values, "reconnected but returned nothing"
            assert report.complete, "the reconnect should yield a full census"
        finally:
            await transport.async_disconnect()


async def test_the_backoff_ladder_is_actually_driven_now() -> None:
    """Guards against the ladder going back to being decoration.

    `backoff_delay` mutates `_failures`, so a reconnect attempt has to move it. The whole defect
    was a ladder nothing climbed.
    """
    async with FakeMatrix() as fake:
        transport = await _connected(fake)
        try:
            await fake.drop_telnet_session()
            for _ in range(60):
                await asyncio.sleep(0.1)
                if not transport.connected:
                    break
            before = transport._failures
            await transport.async_refresh()
            assert transport._failures != before or transport.connected, (
                "the reconnect path was not entered at all"
            )
        finally:
            await transport.async_disconnect()


# ---------------------------------------------------------------------------------------------
# Disconnecting when the caller is itself cancelled
# ---------------------------------------------------------------------------------------------
#
# `async_disconnect` cancels the read loop and waits for it. It used to wait inside
# `contextlib.suppress(asyncio.CancelledError)`, which meant to swallow the loop's own
# CancelledError but also swallowed the caller's, if the caller was cancelled during the wait
# (Home Assistant cancelling an unload that took too long, say). The caller then carried on as if
# nothing had happened. The loop here stands in for one that takes a moment to wind down once
# cancelled, so the caller can be cancelled while it waits.

#: How long the stand-in loop takes to wind down. Only a plain disconnect waits it out: cancelling
#: the caller reaches the loop too, and cuts its wind-down short.
WIND_DOWN = 0.2

#: The two ways a cancelled loop can end: re-raising its CancelledError, or absorbing every
#: cancellation and returning normally. In the second, asyncio hands the caller's cancellation
#: to the loop, the loop absorbs it, and the caller's wait returns without raising. Only the
#: caller's `cancelling()` count still records it.
LOOP_ENDINGS = pytest.mark.parametrize(
    "absorbs", [False, True], ids=["loop-ends-cancelled", "loop-absorbs-cancellation"]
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


async def _connected_slow_to_stop(fake: FakeMatrix, monkeypatch, *, absorbs: bool):
    """A connected transport whose read loop takes a moment to finish once cancelled.

    The real loop still runs inside the stand-in, so the census at connect is read the usual way.
    """
    transport = TelnetTransport(f"127.0.0.1:{fake.telnet_port}")
    read_loop = _SlowToStop(transport._read_loop, absorbs=absorbs)
    monkeypatch.setattr(transport, "_read_loop", read_loop)
    await transport.async_connect()
    await read_loop.running.wait()
    return transport, read_loop


def _assert_disconnected(transport: TelnetTransport, read_loop, writer) -> None:
    """Everything a disconnect has to do: stop the read loop, close the socket, drop both."""
    assert read_loop.done(), "the read loop is still running"
    assert transport._reader_task is None, "the transport still holds the read loop"
    assert writer.is_closing(), "the socket was never closed"
    assert transport._writer is None and transport._reader is None, "the socket is still held"
    assert not transport.connected


@LOOP_ENDINGS
async def test_a_caller_cancelled_during_disconnect_stays_cancelled(
    monkeypatch, absorbs: bool
) -> None:
    """The caller's cancellation reaches it, and the socket is still closed and released."""
    async with FakeMatrix() as fake:
        transport, stand_in = await _connected_slow_to_stop(fake, monkeypatch, absorbs=absorbs)
        read_loop, writer = transport._reader_task, transport._writer

        caller = asyncio.create_task(transport.async_disconnect())
        await stand_in.stopping.wait()  # the read loop has been cancelled and is winding down
        caller.cancel()
        await asyncio.wait([caller])

        assert caller.cancelled(), (
            "async_disconnect swallowed its caller's cancellation and returned normally"
        )
        _assert_disconnected(transport, read_loop, writer)


@LOOP_ENDINGS
async def test_a_plain_disconnect_waits_for_the_read_loop_and_returns(
    monkeypatch, absorbs: bool
) -> None:
    """With no cancelled caller, the loop's own CancelledError is swallowed and nothing raises."""
    async with FakeMatrix() as fake:
        transport, stand_in = await _connected_slow_to_stop(fake, monkeypatch, absorbs=absorbs)
        read_loop, writer = transport._reader_task, transport._writer

        await transport.async_disconnect()

        assert stand_in.stopping.is_set(), "the read loop was never cancelled"
        current = asyncio.current_task()
        assert current is not None and current.cancelling() == 0
        _assert_disconnected(transport, read_loop, writer)
