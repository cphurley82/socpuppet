"""🧵 What the engines of a card are doing, as a debugger sees it.

A run takes simulated time only over a step that waits. So a test that wants
one under way runs a program that waits for a word (`waiting_for_a_word` in
card_programs.py), and has it go on from here: Python can write to the card's
memory, which no other card is there to do.
"""

import socpuppet as sp
from socpuppet.boards.accelerator import MEMORY_BASE
from socpuppet.boards.accelerator_card import engine_base
from socpuppet.regs import tensor_descriptor, tensor_engine


class EnginesAtWork:
    """The engines of the card `placed` on `platform`."""

    def __init__(self, placed, platform):
        self._placed = placed
        self._platform = platform

    def running(self):
        """Which engines have a run now, by number."""
        return {
            number
            for number in range(len(self._placed.engines))
            if self._register(number, tensor_engine.STATUS)
            & tensor_engine.STATUS_BUSY
        }

    def let_go_on(self, number):
        """Have the run on engine `number` go on, whose program is
        `waiting_for_a_word`, and wait until the engine is done. The next run
        of the program waits again."""
        assert number in self.running()
        steps = self._register(number, tensor_engine.LIST_ADDRESS)
        cpu = self._placed.cpu.socket
        word = self._platform.peek32(
            steps + tensor_descriptor.OPERAND_ADDRESS, via=cpu
        )
        self._platform.poke32(word, 1, via=cpu)
        while number in self.running():
            yield sp.wait(sp.ns(10))
        self._platform.poke32(word, 0, via=cpu)

    def is_held_in_reset(self, number):
        """Whether engine `number` is, until the card's CPU lets it go."""
        return bool(
            self._register(number, tensor_engine.RESET)
            & tensor_engine.RESET_HELD
        )

    def move_an_operand(self, number, *, by):
        """Write over the first step of the run that engine `number` has, as
        an engine that runs wild might: its first operand is `by` bytes from
        where it was."""
        steps = self._register(number, tensor_engine.LIST_ADDRESS)
        cpu = self._placed.cpu.socket
        operand = steps + tensor_descriptor.OPERAND_ADDRESS
        at = self._platform.peek32(operand, via=cpu)
        self._platform.poke32(operand, at + by, via=cpu)

    def put_its_tensors_among_its_steps(self, number):
        """Write over the first step of the run that engine `number` has: its
        second operand and its result are where the step itself is."""
        steps = self._register(number, tensor_engine.LIST_ADDRESS)
        for address in (
            tensor_descriptor.OPERAND_ADDRESS + 4,
            tensor_descriptor.RESULT_ADDRESS,
        ):
            self._platform.poke32(
                steps + address, steps, via=self._placed.cpu.socket
            )

    def spoil_what_runs_on(self, number):
        """Have the memory of the program whose run engine `number` has go
        bad: the steps the engine was given are in it."""
        steps = self._register(number, tensor_engine.LIST_ADDRESS)
        self._placed.memory_errors.inject(steps - MEMORY_BASE, corrected=False)

    def _register(self, number, register):
        """A register of engine `number`."""
        return self._platform.peek32(
            engine_base(number) + register, via=self._placed.cpu.socket
        )
