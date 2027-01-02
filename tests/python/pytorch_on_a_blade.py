"""🧵 A blade for PyTorch's backend, in this process: for the tests.

    PyTorch ══ 🎭 a scripted host ══ root ports ══ cards 0 to 3 ─ ports ═══ 🎭 switch

💡 PyTorch is in the test's process, and so is the simulation: the
backend's host is the board's scripted host, which carries out each thing
PyTorch asks while the simulation runs on (`InTheSimulation`). So a test
with it needs no build with libvfio-user.
"""

import socpuppet as sp
from socpuppet.boards.accelerator import (
    accelerator,
    bring_up_the_cards,
    bring_up_the_switch,
    scripted_firmware,
)
from socpuppet.boards.cpu_kit import load_firmware
from socpuppet.tensor_operations import OPERATIONS

#: The cards' firmware, built for their board.
IMAGE = "accelerator_socpuppet_accelerator.elf"
CARDS = 4
#: The accelerator IDs the fabric manager gives the cards, by rank.
IDS = [0x0A, 0x2B, 0x3C, 0x4D]


def a_blade_for_pytorch(
    image,
    *,
    channels=0,
    engines=1,
    errors=False,
    telemetry=False,
    operations=OPERATIONS,
):
    """A host for PyTorch's backend on a board of four cards, with the
    fabric up: the host, its cards and the fabric manager.

    `image` is the cards' Zephyr firmware, or None for 🎭 the stand-in. Each
    card has so many data `channels` and tensor `engines`, which can do
    `operations`; with `errors` it reports them, and with `telemetry` too it
    has sensors. `host.placed` has the cards as they are placed on the board.
    """
    host = InTheSimulation()
    board = accelerator(
        host=host.script,
        cards=CARDS,
        scale_up=True,
        firmware=(
            None
            if image
            else [scripted_firmware().script for _ in range(CARDS)]
        ),
        channels=channels,
        engines=engines,
        errors=errors,
        telemetry=telemetry,
        operations=operations,
    )
    board.platform.build()
    if image:
        for card in board.cards:
            load_firmware(board.platform, image, via=card.cpu.socket)
    host.platform = board.platform
    host.placed = board.cards
    cards = host.carry_out(bring_up_the_cards())
    fabric = sp.FabricManager(host.carry_out(bring_up_the_switch()), cards)
    host.carry_out(fabric.bring_up(IDS))
    return host, cards, fabric


class InTheSimulation:
    """🎭 A host for PyTorch's backend that is the board's scripted host.

    `carry_out(steps)` hands the steps to the host's script, and runs the
    simulation until the script has carried them out: so PyTorch, in this
    process, drives the cards of a platform in this process too. What the
    steps raise is raised to whoever asked.
    """

    def __init__(self):
        self.platform = None
        #: 🧵 The cards, for Python to do to them what their host cannot.
        self.placed = ()
        self._asked = []
        self._answered = []

    def script(self):
        """The scripted host's: whatever is asked, as it is asked."""
        while True:
            if self._asked:
                try:
                    answer = yield from self._asked.pop()
                except Exception as error:
                    self._answered.append((None, error))
                else:
                    self._answered.append((answer, None))
            else:
                yield sp.wait(sp.us(1))

    def carry_out(self, steps):
        self._asked.append(steps)
        self.platform.run_until(
            lambda: bool(self._answered), timeout=sp.ms(1000)
        )
        assert self._answered, "The host's script did not carry the steps out."
        ((answer, error),) = self._answered
        self._answered.clear()
        if error is not None:
            raise error
        return answer
