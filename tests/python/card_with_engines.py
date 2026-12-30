"""The accelerator card's board with several engines, and a script for its CPU.

 script ─▶ bus ─┬─▶ memory
  (the  ▲ ▲ ▲   ├─▶ engine, engine1, engine2 ...
   CPU) │ │ │   └─▶ frontend ─card_reset─▶ all of them
        │ │ └────── engine, engine1, engine2 ...
        │ └──────── port ◀─ the engines, one at a time
        └────────── the other card's port ══ 🎭 switch ══ port

The card is the one a board gives a host (`add_accelerator_function`), and not
one built for the tests, so that what is tested is how it is put together. What
each engine does is the engine's own contract (test_tensor_engine_contract.py).
"""

import copy
import pathlib
from collections.abc import Mapping

import socpuppet as sp
from card_with_an_engine import BAR0, RESET_HELD, CardBench
from elf_files import elf_file
from riscv_program import sleeps
from socpuppet.boards.accelerator_card import add_accelerator_function
from socpuppet.boards.cpu_kit import SRAM_BASE
from socpuppet.components import TensorOperation
from socpuppet.tensor_operations import OPERATIONS
from tensor_engines import STAND_IN


class CardWithEngines(CardBench):
    """A card with so many engines. Its CPU's parts drive engine 0, and those
    of `of(n)` engine n."""

    def __init__(
        self,
        engines: int,
        *,
        joined: bool = False,
        operations: Mapping[int, TensorOperation] = OPERATIONS,
        asleep: pathlib.Path | None = None,
    ) -> None:
        """With `joined`, there is another card across the link, once `join`
        has been played. With `asleep`, a directory for its program, the card
        has a real CPU, which does nothing, and so an interrupt controller:
        the script is then beside the CPU and not in its place."""
        super().__init__(STAND_IN)
        platform = self.platform
        self.card = card = add_accelerator_function(
            platform,
            firmware=None if asleep else self._script,
            engines=engines,
            operations=operations,
            # Whatever a card may have beside its engines, this one has.
            errors=True,
        )
        # What the card's host sees is on the script's bus as well, and the
        # host's memory is never asked for.
        card.bus.map(card.bar0, base=BAR0)
        platform.connect(card.dma.host, card.bus.add_input())
        if joined:
            self._add_another_card(card.bus, card.port)
        if asleep:
            script = platform.add("script", sp.ScriptedBusMaster(self._script))
            platform.connect(script.socket, card.bus.add_input())
        platform.build()
        if asleep:
            program = elf_file(
                asleep,
                xlen=32,
                entry=SRAM_BASE,
                segments=[(SRAM_BASE, sleeps())],
            )
            platform.load_elf(program, via=card.cpu.socket)

    def of(self, number: int) -> "CardWithEngines":
        """The same card, for parts that drive engine `number`."""
        same = copy.copy(self)
        same._registers = 0x1003_0000 + number * 0x1000
        return same

    def reset_the_card(self) -> None:
        """Resets the card, its CPU with it: the script starts over, with the
        next part it is given."""
        self._parts.append(self.ask_for_a_reset())
        self.platform.run(4 * RESET_HELD)
