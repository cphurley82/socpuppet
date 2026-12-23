"""🧵 A board on two real machines: the blade, its host here and its cards
on another, and an 8 by 8 grid, its head node here and rows of its chips
there.

The tests of placement across machines (test_across_machines.py) play the
other machine with this one; these reach a real one, by ssh
(`sp.Machine`). They are skipped unless the environment names it:

    SOCPUPPET_OTHER_MACHINE=other.local                # what ssh is given
    SOCPUPPET_OTHER_MACHINE_PYTHON="env PYTHONPATH=... python3"
    SOCPUPPET_OTHER_MACHINE_DIRECTORY=code/socpuppet   # from its home
    SOCPUPPET_OTHER_MACHINE_CORES=4

The Python is a command, as the other machine's shell reads it (python3
unless told), and must import the same socpuppet, built with SIL Kit, and
this directory's test modules; the directory is where its processes run
("." unless told), and the cores how many of its own it may use (4): the
grid puts a row of its chips on each. For the cards on Zephyr, the cards'
image must be in that directory, as it is in this machine's firmware
directory, which those tests run from (docs/placement.md#across-machines).
"""

import contextlib
import os
import subprocess
import time

import pytest

import socpuppet as sp
from grid_talk import (
    A_GRID_IS_STUCK,
    EACH_WAY,
    the_answer,
    the_head_node_is_done,
    the_head_node_said,
    what_was_sent,
)
from processes import ended_or_killed, start_python
from socpuppet import _core, transformer
from socpuppet.boards.blade import blade
from socpuppet.boards.grid_model import grid_model
from socpuppet.transformer import PROMPT, SPLITS, TOKENS

#: The other machine, as the environment names it.
OTHER = os.environ.get("SOCPUPPET_OTHER_MACHINE")
PYTHON = os.environ.get("SOCPUPPET_OTHER_MACHINE_PYTHON", "python3")
DIRECTORY = os.environ.get("SOCPUPPET_OTHER_MACHINE_DIRECTORY", ".")
CORES = int(os.environ.get("SOCPUPPET_OTHER_MACHINE_CORES", "4"))

pytestmark = [
    pytest.mark.skipif(
        not _core.has_silkit,
        reason="this build has no SIL Kit: see docs/setup.md, step 7",
    ),
    pytest.mark.skipif(
        OTHER is None,
        reason="no other machine is named: set SOCPUPPET_OTHER_MACHINE to "
        "what ssh reaches it by, and SOCPUPPET_OTHER_MACHINE_PYTHON and "
        "SOCPUPPET_OTHER_MACHINE_DIRECTORY to its Python and where it runs "
        "(tests/python/test_on_two_machines.py, "
        "docs/placement.md#across-machines)",
    ),
]

#: The cards' firmware, and how long a run may take of the host's
#: simulated time before it is called stuck: as in test_blade.py.
CARD_IMAGE = "accelerator_socpuppet_accelerator.elf"
STUCK = sp.ms(5000)
#: How many of an 8 by 8 grid's rows are on the other machine, each on a
#: core of its own: as many as it may use, and at least one stays here.
ROWS_THERE = min(CORES, 7)
ROWS_HERE = 8 - ROWS_THERE
#: What a far process's command line has, which no other's does. 💡 The
#: run cut short finds the run's far processes by it before it finds them
#: gone, so a far process that stopped saying it would fail there.
FAR_PROCESS = "_run_far("
#: How long a run's far processes may take to start there: ssh, the check
#: of what the machine lacks, which is a second ssh, and a Python each.
START_THERE_WITHIN = 60
#: How long a far process may take to end once its ssh goes: its sshd sees
#: the connection close at once on a working network, so this is slack.
END_THERE_WITHIN = 30


@pytest.fixture
def other_machine():
    """The other machine the environment names."""
    return sp.Machine(OTHER, cores=CORES, python=PYTHON, directory=DIRECTORY)


@pytest.mark.platform
class TestTheBladeWithItsCardsOnAnotherMachine:
    @pytest.mark.parametrize(
        "in_step", [False, True], ids=["running free", "in step"]
    )
    @pytest.mark.parametrize("cards_run", ["the stand-in", "Zephyr"])
    @pytest.mark.parametrize("split", SPLITS)
    def test_answers_the_prompt_with_numpy_s_tokens_and_leaves_nothing_there(
        self,
        other_machine,
        card_image,
        record_property,
        split,
        cards_run,
        in_step,
    ):
        pace = "in step" if in_step else "free"
        with timed(
            record_property,
            f"the blade, {split}, {pace}, cards on {cards_run} on {OTHER}",
        ):
            run = sp.run_on_cores(
                blade,
                cores=2,
                other_machines=[other_machine],
                until=lambda transcript: bool(
                    the_host_said(transcript, "done")
                ),
                timeout=STUCK,
                in_step=in_step,
                split=split,
                card_image=card_image,
            )

        assert the_host_said(run.transcript, "tokens") == [numpy_s_answer()]
        assert far_processes_on(other_machine) == []


@pytest.mark.platform
class TestAnEightByEightGridWithRowsOfItsChipsOnAnotherMachine:
    # 🎓 Sixty-five SoCs on eight cores are the head node and row 0, and
    # then a row to a process: the last `ROWS_THERE` are there. Every chip
    # here has a link to each chip of its column there, and the head node
    # a PCIe link to each chip there. All are free-running, as every run
    # of a model on a grid is (test_grid_model.py).
    @pytest.mark.parametrize("cards_run", ["the stand-in", "Zephyr"])
    def test_answers_with_numpy_s_tokens_no_chip_forwards_and_nothing_is_left_there(
        self, other_machine, card_image, record_property, cards_run
    ):
        with timed(record_property, the_grid_s_run(cards_run)):
            run = sp.run_on_cores(
                grid_model,
                cores=ROWS_HERE,
                other_machines=[other_machine._replace(cores=ROWS_THERE)],
                until=the_head_node_is_done,
                timeout=A_GRID_IS_STUCK,
                rows=8,
                columns=8,
                card_image=card_image,
            )

        said = the_head_node_said(run.transcript)
        assert the_answer(said) == [numpy_s_answer()]
        # Sixty-four chips with seven neighbours along the row and seven
        # along the column.
        assert list(what_was_sent(said).values()) == [EACH_WAY] * (64 * 14)
        assert far_processes_on(other_machine) == []


class TestARunCutShort:
    def test_leaves_nothing_running_on_the_other_machine(self, other_machine):
        # The run's own process is killed, and so has no chance to end its
        # far processes: they end once their ssh goes.
        starter = start_a_blade_run_that_never_ends()
        with ended_or_killed(starter):
            assert within(
                START_THERE_WITHIN, lambda: far_processes_on(other_machine)
            )

        assert within(
            END_THERE_WITHIN, lambda: not far_processes_on(other_machine)
        )


@pytest.fixture
def card_image(cards_run, firmware, monkeypatch):
    """The cards' image, by its name, or None for the stand-in.

    By its name, from the directory each machine runs in: the firmware's,
    here, and the machine's own `directory` there.
    """
    if cards_run != "Zephyr":
        return None
    image = firmware(CARD_IMAGE)
    monkeypatch.chdir(image.parent)
    return image.name


@contextlib.contextmanager
def timed(record_property, what):
    """Report how long the block took by the wall clock, as `what`'s."""
    started = time.perf_counter()
    yield
    record_property(
        "report",
        f"🧦 {what}: {time.perf_counter() - started:.2f} s by the wall clock",
    )


def the_grid_s_run(chips_run):
    """What the report calls the grid's run, with the links that cross."""
    return (
        f"a model on a grid of 8 by 8, {ROWS_HERE} rows here and "
        f"{ROWS_THERE} on {OTHER}, chips on {chips_run}, "
        f"{8 * ROWS_HERE * ROWS_THERE} scale-up links and "
        f"{8 * ROWS_THERE} PCIe links between the two"
    )


def start_a_blade_run_that_never_ends():
    """A Python process running the blade, its cards on the other machine."""
    return start_python(
        f"""
        import socpuppet as sp
        from socpuppet.boards.blade import blade
        sp.run_on_cores(blade, cores=2, until=lambda _: False,
                        other_machines=[sp.Machine(
                            {OTHER!r}, cores={CORES}, python={PYTHON!r},
                            directory={DIRECTORY!r})],
                        split="tensor parallel")
        """
    )


def far_processes_on(machine):
    """The command lines of the far processes running on `machine`."""
    listed = subprocess.run(
        machine.command(
            [
                "-c",
                "import subprocess; "
                "print(subprocess.run(['ps', '-axo', 'pid=,command='], "
                "capture_output=True, text=True).stdout)",
            ]
        ),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return [line for line in listed.splitlines() if FAR_PROCESS in line]


def within(seconds, condition):
    """Whether `condition()` is true within `seconds` of the wall."""
    deadline = time.monotonic() + seconds
    while not condition():
        if time.monotonic() > deadline:
            return False
        time.sleep(0.5)
    return True


def numpy_s_answer():
    """The tokens plain numpy answers the blade's prompt with, as letters."""
    model = transformer.Transformer()
    return transformer.decode(
        model.generate(transformer.encode(PROMPT), TOKENS)
    )


def the_host_said(transcript, about):
    """What the host's console said after `about`, on each line that has it."""
    return [
        line.text.removeprefix(about).strip()
        for line in transcript.lines
        if line.who == "host" and line.text.startswith(about)
    ]
