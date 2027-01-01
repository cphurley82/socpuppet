"""🐧 vLLM, on Linux in the QEMU guest, serves a prompt from four cards.

    the vLLM guest: the operator ══ the driver ══╗  the simulation:
                    vLLM's workers ══ the driver ══╬══ four cards, 🎭 the switch
                                    vfio-user ═════╝

The board is socpuppet.boards.guest_accelerator's: four cards and the
scale-up switch's management function, each served to the guest by an
sp.VfioUserHost. QEMU boots the vLLM guest: the kernel tools/build_guest.py
builds, on the root disk tools/build_vllm_guest.py makes (Ubuntu's base,
Python, PyTorch and vLLM, at the versions uv.lock pins). The checkout's
socpuppet package, its vLLM plugin and the card's driver are given to it
on a share, and stories42M on another. Its init loads the driver, which
binds each card as /dev/accel/accelN, and runs
tools/vllm_guest/serve_a_prompt.py: the operator brings the fabric up
through the switch, then vLLM serves M54's prompt through the plugin,
split four ways, each of its workers a rank whose card it drives through
the driver, the all-reduces carried by the cards across the scale-up
link. It must answer with plain vLLM's tokens on the CPU
(`vllm_serving.REFERENCE`), on 🎭 the stand-in for the cards' firmware and
on their Zephyr firmware. Each worker keeps a key-value cache on its card,
so the prompt is one run, of a bucket of eight positions, and each token
after it a run that sends one position's parts across the link, and told
to keep none (`--whole-context`) it must answer the same, each run sending
the whole context's. Asked twice, with a card reset or its scale-up link
taken down before the second or in the middle of it, it must answer the
second as the first, the operator and the workers having mended the fabric
between them, and every rank having run again the tokens its card held
when the fault came in the middle: among the prompt's runs, which are
then of two tokens each. And with the cards and the switch each
in a process of its own, on several cores, it must answer the same, and
come through a card's reset. And with cards that have no flash, whose
driver boots them from two files on the program's share, a card's reset in
the middle of a request has the driver boot it again. And with cards that have
data channels the operator keeps one of each, beside the workers', and gives
the card that was reset its ID itself, while another program has a job of its
own on another of the cards.
With one data channel a card, which is its
worker's, the operator lets the cards go, as it does cards with none.

And on cards with two engines each, two vLLMs share card 0
(tools/vllm_guest/serve_from_a_shared_card.py): one has the model split four ways, and
the other has it whole. A vLLM must not start while another program has both
engines, and must say why. The two must each have an engine of their own, and
answer with the CPU's tokens, card 0 reset under both of them, and
under one while the other has nothing to do.
With KVM where /dev/kvm opens, and QEMU's own translation where it does
not, where it takes minutes.

A grid of sixteen cards, 4 by 4 with no switch (`guest_grid`), is served
to the same guest, with more memory. The plugin's operator must bring its
fabric up there, each card through its driver and each card's forwarder
through sysfs (`socpuppet_vllm.accel.the_grid_up`), and each worker's card
must find the fabric ready by the operator's record and its own
forwarder's mark, both: a program without vLLM plays the two parts
(tools/vllm_guest/bring_up_a_grid_by_the_plugin.py).
Then vLLM must serve the prompt from the sixteen, smol_llama-220M-GQA
split sixteen ways, with plain vLLM's tokens for it
(`vllm_serving.SMOL_LLAMA_220M_REFERENCE`), every card sending each of
its six neighbours its part and none passing anything on for another, on
both firmwares; and the same with each row of the cards in a process of
its own, on four cores. Asked twice, with a link between two of the
cards going down or a card reset, before the second or in the middle of
it, it must answer the second as the first, as on the blade: the operator
tends the grid's fabric by the forwarders all the while. A link that went
down it keeps down, and cards pass on for others what went by it; a card
that was reset gets its table from the operator and its ID from its
worker. And one of those, a card reset in the middle of a request, with
each row of the cards in a process of its own.

They run only where this machine has all of it: what test_qemu_guest.py
asks for, the vLLM guest's disk, and PyTorch here, to fetch the model.
Each that is missing skips them, saying how to get it.
"""

from __future__ import annotations

import json
import re
import tempfile
import tomllib
from pathlib import Path
from typing import NamedTuple

import pytest

from cast import ROM_FOR_A_32_BIT_CPU
from socpuppet.accelerator_boot import CardImages
from socpuppet.blade_scenarios import UNLUCKY
from socpuppet.boards.accelerator_card import real_images, scripted_firmware
from socpuppet.boards.boot import from_host, from_rom
from socpuppet.boards.cpu_kit import load_firmware
from socpuppet.boards.guest_accelerator import (
    GuestAcceleratorBoard,
    guest_accelerator,
    guest_grid,
    listen,
    serve_in_a_process,
)
from test_qemu_guest import BOUND, DRIVER_BUILT, run_the_guest
from test_qemu_guest import what_is_missing as what_the_guest_is_missing
from test_qemu_guest_boots_cards import built_with_no_flash
from vllm_serving import (
    IN_SEVERAL_RUNS,
    PROMPT,
    REFERENCE,
    SMOL_LLAMA_220M,
    SMOL_LLAMA_220M_REFERENCE,
    STORIES42M,
    TOKENS,
    runs_of_one_request,
    runs_sent_again,
    sent_to_each_peer,
)

REPO = Path(__file__).resolve().parents[2]
#: The vLLM guest's root disk, and what it is made from.
DISK = REPO / "build" / "vllm-guest" / "root.ext4"
MADE_FROM = (
    REPO / "uv.lock",
    REPO / "tools" / "build_vllm_guest.py",
    REPO / "tools" / "vllm_guest" / "init",
)
#: The shares the guest's init mounts, each at /<tag> (MOUNT_POINTS in
#: tools/build_vllm_guest.py): the program, and the model.
PROGRAM_TAG = "program"
MODEL_TAG = "model"
#: What the guest is given to run, and what it runs with.
PROGRAM = REPO / "tools" / "vllm_guest" / "serve_a_prompt.py"
PACKAGE = REPO / "python" / "socpuppet"
PLUGIN = REPO / "plugins" / "vllm"
CARDS = 4
#: The cards' firmware, built for their board.
IMAGE = "accelerator_socpuppet_accelerator.elf"
MiB = 1024 * 1024
#: Each card's memory: room for its quarter of stories42M, 40 MB, whole.
CARD_MEMORY = 256 * MiB
#: How long, on the wall, the guest is given to boot, serve and power off:
#: about five minutes under QEMU's translation on a 24-core machine with
#: other work running, so this is room for a slower one.
PATIENCE = 1800.0
#: What the guest's program says each card sent across the scale-up link.
SENT = re.compile(r"card\d+ (?P<writes>\d+) writes of (?P<bytes>\d+) bytes")
#: The card that another program uses beside vLLM, and what the guest's program
#: says that came to.
SHARED = 1
BESIDE_VLLM = re.compile(
    rf"guest: beside vLLM, on card {SHARED}, "
    r"(?P<right>\d+) of (?P<runs>\d+) multiplies were right"
)
#: What the guest's program says if its operator keeps the cards.
KEEPS_THE_CARDS = "guest: the operator keeps a data channel of each card"
#: What Linux is told as it boots: its console, to stop at a panic, and
#: its root, read-only.
LINUX_ARGUMENTS = "console=ttyS0 panic=-1 quiet root=/dev/vda ro"
#: The folder of the program's share that has what the driver of a card with
#: no flash boots it with.
FIRMWARE_FOLDER = "firmware"


class Guest(NamedTuple):
    """What a boot of the vLLM guest is given, and what its program is."""

    #: The guest's memory, in MiB, and its CPUs.
    memory_mib: int
    cpus: int
    #: Room Linux sets aside for the driver's buffers in one piece (CMA),
    #: in MiB: each card's program is loaded from one, whole.
    cma_mib: int
    #: The program its init runs, and the arguments every run gives it.
    program: Path
    arguments: str


#: The blade's guest: vLLM's engine and its four workers each import
#: PyTorch and vLLM, and each worker compiles its rank's model.
BLADE = Guest(
    memory_mib=8192,
    cpus=8,
    cma_mib=512,
    program=PROGRAM,
    arguments=f'/{MODEL_TAG} --prompt "{PROMPT}" --tokens {TOKENS} '
    f"--tensor-parallel {CARDS}",
)
#: The guest two vLLMs serve in: seven processes that import PyTorch and vLLM,
#: and one program that is the model whole, 170 MB, in one piece.
TWO_VLLMS = Guest(
    memory_mib=12288,
    cpus=8,
    cma_mib=1024,
    program=REPO / "tools" / "vllm_guest" / "serve_from_a_shared_card.py",
    arguments=f'/{MODEL_TAG} --prompt "{PROMPT}" --tokens {TOKENS}',
)
#: The card they share, a vLLM of one rank having the first; how many engines
#: each card has; and its memory: room for the model whole beside a quarter.
SHARED_BY_VLLMS = 0
ENGINES = 2
MEMORY_FOR_TWO = 512 * MiB
#: A grid of sixteen cards, 4 by 4, each with room for its sixteenth of
#: smol_llama-220M-GQA, a program of 56 MB, whole.
ROWS, COLUMNS = 4, 4
GRID_CARD_MEMORY = 128 * MiB
#: The card of the grid that the faults come to: it is reset, or its link
#: to the next of its row goes down, card 2's to card 3, in row 0.
UNLUCKY_ON_THE_GRID = 2
#: The grid's guest, as vLLM is to serve in it, its program the plugin's
#: operator and each worker's part without vLLM. vLLM's engine and its
#: sixteen workers hold about 12 GB between them, and sixteen programs of
#: 56 MB, each loaded from a buffer in one piece, are 896 MB of them at
#: once, so half as much again is set aside.
GRID_BROUGHT_UP = Guest(
    memory_mib=16384,
    cpus=16,
    cma_mib=1536,
    program=REPO / "tools" / "vllm_guest" / "bring_up_a_grid_by_the_plugin.py",
    arguments=f"--columns {COLUMNS}",
)
#: What that program says, each line after this.
OF_THE_GRID = "guest: grid: "
#: The same guest, its program vLLM serving a model split sixteen ways.
GRID = GRID_BROUGHT_UP._replace(
    program=PROGRAM,
    arguments=f'/{MODEL_TAG} --prompt "{PROMPT}" --tokens {TOKENS} '
    f"--tensor-parallel {ROWS * COLUMNS} --columns {COLUMNS}",
)
#: What the guest's program says the grid's cards sent each other.
SENT_ON_THE_GRID = re.compile(
    r"guest: across the grid's links, (?P<ways>\d+) ways, "
    r"(?P<written_to>\d+) of them written to: (?P<accesses>\d+) accesses "
    r"of (?P<bytes>\d+) bytes, of which passed on (?P<passed_on>\d+)"
)


def what_is_missing() -> str | None:
    """What this machine lacks to boot the vLLM guest, and how to get it."""
    if missing := what_the_guest_is_missing():
        return missing
    if not DISK.exists():
        return "there is no vLLM guest: uv run tools/build_vllm_guest.py"
    if any(made.stat().st_mtime > DISK.stat().st_mtime for made in MADE_FROM):
        return (
            "the vLLM guest is older than what it is made from: "
            "uv run tools/build_vllm_guest.py"
        )
    return None


pytestmark = [
    pytest.mark.skipif(
        (missing := what_is_missing()) is not None, reason=f"🐧 {missing}"
    ),
    pytest.mark.long,
]


@pytest.fixture(scope="module")
def model() -> Path:
    """stories42M, as transformers has it: fetched the first time."""
    pytest.importorskip(
        "torch",
        reason="🧵 PyTorch is not installed, to fetch the model: "
        "`uv sync --group vllm` brings it",
        exc_type=ImportError,
    )
    from socpuppet import stories

    return stories.fetch_stories42m(STORIES42M)


@pytest.fixture(scope="class")
def served_on_the_stand_in(firmware, model) -> Served:
    """What the guest said, with 🎭 the stand-in for each card's firmware."""
    return served(cards_running("the stand-in", firmware), model)


@pytest.fixture(scope="class")
def served_with_no_cache(firmware, model) -> Served:
    """What the guest said, its workers told to keep no key-value cache."""
    return served(
        cards_running("the stand-in", firmware), model, "--whole-context"
    )


@pytest.fixture(scope="class")
def served_on_zephyr(firmware, model) -> Served:
    """What the guest said, with four cards each running Zephyr."""
    return served(cards_running("Zephyr", firmware), model)


@pytest.fixture(scope="class", params=["the stand-in", "Zephyr"])
def cards_run(request) -> str:
    """What the cards' firmware is, each in turn."""
    return request.param


@pytest.fixture(scope="module")
def model_for_sixteen() -> Path:
    """smol_llama-220M-GQA, whose heads split sixteen ways: fetched the
    first time."""
    pytest.importorskip(
        "torch",
        reason="🧵 PyTorch is not installed, to fetch the model: "
        "`uv sync --group vllm` brings it",
        exc_type=ImportError,
    )
    from socpuppet import llama

    return llama.fetch_smol_llama_220m(SMOL_LLAMA_220M)


@pytest.fixture(scope="class")
def served_from_a_grid(cards_run, firmware, model_for_sixteen) -> Served:
    """What the guest said, vLLM serving from a 4 by 4 grid's cards."""
    return served(
        a_grid_running(cards_run, firmware), model_for_sixteen, guest=GRID
    )


@pytest.fixture(scope="class")
def served_from_a_grid_with_no_cache(firmware, model_for_sixteen) -> Served:
    """What the guest said, vLLM serving from a 4 by 4 grid's cards, its
    workers told to keep no key-value cache."""
    return served(
        a_grid_running("the stand-in", firmware),
        model_for_sixteen,
        "--whole-context",
        guest=GRID,
    )


@pytest.fixture(scope="class", params=["--reset-card", "--link-down"])
def fault(request) -> str:
    """What goes wrong with card `UNLUCKY`, each in turn."""
    return request.param


@pytest.fixture(scope="class")
def served_from_a_grid_with_a_link_down(
    cards_run, firmware, model_for_sixteen
) -> Served:
    """What the guest said, vLLM asked twice on a 4 by 4 grid, a link of
    card `ITS_LINK_GOES_DOWN`'s going down between the two."""
    return served(
        a_grid_running(cards_run, firmware),
        model_for_sixteen,
        f"--link-down {UNLUCKY_ON_THE_GRID}",
        guest=GRID,
    )


@pytest.fixture(scope="class")
def served_from_a_grid_with_a_link_down_mid_request(
    cards_run, firmware, model_for_sixteen
) -> Served:
    """What the guest said, vLLM asked twice on a 4 by 4 grid, the link
    going down in the middle of the second request."""
    return served(
        a_grid_running(cards_run, firmware),
        model_for_sixteen,
        f"--link-down {UNLUCKY_ON_THE_GRID} --mid-request",
        guest=GRID,
    )


@pytest.fixture(scope="class")
def served_from_a_grid_with_a_card_reset(
    cards_run, firmware, model_for_sixteen
) -> Served:
    """What the guest said, vLLM asked twice on a 4 by 4 grid, card
    `UNLUCKY_ON_THE_GRID` reset between the two. The cards are in a process
    of the simulation's, where Zephyr's boot from their ROMs, as a card
    that is reset needs."""
    return served_from_a_grid_on_cores_of(
        1,
        cards_run,
        firmware,
        model_for_sixteen,
        f"--reset-card {UNLUCKY_ON_THE_GRID}",
    )


@pytest.fixture(scope="class")
def served_from_a_grid_with_a_card_reset_mid_request(
    cards_run, firmware, model_for_sixteen
) -> Served:
    """What the guest said, vLLM asked twice on a 4 by 4 grid, the card
    reset in the middle of the second request, the cards in a process of
    the simulation's too."""
    return served_from_a_grid_on_cores_of(
        1,
        cards_run,
        firmware,
        model_for_sixteen,
        f"--reset-card {UNLUCKY_ON_THE_GRID} --mid-request",
    )


@pytest.fixture(scope="class")
def served_from_a_grid_with_its_cards_kept(
    firmware, model_for_sixteen
) -> Served:
    """What the guest said, vLLM asked twice on a 4 by 4 grid whose cards have
    a data channel for the operator beside the worker's, a card reset in the
    middle of the second request."""
    return served(
        a_grid_running("the stand-in", firmware, channels=2),
        model_for_sixteen,
        f"--reset-card {UNLUCKY_ON_THE_GRID} --mid-request",
        guest=GRID,
    )


@pytest.fixture(scope="class")
def served_from_a_grid_on_cores_with_a_card_reset_mid_request(
    cards_run, firmware, model_for_sixteen
) -> Served:
    """What the guest said, the same with each row of the grid's cards in
    a process of its own."""
    return served_from_a_grid_on_cores_of(
        ROWS,
        cards_run,
        firmware,
        model_for_sixteen,
        f"--reset-card {UNLUCKY_ON_THE_GRID} --mid-request",
    )


@pytest.fixture(scope="class")
def served_from_a_grid_on_cores(
    cards_run, firmware, model_for_sixteen
) -> Served:
    """What the guest said, vLLM serving from a 4 by 4 grid's cards, each
    row of them in a process of its own."""
    return served_from_a_grid_on_cores_of(
        ROWS, cards_run, firmware, model_for_sixteen
    )


@pytest.fixture(scope="class")
def served_from_cards_on_cores(cards_run, firmware, model) -> Served:
    """What the guest said, with the switch and each card in a process of
    its own."""
    return served_from_cores(1 + CARDS, cards_run, firmware, model)


@pytest.fixture(scope="class")
def served_from_cores_with_a_card_reset(cards_run, firmware, model) -> Served:
    """What the guest said, its cards so placed, and one of them reset in the
    middle of its second request."""
    return served_from_cores(
        1 + CARDS,
        cards_run,
        firmware,
        model,
        f"--reset-card {UNLUCKY} --mid-request",
    )


@pytest.fixture(scope="class")
def served_with_a_fault_between(cards_run, fault, firmware, model) -> Served:
    """What the guest said, its prompt asked twice, a fault between the two."""
    return served(
        cards_running(cards_run, firmware), model, f"{fault} {UNLUCKY}"
    )


@pytest.fixture(scope="class")
def served_with_a_fault_mid_request(
    cards_run, fault, firmware, model
) -> Served:
    """What the guest said, a fault in the middle of its second request."""
    return served(
        cards_running(cards_run, firmware),
        model,
        f"{fault} {UNLUCKY} --mid-request",
    )


@pytest.fixture(scope="class")
def served_with_the_cards_shared(cards_run, firmware, model) -> Served:
    """What the guest said, its cards with a data channel for vLLM's worker,
    one for the operator and one for another program, which uses card
    `SHARED` during the second request, in the middle of which card
    `UNLUCKY` is reset."""
    return served(
        cards_running(cards_run, firmware, channels=3),
        model,
        f"--reset-card {UNLUCKY} --mid-request --beside {SHARED}",
    )


@pytest.fixture(scope="class")
def served_by_two_vllms(cards_run, firmware, model) -> Served:
    """What the guest said, two vLLMs sharing card `SHARED_BY_VLLMS`, which is
    reset under both. Each card has a data channel for the operator and one
    for a worker of each vLLM."""
    return served(
        cards_running(
            cards_run,
            firmware,
            channels=3,
            engines=ENGINES,
            memory_size=MEMORY_FOR_TWO,
        ),
        model,
        guest=TWO_VLLMS,
    )


@pytest.fixture(scope="class")
def served_with_one_data_channel_a_card(firmware, model) -> Served:
    """What the guest said, its cards with one data channel each: the
    worker's, and none to spare for the operator."""
    return served(cards_running("the stand-in", firmware, channels=1), model)


@pytest.fixture(scope="class")
def served_with_no_flash_and_a_card_reset(firmware, model) -> Served:
    """What the guest said, its cards with no flash, booted by their driver
    from the real programs, and one of them reset in the middle of its
    second request."""
    board = guest_accelerator(
        cards=CARDS, boot=from_host, scale_up=True, memory_size=CARD_MEMORY
    )
    return served(
        built_with_no_flash(board, firmware),
        model,
        f"--reset-card {UNLUCKY} --mid-request",
        images=real_images(firmware),
    )


@pytest.fixture(scope="class")
def brought_up_on_a_grid(firmware) -> Served:
    """What the guest said, its program playing the plugin's two parts on a
    4 by 4 grid without vLLM: a worker's with a record of a fabric nobody
    made, then the operator's, and each worker's again."""
    return served(
        a_grid_running("the stand-in", firmware), None, guest=GRID_BROUGHT_UP
    )


@pytest.mark.platform(scope="class")
class TestWhenThePluginsOperatorInTheGuestBringsUpAGridOfSixteen:
    def test_the_cards_driver_has_bound_each_of_the_sixteen(
        self, brought_up_on_a_grid
    ):
        run = brought_up_on_a_grid

        bound = {
            found["device"] for line in run.said if (found := BOUND.match(line))
        }
        assert bound == {
            f"accel{number}" for number in range(ROWS * COLUMNS)
        }, run.tail()

    def test_its_record_says_sixteen_cards_four_to_a_row_and_ready(
        self, brought_up_on_a_grid
    ):
        assert "the record: 16 cards, 4 to a row, ready" in said_of_the_grid(
            brought_up_on_a_grid
        )

    def test_each_workers_card_is_told_the_rows_and_finds_the_fabric_ready(
        self, brought_up_on_a_grid
    ):
        said = said_of_the_grid(brought_up_on_a_grid)

        assert "brought up: 16 of 16 workers' cards find the fabric ready" in (
            said
        )
        assert "each worker's card is told: 4 to a row" in said


@pytest.mark.platform(scope="class")
class TestWhenTheGuestHasARecordOfAGridsFabricThatNobodyMade:
    def test_no_workers_card_finds_the_fabric_ready(self, brought_up_on_a_grid):
        assert (
            "a record alone: 0 of 16 workers' cards find the fabric ready"
            in said_of_the_grid(brought_up_on_a_grid)
        )


@pytest.mark.platform(scope="class")
class TestWhenVllmInTheGuestServesFromAGridOfSixteen:
    def test_it_answers_with_the_tokens_vllm_gives_on_the_cpu(
        self, served_from_a_grid, cards_run, record_property
    ):
        run = served_from_a_grid

        assert answer(run)["tokens"] == SMOL_LLAMA_220M_REFERENCE, run.tail()
        record_property("report", report(f"a grid, {cards_run}", run))

    def test_every_card_sends_each_of_its_six_neighbours_its_part(
        self, served_from_a_grid
    ):
        sent = sent_on_the_grid(served_from_a_grid)

        ways = ROWS * COLUMNS * (ROWS + COLUMNS - 2)
        assert (sent["ways"], sent["written_to"]) == (ways, ways)

    def test_no_card_passes_anything_on_for_another(self, served_from_a_grid):
        assert sent_on_the_grid(served_from_a_grid)["passed_on"] == 0

    def test_the_prompt_is_one_run_and_each_token_after_it_one_position(
        self, served_from_a_grid, model_for_sixteen
    ):
        assert_the_grid_sent_what_the_step_makes(
            served_from_a_grid, model_for_sixteen, "from pages"
        )


@pytest.mark.platform(scope="class")
class TestWhenVllmInTheGuestServesFromAGridOfSixteenWithNoCache:
    def test_it_answers_with_the_tokens_vllm_gives_on_the_cpu(
        self, served_from_a_grid_with_no_cache, record_property
    ):
        run = served_from_a_grid_with_no_cache

        assert answer(run)["tokens"] == SMOL_LLAMA_220M_REFERENCE, run.tail()
        record_property(
            "report", report("a grid, the stand-in, with no cache", run)
        )

    def test_each_run_sends_the_whole_contexts_parts(
        self, served_from_a_grid_with_no_cache, model_for_sixteen
    ):
        assert_the_grid_sent_what_the_step_makes(
            served_from_a_grid_with_no_cache,
            model_for_sixteen,
            "of the whole context",
        )


class TestWhenVllmInTheGuestServesFromAGridWithEachRowOnACoreOfItsOwn:
    def test_it_answers_with_the_tokens_vllm_gives_on_the_cpu(
        self, served_from_a_grid_on_cores, cards_run, record_property
    ):
        run = served_from_a_grid_on_cores

        assert answer(run)["tokens"] == SMOL_LLAMA_220M_REFERENCE, run.tail()
        record_property(
            "report",
            report(f"a grid, {cards_run}, on {ROWS} cores", run),
        )

    def test_every_card_sends_each_of_its_six_neighbours_its_part(
        self, served_from_a_grid_on_cores
    ):
        sent = sent_on_the_grid(served_from_a_grid_on_cores)

        ways = ROWS * COLUMNS * (ROWS + COLUMNS - 2)
        assert (sent["ways"], sent["written_to"]) == (ways, ways)

    def test_no_card_passes_anything_on_for_another(
        self, served_from_a_grid_on_cores
    ):
        assert sent_on_the_grid(served_from_a_grid_on_cores)["passed_on"] == 0


@pytest.mark.platform(scope="class")
class TestWhenALinkOfAGridGoesDownBetweenTwoRequestsToVllmInTheGuest:
    def test_the_second_is_answered_with_the_cpus_tokens_too(
        self, served_from_a_grid_with_a_link_down, cards_run, record_property
    ):
        run = served_from_a_grid_with_a_link_down

        record_property("report", mending_report(f"a grid, {cards_run}", run))
        assert [each["tokens"] for each in answers(run)] == [
            SMOL_LLAMA_220M_REFERENCE,
            SMOL_LLAMA_220M_REFERENCE,
        ], run.tail()

    def test_cards_pass_on_what_went_by_the_link_for_the_second_alone(
        self, served_from_a_grid_with_a_link_down
    ):
        run = served_from_a_grid_with_a_link_down

        sent = sent_on_the_grid_by_each_answer(run)
        assert [each["passed_on"] > 0 for each in sent] == [False, True], (
            run.tail()
        )


@pytest.mark.platform(scope="class")
class TestWhenALinkOfAGridGoesDownInTheMiddleOfARequestToVllmInTheGuest:
    def test_it_is_mended_and_the_request_is_answered_with_the_cpus_tokens(
        self,
        served_from_a_grid_with_a_link_down_mid_request,
        cards_run,
        record_property,
    ):
        run = served_from_a_grid_with_a_link_down_mid_request

        record_property("report", mending_report(f"a grid, {cards_run}", run))
        assert_both_were_answered_on_the_grid(run)
        assert_a_generation_was_mended(run)

    def test_cards_pass_on_what_went_by_the_link_from_then_on(
        self, served_from_a_grid_with_a_link_down_mid_request
    ):
        run = served_from_a_grid_with_a_link_down_mid_request

        sent = sent_on_the_grid_by_each_answer(run)
        assert [each["passed_on"] > 0 for each in sent] == [False, True], (
            run.tail()
        )

    def test_every_rank_runs_again_no_more_than_crosses_the_links_again(
        self, served_from_a_grid_with_a_link_down_mid_request
    ):
        """⚠️ When the link falls is a race, and none done again passes:
        see `assert_the_ranks_ran_again_what_the_grid_sent_again`."""
        assert_the_ranks_ran_again_what_the_grid_sent_again(
            served_from_a_grid_with_a_link_down_mid_request
        )


class TestWhenACardOfAGridIsResetBetweenTwoRequestsToVllmInTheGuest:
    def test_it_is_mended_and_the_second_has_the_cpus_tokens_too(
        self, served_from_a_grid_with_a_card_reset, cards_run, record_property
    ):
        run = served_from_a_grid_with_a_card_reset

        record_property("report", mending_report(f"a grid, {cards_run}", run))
        assert_both_were_answered_on_the_grid(run)
        assert_a_generation_was_mended(run)

    def test_the_operator_gives_it_its_table_and_leaves_its_id_to_its_worker(
        self, served_from_a_grid_with_a_card_reset
    ):
        assert_the_reset_card_was_brought_back(
            served_from_a_grid_with_a_card_reset
        )

    def test_every_way_is_written_to_afterwards(
        self, served_from_a_grid_with_a_card_reset
    ):
        assert_every_way_was_written_to_by_each_answer(
            served_from_a_grid_with_a_card_reset
        )


class TestWhenACardOfAGridIsResetInTheMiddleOfARequestToVllmInTheGuest:
    def test_it_is_mended_and_the_request_is_answered_with_the_cpus_tokens(
        self,
        served_from_a_grid_with_a_card_reset_mid_request,
        cards_run,
        record_property,
    ):
        run = served_from_a_grid_with_a_card_reset_mid_request

        record_property("report", mending_report(f"a grid, {cards_run}", run))
        assert_both_were_answered_on_the_grid(run)
        assert_a_generation_was_mended(run)

    def test_the_operator_gives_it_its_table_and_leaves_its_id_to_its_worker(
        self, served_from_a_grid_with_a_card_reset_mid_request
    ):
        assert_the_reset_card_was_brought_back(
            served_from_a_grid_with_a_card_reset_mid_request
        )

    def test_every_way_is_written_to_afterwards(
        self, served_from_a_grid_with_a_card_reset_mid_request
    ):
        assert_every_way_was_written_to_by_each_answer(
            served_from_a_grid_with_a_card_reset_mid_request
        )

    def test_every_rank_runs_again_the_tokens_its_card_held(
        self, served_from_a_grid_with_a_card_reset_mid_request
    ):
        assert_every_rank_ran_tokens_again(
            served_from_a_grid_with_a_card_reset_mid_request
        )


@pytest.mark.platform(scope="class")
class TestWhenTheOperatorInTheGuestKeepsTheCardsOfAGrid:
    def test_a_card_reset_mid_request_is_mended_and_both_have_the_cpus_tokens(
        self, served_from_a_grid_with_its_cards_kept, record_property
    ):
        run = served_from_a_grid_with_its_cards_kept

        record_property(
            "report",
            mending_report("a grid, the stand-in, the cards kept", run),
        )
        assert_both_were_answered_on_the_grid(run)
        assert_a_generation_was_mended(run)

    def test_the_operator_itself_gives_the_card_its_id_again(
        self, served_from_a_grid_with_its_cards_kept
    ):
        run = served_from_a_grid_with_its_cards_kept

        assert_the_operator_gave_its_id_again(run, UNLUCKY_ON_THE_GRID)


class TestWhenACardOfAGridOnFourCoresIsResetInTheMiddleOfARequest:
    def test_it_is_mended_and_the_request_is_answered_with_the_cpus_tokens(
        self,
        served_from_a_grid_on_cores_with_a_card_reset_mid_request,
        cards_run,
        record_property,
    ):
        run = served_from_a_grid_on_cores_with_a_card_reset_mid_request

        record_property(
            "report",
            mending_report(f"a grid, {cards_run}, on {ROWS} cores", run),
        )
        assert_both_were_answered_on_the_grid(run)
        assert_a_generation_was_mended(run)

    def test_the_operator_gives_it_its_table_and_leaves_its_id_to_its_worker(
        self, served_from_a_grid_on_cores_with_a_card_reset_mid_request
    ):
        assert_the_reset_card_was_brought_back(
            served_from_a_grid_on_cores_with_a_card_reset_mid_request
        )

    def test_every_rank_runs_again_the_tokens_its_card_held(
        self, served_from_a_grid_on_cores_with_a_card_reset_mid_request
    ):
        assert_every_rank_ran_tokens_again(
            served_from_a_grid_on_cores_with_a_card_reset_mid_request
        )


@pytest.mark.platform(scope="class")
class TestWhenVllmInTheGuestServesFromFourCardsOnTheStandIn:
    def test_it_answers_with_the_tokens_vllm_gives_on_the_cpu(
        self, served_on_the_stand_in, record_property
    ):
        run = served_on_the_stand_in

        assert answer(run)["tokens"] == REFERENCE, run.tail()
        record_property("report", report("four cards, the stand-in", run))

    def test_the_prompt_is_one_run_and_each_token_after_it_one_position(
        self, served_on_the_stand_in, model
    ):
        assert_the_blade_sent_what_the_step_makes(
            served_on_the_stand_in, model, "from pages"
        )


@pytest.mark.platform(scope="class")
class TestWhenVllmInTheGuestServesFromFourCardsWithNoCache:
    def test_it_answers_with_the_tokens_vllm_gives_on_the_cpu(
        self, served_with_no_cache, record_property
    ):
        run = served_with_no_cache

        assert answer(run)["tokens"] == REFERENCE, run.tail()
        record_property(
            "report", report("four cards, the stand-in, with no cache", run)
        )

    def test_each_run_sends_the_whole_contexts_parts(
        self, served_with_no_cache, model
    ):
        assert_the_blade_sent_what_the_step_makes(
            served_with_no_cache, model, "of the whole context"
        )


@pytest.mark.platform(scope="class")
class TestWhenVllmInTheGuestServesFromFourCardsRunningZephyr:
    def test_it_answers_with_the_tokens_vllm_gives_on_the_cpu(
        self, served_on_zephyr, record_property
    ):
        run = served_on_zephyr

        assert answer(run)["tokens"] == REFERENCE, run.tail()
        record_property("report", report("four cards, Zephyr", run))

    def test_every_card_sends_its_part_across_the_scale_up_link(
        self, served_on_zephyr
    ):
        run = served_on_zephyr

        (sent,) = writes_across_the_link(run)
        assert [writes > 0 for writes in sent] == [True] * CARDS, run.tail()


class TestWhenVllmInTheGuestServesFromFourCardsEachOnACoreOfItsOwn:
    def test_it_answers_with_the_tokens_vllm_gives_on_the_cpu(
        self, served_from_cards_on_cores, cards_run, record_property
    ):
        run = served_from_cards_on_cores

        assert answer(run)["tokens"] == REFERENCE, run.tail()
        record_property(
            "report",
            report(f"four cards, {cards_run}, on {1 + CARDS} cores", run),
        )

    def test_every_card_sends_its_part_across_the_scale_up_link(
        self, served_from_cards_on_cores
    ):
        run = served_from_cards_on_cores

        (sent,) = writes_across_the_link(run)
        assert [writes > 0 for writes in sent] == [True] * CARDS, run.tail()


class TestWhenACardOnACoreOfItsOwnIsResetInTheMiddleOfARequest:
    def test_it_is_mended_and_the_request_is_answered_with_the_cpus_tokens(
        self, served_from_cores_with_a_card_reset, cards_run, record_property
    ):
        run = served_from_cores_with_a_card_reset

        record_property(
            "report",
            mending_report(f"{cards_run}, on {1 + CARDS} cores", run),
        )
        assert_both_were_answered(run)
        assert_it_was_mended(run)

    def test_every_card_still_sends_its_part_afterwards(
        self, served_from_cores_with_a_card_reset
    ):
        assert_every_card_sent_more_after_it(
            served_from_cores_with_a_card_reset
        )

    def test_every_rank_runs_again_as_many_runs_as_cross_the_link_again(
        self, served_from_cores_with_a_card_reset
    ):
        assert_the_ranks_ran_again_what_the_blade_sent_again(
            served_from_cores_with_a_card_reset
        )


@pytest.mark.platform(scope="class")
class TestWhenAFaultComesBetweenTwoRequestsToVllmInTheGuest:
    def test_it_is_mended_and_the_second_has_the_cpus_tokens_too(
        self, served_with_a_fault_between, cards_run, record_property
    ):
        run = served_with_a_fault_between

        record_property("report", mending_report(cards_run, run))
        assert_both_were_answered(run)
        assert_it_was_mended(run)

    def test_every_card_still_sends_its_part_afterwards(
        self, served_with_a_fault_between
    ):
        assert_every_card_sent_more_after_it(served_with_a_fault_between)


@pytest.mark.platform(scope="class")
class TestWhenAFaultComesInTheMiddleOfARequestToVllmInTheGuest:
    def test_it_is_mended_and_the_request_is_answered_with_the_cpus_tokens(
        self, served_with_a_fault_mid_request, cards_run, record_property
    ):
        run = served_with_a_fault_mid_request

        record_property("report", mending_report(cards_run, run))
        assert_both_were_answered(run)
        assert_it_was_mended(run)

    def test_every_card_still_sends_its_part_afterwards(
        self, served_with_a_fault_mid_request
    ):
        assert_every_card_sent_more_after_it(served_with_a_fault_mid_request)

    def test_every_rank_runs_again_as_many_runs_as_cross_the_link_again(
        self, served_with_a_fault_mid_request
    ):
        assert_the_ranks_ran_again_what_the_blade_sent_again(
            served_with_a_fault_mid_request
        )


@pytest.mark.platform(scope="class")
class TestWhenTheOperatorInTheGuestKeepsTheCardsBesideVllmsWorkers:
    def test_a_card_reset_mid_request_is_mended_and_both_have_the_cpus_tokens(
        self, served_with_the_cards_shared, cards_run, record_property
    ):
        run = served_with_the_cards_shared

        record_property(
            "report", mending_report(f"{cards_run}, the cards shared", run)
        )
        assert_both_were_answered(run)
        assert_a_generation_was_mended(run)

    def test_the_operator_itself_gives_the_card_its_id_again(
        self, served_with_the_cards_shared
    ):
        run = served_with_the_cards_shared

        assert_the_operator_gave_its_id_again(run, UNLUCKY)

    def test_every_rank_runs_again_as_many_runs_as_cross_the_link_again(
        self, served_with_the_cards_shared
    ):
        assert_the_ranks_ran_again_what_the_blade_sent_again(
            served_with_the_cards_shared
        )

    def test_another_programs_jobs_on_one_of_the_cards_are_done_right_meanwhile(
        self, served_with_the_cards_shared
    ):
        run = served_with_the_cards_shared

        (done,) = [
            found for line in run.said if (found := BESIDE_VLLM.fullmatch(line))
        ]
        assert int(done["runs"]) > 0, run.tail()
        assert done["right"] == done["runs"], run.tail()


@pytest.mark.platform(scope="class")
class TestWhenTwoVllmsInTheGuestShareACard:
    def test_one_that_finds_no_idle_engine_does_not_start_and_says_why(
        self, served_by_two_vllms
    ):
        run, ended = served_by_two_vllms, "guest: vLLM ended 1 as it started"

        assert ended in run.said, run.tail()
        before = run.said[: run.said.index(ended)]
        assert any("NoEngine: " in line for line in before), run.tail()

    # 💡 Before a reset, across one, and after another that spam alone was
    # asked across: it did not wait for eggs, which had nothing to do.
    def test_each_answers_with_the_cpus_tokens_whenever_the_card_is_reset(
        self, served_by_two_vllms, cards_run, record_property
    ):
        run = served_by_two_vllms

        record_property(
            "report", mending_report(f"{cards_run}, two vLLMs on a card", run)
        )
        for vllm in ("spam", "eggs"):
            assert [each["tokens"] for each in answers_of(vllm, run)] == (
                [REFERENCE] * 3
            ), run.tail()

    def test_each_has_an_engine_of_the_card_at_every_answer(
        self, served_by_two_vllms
    ):
        run = served_by_two_vllms

        # 💡 spam's program on card 0 is its rank 0's, and eggs has one rank.
        engines = [
            sorted(
                of_spam["programs"][SHARED_BY_VLLMS]["engines"]
                + of_eggs["programs"][0]["engines"]
            )
            for of_spam, of_eggs in zip(
                answers_of("spam", run), answers_of("eggs", run), strict=True
            )
        ]
        assert engines == [list(range(ENGINES))] * 3, run.tail()

    def test_the_operator_gives_the_card_its_id_after_each_reset(
        self, served_by_two_vllms
    ):
        run = served_by_two_vllms

        given = [
            line
            for line in run.said
            if line.startswith(f"guest: did give card {SHARED_BY_VLLMS} its ID")
        ]
        assert len(given) == 2, run.tail()


@pytest.mark.platform(scope="class")
class TestWhenTheCardsInTheGuestHaveOneDataChannelEach:
    # 🎓 The operator needs a channel of its own to keep a card, and a card's
    # one channel is its worker's.
    def test_the_operator_lets_them_go_and_vllm_answers_with_the_cpus_tokens(
        self, served_with_one_data_channel_a_card
    ):
        run = served_with_one_data_channel_a_card

        assert KEEPS_THE_CARDS not in run.said, run.tail()
        assert answer(run)["tokens"] == REFERENCE, run.tail()


@pytest.mark.platform(scope="class")
class TestWhenACardWithNoFlashIsResetInTheMiddleOfARequest:
    def test_it_is_mended_and_the_request_is_answered_with_the_cpus_tokens(
        self, served_with_no_flash_and_a_card_reset, record_property
    ):
        run = served_with_no_flash_and_a_card_reset

        record_property("report", mending_report("Zephyr, no flash", run))
        # 💡 The card has nothing but its ROM after a reset, so an answer
        # with its part in it says that the driver booted it again.
        assert_both_were_answered(run)
        assert_it_was_mended(run)

    def test_every_rank_runs_again_as_many_runs_as_cross_the_link_again(
        self, served_with_no_flash_and_a_card_reset
    ):
        assert_the_ranks_ran_again_what_the_blade_sent_again(
            served_with_no_flash_and_a_card_reset
        )


def assert_every_rank_ran_tokens_again(run: Served) -> None:
    """Every rank ran again, for the second request, the tokens its card
    had the keys and values of when a card was reset: as many on each,
    and none for the first request.

    💡 A reset card has lost its program, and its cache with it, and
    every rank's part of the tokens is needed to make it again. ⚠️ How
    many is not held to the forwarders' counters here, as it is for a
    link down: a grid's card's reset clears the card's own.
    """
    first, second = (each["ran_again"] for each in answers(run))
    assert set(first) == {0}, run.tail()
    assert len(set(second)) == 1, run.tail()
    (each_rank,) = set(second)
    assert each_rank > 0, run.tail()


def assert_the_ranks_ran_again_what_the_blade_sent_again(run: Served) -> None:
    """Every rank ran again, for the second request, as many runs as
    crossed the blade's link a second time, by the switch's counters."""
    first, both = (sum(writes) for writes in writes_across_the_link(run))
    assert_the_ranks_ran_again(run, first, both - first)


def assert_the_ranks_ran_again_what_the_grid_sent_again(run: Served) -> None:
    """Every rank ran again, for the second request, as many runs as
    crossed the grid's links a second time, by the forwarders' counters
    of the cards' own accesses.

    ⚠️ Which may be none: when the link falls is a race. The guest's
    operator sees how much the chips have sent once they go quiet, so
    the link goes down between two steps or inside one, as the machine
    has it. Between two, the ranks find the new generation when they
    look at the record, at the start of the next step's runs
    (`Rank.run`), join it there, and no run is cut short: nothing is
    done again, and nothing crosses a second time. Inside one, the runs
    going are stopped, and every rank does again the ones before them,
    as on the blade. Both are right and both were seen, so this holds
    the runs done again to what crossed again, whichever came.

    💡 Meeting before a step's runs (`Rank.each`) is not what joins the
    ranks to the new generation: it gives the operator a moment more to
    open one before they look.
    """
    first, both = (
        each["accesses"] - each["passed_on"]
        for each in sent_on_the_grid_by_each_answer(run)
    )
    assert_the_ranks_ran_again(run, first, both - first, at_least=0)


def assert_the_ranks_ran_again(
    run: Served, first: int, second: int, *, at_least: int = 1
) -> None:
    """Every rank ran again, for the second request, as many runs as the
    cards sent again, `at_least` so many, and none for the first.

    `first` and `second` are what the cards sent for each request, the
    prompt in several runs (`--mid-request`). 💡 A fault that cuts a run
    short has every program loaded again, which empties the caches, so
    every rank runs the request's tokens again from position 0. ⚠️ One
    run more may have crossed than the ranks ran again: two runs cut
    short can have sent a whole run's between them.
    """
    before, answered = answers(run)
    assert set(before["ran_again"]) == {0}, run.tail()
    assert len(set(answered["ran_again"])) == 1, run.tail()
    assert answered["ran_again"][0] >= at_least, run.tail()
    sent_again = runs_sent_again(first, second, before, IN_SEVERAL_RUNS)
    assert 0 <= sent_again - answered["ran_again"][0] <= 1, run.tail()


def assert_the_blade_sent_what_the_step_makes(
    run: Served, model: Path, step: str
) -> None:
    """Each card sent each of the other three exactly the parts `step`'s
    runs make for the request, by the switch's counters."""
    each_peer = sent_to_each_peer(
        model, runs_of_one_request(answer(run), step), columns=CARDS
    )
    (sent,) = sent_across_the_link(run)
    to_three = (
        each_peer.parts * (CARDS - 1),
        each_peer.bytes_to_one_of_its_row * (CARDS - 1),
    )
    assert sent == [to_three] * CARDS, run.tail()


def assert_the_grid_sent_what_the_step_makes(
    run: Served, model: Path, step: str
) -> None:
    """The cards sent each other, in all, exactly the parts `step`'s runs
    make for the request, each card to each of its six neighbours, by the
    forwarders' counters: a write and an atomic each, to the three of its
    row and the three of its column.

    💡 The guest says the sum over every way; test_vllm_on_a_grid.py holds
    each way to its share.
    """
    each_peer = sent_to_each_peer(
        model,
        runs_of_one_request(answer(run), step),
        rows=ROWS,
        columns=COLUMNS,
    )
    sent = sent_on_the_grid(run)
    cards = ROWS * COLUMNS
    ways = cards * (ROWS + COLUMNS - 2)
    assert (sent["accesses"], sent["bytes"]) == (
        2 * each_peer.parts * ways,
        each_peer.bytes_to_one_of_its_row * cards * (COLUMNS - 1)
        + each_peer.bytes_to_one_of_its_column * cards * (ROWS - 1),
    ), run.tail()


def assert_both_were_answered(run: Served) -> None:
    """Both of vLLM's answers have the tokens it gives on the CPU."""
    assert [each["tokens"] for each in answers(run)] == [
        REFERENCE,
        REFERENCE,
    ], run.tail()


def assert_it_was_mended(run: Served) -> None:
    """The operator saw the unlucky card's link go down, and mended it."""
    assert any(
        line.startswith(f"guest: saw card {UNLUCKY}'s link go down")
        for line in run.said
    ), run.tail()
    assert_a_generation_was_mended(run)


def assert_a_generation_was_mended(run: Served) -> None:
    """The operator marked a generation of the fabric ready, after the
    first."""
    assert any(
        re.fullmatch(r"guest: did mark generation \d+ ready", line)
        for line in run.said
    ), run.tail()


def assert_the_operator_gave_its_id_again(run: Served, card: int) -> None:
    """The operator, which the workers are told keeps the cards, gave `card`,
    which was reset, its ID."""
    assert KEEPS_THE_CARDS in run.said, run.tail()
    assert any(
        line.startswith(f"guest: did give card {card} its ID")
        for line in run.said
    ), run.tail()


def assert_both_were_answered_on_the_grid(run: Served) -> None:
    """Both of vLLM's answers have the tokens it gives on the CPU."""
    assert [each["tokens"] for each in answers(run)] == [
        SMOL_LLAMA_220M_REFERENCE,
        SMOL_LLAMA_220M_REFERENCE,
    ], run.tail()


def assert_the_reset_card_was_brought_back(run: Served) -> None:
    """The operator wrote the card's table again, and left its ID to the
    worker that has the card."""
    card = UNLUCKY_ON_THE_GRID
    assert any(
        line.startswith(f"guest: did write card {card}'s table: ")
        for line in run.said
    ), run.tail()
    assert any(
        line.startswith(f"guest: did leave card {card}'s ID")
        for line in run.said
    ), run.tail()


def assert_every_way_was_written_to_by_each_answer(run: Served) -> None:
    """Every card had sent each of its neighbours its part by each answer:
    the card that was reset among them, by the second."""
    ways = ROWS * COLUMNS * (ROWS + COLUMNS - 2)
    assert [
        each["written_to"] for each in sent_on_the_grid_by_each_answer(run)
    ] == [ways, ways], run.tail()


def assert_every_card_sent_more_after_it(run: Served) -> None:
    """Every card had sent more by the second answer than by the first."""
    first, second = writes_across_the_link(run)
    assert [now > then for then, now in zip(first, second, strict=True)] == [
        True
    ] * CARDS, run.tail()


class Served(NamedTuple):
    """A run of the vLLM guest: what it said, and how long it took."""

    #: What the guest said on its console, a line each.
    said: list[str]
    #: Seconds on the wall, from QEMU's start to its end.
    wall: float

    def tail(self) -> str:
        """The end of what the guest said, to show with a failure."""
        return "\n".join(self.said[-200:])


def cards_running(
    cards_run: str,
    firmware,
    *,
    channels: int = 0,
    engines: int = 1,
    memory_size: int = CARD_MEMORY,
) -> GuestAcceleratorBoard:
    """The board, built: four cards with room for the model, and the switch.
    Each card has so many data `channels` and tensor `engines`, and
    `memory_size` bytes of memory.

    The cards run their Zephyr firmware, from their ROMs, as a card that is
    reset needs, or 🎭 the stand-in for it.
    """
    zephyr = cards_run == "Zephyr"
    board = guest_accelerator(
        cards=CARDS,
        firmware=None
        if zephyr
        else [scripted_firmware().script for _ in range(CARDS)],
        boot=from_rom if zephyr else None,
        scale_up=True,
        memory_size=memory_size,
        channels=channels,
        engines=engines,
    )
    board.platform.build()
    if zephyr:
        image, rom = firmware(IMAGE), firmware(ROM_FOR_A_32_BIT_CPU)
        for card in board.cards:
            load_firmware(board.platform, image, via=card.cpu.socket, rom=rom)
    return board


def a_grid_running(
    cards_run: str, firmware, *, channels: int = 0
) -> GuestAcceleratorBoard:
    """The grid's board, built: sixteen cards, 4 by 4, with no switch.

    The cards run their Zephyr firmware, or 🎭 the stand-in for it, and each
    has so many data `channels`.
    """
    zephyr = cards_run == "Zephyr"
    board = guest_grid(
        rows=ROWS,
        columns=COLUMNS,
        firmware=None
        if zephyr
        else [scripted_firmware().script for _ in range(ROWS * COLUMNS)],
        memory_size=GRID_CARD_MEMORY,
        channels=channels,
    )
    board.platform.build()
    if zephyr:
        image = firmware(IMAGE)
        for card in board.cards:
            load_firmware(board.platform, image, via=card.cpu.socket)
    return board


def served(
    board: GuestAcceleratorBoard,
    model: Path | None,
    arguments: str = "",
    *,
    guest: Guest = BLADE,
    images: CardImages | None = None,
) -> Served:
    """The vLLM guest's run, booted with `board`'s cards.

    `arguments` are the program's, after those every run gives it, and
    `model`, `guest` and `images` are `run_the_vllm_guest`'s.
    """
    with tempfile.TemporaryDirectory(prefix="sp-") as directory:
        return run_the_vllm_guest(
            board,
            listen(board, directory),
            directory,
            model,
            arguments,
            guest=guest,
            images=images,
        )


def served_from_cores(
    cores: int, cards_run: str, firmware, model: Path, arguments: str = ""
) -> Served:
    """The vLLM guest's run, with the cards and switch placed onto cores.

    The cards run what `cards_running` has them run, and `arguments` are as
    `served` has them.
    """
    zephyr = cards_run == "Zephyr"
    with (
        tempfile.TemporaryDirectory(prefix="sp-") as directory,
        serve_in_a_process(
            directory,
            cards=CARDS,
            card_image=firmware(IMAGE) if zephyr else None,
            card_rom=firmware(ROM_FOR_A_32_BIT_CPU) if zephyr else None,
            scale_up=True,
            memory_size=CARD_MEMORY,
            cores=cores,
        ) as simulation,
    ):
        return run_the_vllm_guest(
            None, simulation.sockets, directory, model, arguments
        )


def served_from_a_grid_on_cores_of(
    cores: int, cards_run: str, firmware, model: Path, arguments: str = ""
) -> Served:
    """The vLLM guest's run, with the grid's cards placed onto `cores` cores.

    The cards run what `a_grid_running` has them run, Zephyr's from their
    ROMs, as a card that is reset needs, and `arguments` are as `served`
    has them.
    """
    zephyr = cards_run == "Zephyr"
    with (
        tempfile.TemporaryDirectory(prefix="sp-") as directory,
        serve_in_a_process(
            directory,
            rows=ROWS,
            columns=COLUMNS,
            card_image=firmware(IMAGE) if zephyr else None,
            card_rom=firmware(ROM_FOR_A_32_BIT_CPU) if zephyr else None,
            memory_size=GRID_CARD_MEMORY,
            cores=cores,
        ) as simulation,
    ):
        return run_the_vllm_guest(
            None, simulation.sockets, directory, model, arguments, guest=GRID
        )


def run_the_vllm_guest(
    board: GuestAcceleratorBoard | None,
    sockets: list[Path],
    directory: str,
    model: Path | None,
    arguments: str = "",
    *,
    guest: Guest = BLADE,
    images: CardImages | None = None,
) -> Served:
    """The vLLM guest's run, `guest`'s program laid out in `directory`.

    `board` and `sockets` are `run_the_guest`'s, and `arguments` as
    `served` has them. The guest is given `model` on a share, unless it is
    None. `images` are what cards with no flash are booted with: their
    driver's two files, on the program's share, where Linux is told to
    look, since the root is read-only. 🐧 After `--` on the kernel's command line are the arguments of
    the program the guest's init runs.
    """
    program = Path(directory) / PROGRAM_TAG
    lay_out_the_program(program, guest.program)
    linux_arguments = LINUX_ARGUMENTS
    if images:
        drivers_files = program / FIRMWARE_FOLDER / "socpuppet"
        drivers_files.mkdir(parents=True)
        images.write_to(drivers_files)
        linux_arguments += (
            f" firmware_class.path=/{PROGRAM_TAG}/{FIRMWARE_FOLDER}"
        )
    said, wall = run_the_guest(
        board,
        sockets,
        [
            *("-smp", str(guest.cpus)),
            *("-drive", f"file={DISK},format=raw,if=virtio,readonly=on"),
            *shared(program, PROGRAM_TAG),
            *(shared(model, MODEL_TAG) if model else ()),
            *(
                "-append",
                f"{linux_arguments} cma={guest.cma_mib}M -- "
                f"{guest.arguments} {arguments}",
            ),
        ],
        memory_mib=guest.memory_mib,
        patience=PATIENCE,
    )
    return Served(said, wall)


def shared(folder: Path, tag: str) -> list[str]:
    """QEMU's arguments to share `folder` with the guest, read-only."""
    return [
        "-virtfs",
        f"local,path={folder},mount_tag={tag},security_model=none,readonly=on",
    ]


def lay_out_the_program(program: Path, main: Path) -> None:
    """The program for the guest, with what it imports, in `program`.

    `__main__.py` is the program, `main`; beside it are the programs that are
    beside it in the checkout, the package's pure Python
    and the plugin's, as they are in the checkout, with what vLLM finds
    the plugin by, its entry point, written as an installed package has
    it; and the card's driver, built for the guest's kernel. The
    simulator's extension stays here.
    """
    program.mkdir()
    for beside in main.parent.glob("*.py"):
        (program / beside.name).write_bytes(beside.read_bytes())
    (program / "__main__.py").write_bytes(main.read_bytes())
    for source in (PACKAGE, PLUGIN / "socpuppet_vllm"):
        for path in source.rglob("*.py"):
            copy = program / source.name / path.relative_to(source)
            copy.parent.mkdir(parents=True, exist_ok=True)
            copy.write_bytes(path.read_bytes())
    project = tomllib.loads((PLUGIN / "pyproject.toml").read_text())["project"]
    name = project["name"].replace("-", "_")
    metadata = program / f"{name}-{project['version']}.dist-info"
    metadata.mkdir()
    (metadata / "METADATA").write_text(
        "Metadata-Version: 2.1\n"
        f"Name: {project['name']}\nVersion: {project['version']}\n"
    )
    (metadata / "entry_points.txt").write_text(
        "".join(
            f"[{group}]\n"
            + "".join(
                f"{point} = {target}\n" for point, target in points.items()
            )
            for group, points in project["entry-points"].items()
        )
    )
    (program / DRIVER_BUILT.name).write_bytes(DRIVER_BUILT.read_bytes())


def answer(run: Served) -> dict:
    """vLLM's answer, the line of JSON it printed: fails unless it is one."""
    answered = answers(run)
    if len(answered) != 1:
        pytest.fail(
            f"vLLM gave {len(answered)} answers. The guest said:\n" + run.tail()
        )
    return answered[0]


def answers(run: Served) -> list[dict]:
    """Each of vLLM's answers, a line of JSON each."""
    try:
        return [json.loads(line) for line in run.said if line.startswith("{")]
    except json.JSONDecodeError:
        pytest.fail("An answer was no JSON. The guest said:\n" + run.tail())


def answers_of(vllm: str, run: Served) -> list[dict]:
    """Each answer of one of two vLLMs, `spam` or `eggs`."""
    before = f"guest: {vllm}: "
    return [
        json.loads(line.removeprefix(before))
        for line in run.said
        if line.startswith(before)
    ]


def writes_across_the_link(run: Served) -> list[list[int]]:
    """How many writes each card had sent across the link, by each answer.

    💡 The tokens alone would be the same had vLLM worked them out on the
    guest's CPU: the switch's counters say the cards did.
    """
    return [
        [writes for writes, _ in sent] for sent in sent_across_the_link(run)
    ]


def sent_across_the_link(run: Served) -> list[list[tuple[int, int]]]:
    """Each card's writes across the link and their bytes, by each answer."""
    return [
        [
            (int(sent["writes"]), int(sent["bytes"]))
            for sent in SENT.finditer(line)
        ]
        for line in run.said
        if "across the link" in line
    ]


def said_of_the_grid(run: Served) -> list[str]:
    """What the guest's program said of the grid, a line each.

    Fails, with what the guest said, if it said nothing of it.
    """
    said = [
        line.removeprefix(OF_THE_GRID)
        for line in run.said
        if line.startswith(OF_THE_GRID)
    ]
    if not said:
        pytest.fail(
            "The guest's program said nothing of the grid. The guest said:\n"
            + run.tail()
        )
    return said


def sent_on_the_grid(run: Served) -> dict[str, int]:
    """What the guest's program said the grid's cards sent each other.

    💡 The forwarders' counters, which say that the cards worked the tokens
    out, and by which ways. Fails unless it said so once.
    """
    said = sent_on_the_grid_by_each_answer(run)
    if len(said) != 1:
        pytest.fail(
            f"The guest said {len(said)} times what crossed the grid's "
            "links. It said:\n" + run.tail()
        )
    return said[0]


def sent_on_the_grid_by_each_answer(run: Served) -> list[dict[str, int]]:
    """What the guest's program said the grid's cards had sent each other,
    by each of vLLM's answers."""
    return [
        {name: int(count) for name, count in found.groupdict().items()}
        for line in run.said
        if (found := SENT_ON_THE_GRID.match(line))
    ]


def mending_report(cards_run: str, run: Served) -> str:
    """What the operator saw and did between vLLM's two answers."""
    return "\n".join(
        [
            "🐧 vLLM in the guest, asked again, something going wrong, "
            f"{cards_run}:",
            *(
                f"   {line.removeprefix('guest: ')}"
                for line in run.said
                if line.startswith(
                    (
                        *("{", "guest: fault", "guest: heard", "guest: across"),
                        *("guest: saw", "guest: did", "guest: beside"),
                        *("guest: spam: ", "guest: eggs: "),
                    )
                )
            ),
        ]
    )


def report(cards_run: str, run: Served) -> str:
    """The run in words: its tokens, its times and what crossed the link."""
    answered = answer(run)
    crossed = next(
        (line for line in run.said if line.startswith("guest: across")),
        "the guest did not say what crossed the link",
    )
    return (
        f"🐧 vLLM in the guest on {cards_run}: {PROMPT!r} → "
        f"{answered['tokens']} {answered['text']!r}, the engine started in "
        f"{answered['started']:.1f} s and answered in "
        f"{answered['answered']:.1f} s; the guest took {run.wall:.0f} s on "
        f"the wall; {crossed}"
    )
