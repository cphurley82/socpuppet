"""🧵 A scripted host and an accelerator card, on one core or two.

The host is a script with root ports, and the card has 🎭 the Python
stand-in for its firmware, so no image is built for this. On two cores the
card is in a process of its own, beneath a root port of a host in this one,
and every request and its answer crosses a process bridge.
"""

import pytest

import socpuppet as sp
from boards_of_several_socs import RELU_OUTPUT, a_scripted_host_and_a_card
from socpuppet.boards.accelerator import ACCELERATOR_CLASS

#: What a root port says it is: a bridge from one PCI bus to another.
PCI_TO_PCI_BRIDGE = 0x06_04_00


@pytest.fixture
def the_host_and_card_on(tmp_path):
    """Runs the scripted host and the card on `cores` cores.

    Returns the run, once the host has said it is done, and the id of the
    process each SoC was built in, by its name. `in_step` runs it in step.
    """

    def run(cores, in_step=False):
        board_run = sp.run_on_cores(
            a_scripted_host_and_a_card,
            cores=cores,
            until=the_host_is_done,
            in_step=in_step,
            processes_to=str(tmp_path),
        )
        return board_run, {
            soc: int((tmp_path / soc).read_text()) for soc in ("host", "card")
        }

    return run


@pytest.mark.platform
class TestWhenAScriptedHostUsesACardOnOneCoreOrTwo:
    @pytest.mark.parametrize("cores", [1, 2])
    def test_its_scan_finds_the_card_beneath_a_root_port_whatever_the_budget(
        self, the_host_and_card_on, cores
    ):
        run, _ = the_host_and_card_on(cores)

        assert what_the_host_said(run.transcript, "found") == [
            f"00:00.0 {PCI_TO_PCI_BRIDGE:06x}",
            f"01:00.0 {ACCELERATOR_CLASS:06x}",
        ]

    @pytest.mark.parametrize("cores", [1, 2])
    def test_the_card_runs_its_program_for_it_whatever_the_budget(
        self, the_host_and_card_on, cores
    ):
        run, _ = the_host_and_card_on(cores)

        assert what_the_host_said(run.transcript, "relu") == [RELU_OUTPUT.hex()]

    def test_in_step_on_two_cores_the_card_runs_its_program_for_it(
        self, the_host_and_card_on
    ):
        # 🎓 In step, the card's DMA reaches the host's memory only at the
        # end of a step, so its firmware waits for its DMA engine for most
        # of one.
        run, _ = the_host_and_card_on(2, in_step=True)

        assert what_the_host_said(run.transcript, "relu") == [RELU_OUTPUT.hex()]

    def test_on_two_cores_the_card_is_in_a_process_of_its_own(
        self, the_host_and_card_on
    ):
        _, processes = the_host_and_card_on(2)

        assert processes["card"] != processes["host"]


def the_host_is_done(transcript):
    return bool(what_the_host_said(transcript, "done"))


def what_the_host_said(transcript, about):
    """What the host's console said after `about` on each line that has it."""
    return [
        line.text.removeprefix(about).strip()
        for line in transcript.lines
        if line.who == "host" and line.text.startswith(about)
    ]
