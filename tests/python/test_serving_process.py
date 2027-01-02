"""🧵 The cards' simulation, as a process of its own to connect to.

A program that drives the cards from outside the simulation, as a client
of vfio-user, needs the simulation running beside it: the cards' board
built, a socket listening for each card (and the switch), and the
platform pumped. `serve_in_a_process` starts that process and hands back
the sockets; it ends when it is told to, or when the program that
started it goes, and leaves nothing behind. With `cores=` it places the
cards and the switch onto so many, a process each, and the same holds of
them all. These need a build with
libvfio-user; the program here is a plain process that builds no
platform of its own.
"""

from __future__ import annotations

import contextlib
import os
import signal
import subprocess
import sys
import tempfile
import time

import pytest

from processes import (
    children_of,
    ended_or_killed,
    ends_within,
    environment,
    start_python,
)
from socpuppet import _core
from socpuppet.accelerator_program import Program
from socpuppet.boards.accelerator_card import (
    ACCELERATOR_CLASS,
    DEVICE_ID,
    MEMORY_SIZE,
    VENDOR_ID,
)
from socpuppet.boards.guest_accelerator import serve_in_a_process
from socpuppet.boards.scale_up import SWITCH_CLASS, SWITCH_DEVICE_ID
from socpuppet.errors import StaleHandle, WorkloadCrashed
from socpuppet.tensor_operations import COPY
from socpuppet.vfio_user import VfioUserClient, connect_to_the_blade

pytestmark = pytest.mark.skipif(
    not _core.has_vfio_user,
    reason="🐧 this build has no libvfio-user: uv run python "
    "tools/build_vfio_user.py, then uv run cmake --preset vfio-user",
)

#: Memory for a card, more than a card has unless it is given it.
MORE = 4 * MEMORY_SIZE
#: Memory shared with each card: a little, as nothing is loaded.
SHARE = 64 * 1024

#: How long, on the wall, a process is given to end once it should:
#: far longer than the moment it takes, so that one that never ends fails.
PATIENCE = 30.0


#: The budgets of cores the cards are served on: one kernel for them all,
#: and a process each for the switch and two cards.
BUDGETS = pytest.mark.parametrize("cores", [1, 3])


class TestWhenTheCardsAreServedInAProcess:
    @BUDGETS
    def test_a_client_finds_a_card_at_each_socket_and_the_switch_last(
        self, cores
    ):
        with (
            tempfile.TemporaryDirectory(prefix="sp-") as directory,
            serve_in_a_process(
                directory, cards=2, scale_up=True, cores=cores
            ) as served,
        ):
            found = [identity_at(socket) for socket in served.sockets]

        assert found == [
            (VENDOR_ID, DEVICE_ID, ACCELERATOR_CLASS),
            (VENDOR_ID, DEVICE_ID, ACCELERATOR_CLASS),
            (VENDOR_ID, SWITCH_DEVICE_ID, SWITCH_CLASS),
        ]


class TestWhenACardIsServedWithMoreMemory:
    def test_it_says_it_has_more(self):
        with (
            tempfile.TemporaryDirectory(prefix="sp-") as directory,
            serve_in_a_process(
                directory, cards=1, scale_up=True, memory_size=MORE
            ) as served,
            connect_to_the_blade(
                served.sockets, memory_per_card=SHARE
            ) as blade,
        ):
            identity = blade.host.carry_out(blade.cards[0].identify())

        assert identity.memory_size > MEMORY_SIZE


class TestWhenTheCardsAreServedOnSeveralCores:
    def test_there_is_a_process_for_each(self):
        with (
            tempfile.TemporaryDirectory(prefix="sp-") as directory,
            serve_in_a_process(
                directory, cards=2, scale_up=True, cores=3
            ) as served,
        ):
            others = children_of(served.pid)

        assert len(others) == 3 - 1

    def test_cards_with_no_link_between_them_are_refused(self, capfd):
        with (
            tempfile.TemporaryDirectory(prefix="sp-") as directory,
            pytest.raises(RuntimeError, match="before it said where"),
        ):
            serve_in_a_process(directory, cards=2, cores=2)

        assert "No link joins card1 to card" in capfd.readouterr().err


class TestWhenTheProcessIsToldToResetACard:
    @BUDGETS
    def test_the_program_that_has_the_card_finds_it_was_reset(self, cores):
        with (
            tempfile.TemporaryDirectory(prefix="sp-") as directory,
            serve_in_a_process(
                directory, cards=2, scale_up=True, cores=cores
            ) as served,
            connect_to_the_blade(
                served.sockets, memory_per_card=SHARE
            ) as blade,
        ):
            kept, reset = (
                blade.host.carry_out(card.load(a_program().image()))
                for card in blade.cards
            )

            served.tell("reset 1")

            assert goes_stale_within(PATIENCE, blade, card=1, handle=reset)
            assert not goes_stale_within(0, blade, card=0, handle=kept)

    def test_after_a_line_it_does_not_know_it_still_does_what_the_next_says(
        self,
    ):
        # 💡 `tell` returns before the line is heard, so that the process is
        # still there says little: the next line's reset says it heard both.
        with (
            tempfile.TemporaryDirectory(prefix="sp-") as directory,
            serve_in_a_process(directory, cards=1, scale_up=True) as served,
            connect_to_the_blade(
                served.sockets, memory_per_card=SHARE
            ) as blade,
        ):
            loaded = blade.host.carry_out(
                blade.cards[0].load(a_program().image())
            )

            served.tell("reset the parrot")
            served.tell("reset 0")

            assert goes_stale_within(PATIENCE, blade, card=0, handle=loaded)


class TestWhenTheProcessIsToldToBreakAnEngine:
    @BUDGETS
    def test_the_next_run_on_it_crashes_and_no_other_cards_does(self, cores):
        with (
            tempfile.TemporaryDirectory(prefix="sp-") as directory,
            serve_in_a_process(
                directory, cards=2, scale_up=True, cores=cores
            ) as served,
            connect_to_the_blade(
                served.sockets, memory_per_card=SHARE
            ) as blade,
        ):
            served.tell("break 1 0")

            assert comes_true_within(PATIENCE, lambda: crashes(blade, card=1))
            assert not crashes(blade, card=0)


class TestWhenTheProcessIsToldHowHotACardIs:
    @BUDGETS
    def test_that_cards_sensor_says_so_and_no_other_cards_does(self, cores):
        with (
            tempfile.TemporaryDirectory(prefix="sp-") as directory,
            serve_in_a_process(
                directory,
                cards=2,
                scale_up=True,
                errors=True,
                telemetry=True,
                cores=cores,
            ) as served,
            connect_to_the_blade(
                served.sockets, memory_per_card=SHARE
            ) as blade,
        ):
            served.tell("celsius 1 71.5")

            assert comes_true_within(
                PATIENCE, lambda: celsius_of(blade, card=1) == 71.5
            )
            assert celsius_of(blade, card=0) != 71.5


class TestWhenTheProcessIsToldWhatItCannotDo:
    @pytest.mark.parametrize(
        ("line", "sensors"),
        [
            pytest.param("break 2 0", True, id="no such card"),
            pytest.param("break 1 1", True, id="no such engine"),
            pytest.param("break 1", True, id="no engine named"),
            pytest.param("celsius 1 40", False, id="no sensors"),
            pytest.param("celsius 1 warm", True, id="not a number"),
            pytest.param("celsius 1 1000", True, id="more than it measures"),
        ],
    )
    @BUDGETS
    def test_it_says_what_it_can_be_told(self, line, sensors, cores, tmp_path):
        said = tmp_path / "said"
        with (
            tempfile.TemporaryDirectory(prefix="sp-") as directory,
            standard_error_to(said),
            serve_in_a_process(
                directory,
                cards=2,
                scale_up=True,
                errors=sensors,
                telemetry=sensors,
                cores=cores,
            ) as served,
        ):

            def has_said(words):
                return words in said.read_text()

            served.tell(line)

            # On several cores it is the card's own process that says so, and
            # one that is stopped may not have read its line yet.
            assert comes_true_within(
                PATIENCE, lambda: has_said(f"was told {line!r}")
            )
            assert comes_true_within(
                PATIENCE, lambda: has_said("`break CARD ENGINE`")
            )


class TestWhenTheProcessIsToldToStop:
    @BUDGETS
    def test_it_ends_well_and_takes_its_sockets_with_it(self, cores):
        with tempfile.TemporaryDirectory(prefix="sp-") as directory:
            with serve_in_a_process(
                directory, cards=2, scale_up=True, cores=cores
            ) as served:
                status = served.stop()

            assert status == 0
            assert not any(socket.exists() for socket in served.sockets)


class TestWhenTheProcessIsSentSigterm:
    @BUDGETS
    def test_it_ends_well(self, cores):
        with (
            tempfile.TemporaryDirectory(prefix="sp-") as directory,
            serve_in_a_process(
                directory, cards=2, scale_up=True, cores=cores
            ) as served,
        ):
            os.kill(served.pid, signal.SIGTERM)
            assert served.wait(PATIENCE) == 0


class TestWhenCtrlCIsPressedAtTheTerminalItRunsIn:
    # 🎓 A terminal sends Ctrl-C's SIGINT to every process of the command it
    # runs, those the command started among them.
    @BUDGETS
    def test_it_ends_well(self, cores):
        with (
            tempfile.TemporaryDirectory(prefix="sp-") as directory,
            ended_or_killed(run_by_hand(directory, cores=cores)) as run,
        ):
            run.stdout.readline()  # it says where it serves, once it does
            os.killpg(run.pid, signal.SIGINT)

            assert run.wait(PATIENCE) == 0


class TestWhenTheProcessCannotServe:
    def test_starting_it_fails_saying_so(self):
        with (
            tempfile.TemporaryDirectory(prefix="sp-") as directory,
            pytest.raises(RuntimeError, match="before it said where"),
        ):
            serve_in_a_process(directory, card_image="nothing-at-all.elf")


class TestWhenTheProgramThatStartedItGoesWithoutAWord:
    @BUDGETS
    def test_the_process_ends_too_and_any_it_started(self, cores):
        with tempfile.TemporaryDirectory(prefix="sp-") as directory:
            program = start_python(
                f"""
                import os
                from processes import children_of
                from socpuppet.boards.guest_accelerator import (
                    serve_in_a_process,
                )

                served = serve_in_a_process(
                    {directory!r}, cards=2, scale_up=True, cores={cores}
                )
                print(served.pid, *children_of(served.pid), flush=True)
                os._exit(0)
                """
            )
            started = [int(pid) for pid in program.stdout.readline().split()]
            program.wait()

            assert len(started) == cores
            assert all(ends_within(pid, PATIENCE) for pid in started)


def run_by_hand(directory: str, *, cores: int) -> subprocess.Popen:
    """The cards' simulation, run as a person at a terminal would.

    It is the leader of a group of its own, as a shell makes a command,
    and serves two cards and the switch in `directory`.
    """
    return subprocess.Popen(
        [
            sys.executable,
            *("-m", "socpuppet.boards.guest_accelerator", directory),
            *("--cards", "2", "--scale-up"),
            *("--cores", str(cores)),
        ],
        env=environment(),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        start_new_session=True,
    )


def identity_at(socket):
    """Who the function at `socket` says it is."""
    with VfioUserClient(socket) as client:
        return client.identity()


def a_program():
    """The least program there is: it copies its input to its output."""
    program = Program()
    output = program.scratch(16)
    program.step(COPY, [program.input(16)], output)
    program.output(output)
    return program


def goes_stale_within(seconds: float, blade, *, card: int, handle) -> bool:
    """Whether `handle` goes stale within `seconds`: its card was reset."""

    def is_stale():
        try:
            blade.host.carry_out(blade.cards[card].check(handle))
        except StaleHandle:
            return True
        return False

    return comes_true_within(seconds, is_stale)


@contextlib.contextmanager
def standard_error_to(path):
    """Have what this process and those it starts say there go to a file.

    ⚠️ The file can be read while they run. `capfd` empties its own each time
    it is read, and what a process says at that moment is lost.
    """
    before = os.dup(2)
    with path.open("ab") as file:
        os.dup2(file.fileno(), 2)
    try:
        yield
    finally:
        os.dup2(before, 2)
        os.close(before)


def comes_true_within(seconds: float, is_true) -> bool:
    """Whether `is_true()` is, at some moment of the next `seconds`."""
    deadline = time.monotonic() + seconds
    while not is_true():
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.01)
    return True


def crashes(blade, *, card: int) -> bool:
    """Whether a run on the card crashes its engine."""
    carry_out, asked = blade.host.carry_out, blade.cards[card]
    handle = carry_out(asked.load(a_program().image()))
    try:
        carry_out(asked.run(handle, bytes(16), 16))
    except WorkloadCrashed:
        return True
    return False


def celsius_of(blade, *, card: int) -> float | None:
    """How hot the card says that its engines are."""
    return blade.host.carry_out(blade.cards[card].telemetry()).engines.celsius
