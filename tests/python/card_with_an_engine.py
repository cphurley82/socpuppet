"""A card's memory and a tensor engine, with a script in the CPU's place.

 script ─▶ bus ─┬─▶ memory       (the card's: the steps, and their tensors)
  (the  ▲ ▲     ├─▶ engine ─irq─▶ script
   CPU) │ │     └─▶ frontend ─card_reset─▶ engine
        │ └──────── engine       (its way into the memory)
        └────────── port ══ 🎭 switch ══ the other card's port

It is what the tensor engine's contract is tested on, whichever engine it is
(tensor_engines.py). The other card, for a test that asks for one, is a port,
a memory, and 🎭 a stand-in engine for its own adds. Everything of both cards
is on the script's one bus, so that the script can set the link up and look at
either memory.
"""

import copy
from collections.abc import Sequence
from typing import Any, NamedTuple

import socpuppet as sp
from socpuppet.accelerator_messages import WORD, words
from socpuppet.boards.accelerator_card import (
    ENGINE_BASE,
    FRONTEND_BASE,
    MEMORY_BASE,
    PORT_BASE,
    engine_base,
)
from socpuppet.regs import (
    accelerator_rings,
    scale_up_port,
    scale_up_switch,
    tensor_descriptor,
    tensor_engine,
)
from tensor_engines import REMOTE, EngineUnderContract

MEMORY_SIZE = 0x10_0000
#: Where the list of steps goes, and where the tensors do after it.
LIST = MEMORY_BASE
TENSORS = MEMORY_BASE + 0x2_0000
#: The first address past the card's memory, where nothing answers.
NOWHERE = MEMORY_BASE + MEMORY_SIZE

#: What a card's CPU does not see, and the script here does: the card's host's
#: registers, the other card, and the switch between the two.
BAR0 = 0x9003_0000
OTHER_MEMORY = 0x8000_0000
OTHER_MEMORY_SIZE = 0x1_0000
OTHER_PORT = 0x9000_0000
OTHER_ENGINE = 0x9001_0000
SWITCH = 0x9002_0000
#: The two cards' accelerator IDs, which are the switch's ports 0 and 1, and
#: one that no route leads to.
MINE, PEER, NOBODY = 0x0A, 0x2B, 0x3F
#: The window the other card opens: where in its memory, and how long. An
#: address in it counts from its start.
WINDOW = OTHER_MEMORY + 0x4000
WINDOW_LENGTH = 0x1000

#: How long the frontend holds the card's reset (accelerator_frontend.h).
RESET_HELD = sp.us(1)

#: What memory holds before a test puts anything there.
UNTOUCHED = 0xA5


class At(NamedTuple):
    """Where a tensor is: in the card's memory, or in the peer's window."""

    address: int
    length: int = WORD.size
    in_peer: bool = False


class Step(NamedTuple):
    """One step of a list, as its descriptor says it."""

    operation: int
    operands: Sequence[At]
    result: At
    parameters: Sequence[int] = ()
    #: The accelerator ID of the card whose window its tensors `in_peer` are
    #: in.
    peer: int = PEER
    #: How many operands it says it has, if not as many as it has.
    operands_said: int | None = None

    def descriptor(self) -> bytes:
        values = {
            tensor_descriptor.OPERATION: self.operation,
            tensor_descriptor.OPERANDS: (
                len(self.operands)
                if self.operands_said is None
                else self.operands_said
            ),
            tensor_descriptor.RESULT_ADDRESS: self.result.address,
            tensor_descriptor.RESULT_LENGTH: self.result.length,
        }
        remote = tensor_descriptor.REMOTE_RESULT if self.result.in_peer else 0
        for index, operand in enumerate(self.operands):
            word = index * WORD.size
            values[tensor_descriptor.OPERAND_ADDRESS + word] = operand.address
            values[tensor_descriptor.OPERAND_LENGTH + word] = operand.length
            if operand.in_peer:
                remote |= 1 << (tensor_descriptor.REMOTE_OPERANDS_SHIFT + index)
        values[tensor_descriptor.REMOTE] = remote and remote | self.peer
        for index, parameter in enumerate(self.parameters):
            values[tensor_descriptor.PARAMETER + index * WORD.size] = parameter
        return words(tensor_descriptor.SIZE, values)


class Ended(NamedTuple):
    """What the engine's registers say once a list has ended."""

    status: int
    failed_at: int
    fault: int


#: How a list ends that was carried out whole.
DONE = Ended(tensor_engine.STATUS_DONE, 0, tensor_engine.FAULT_NONE)
#: What they say while it goes on.
STILL_BUSY = Ended(tensor_engine.STATUS_BUSY, 0, tensor_engine.FAULT_NONE)


def refused(fault=tensor_engine.FAULT_STEP, *, at=0):
    """How a list ends whose step `at` could not be carried out."""
    return Ended(tensor_engine.STATUS_ERROR, at, fault)


class Answer(NamedTuple):
    """What came of one step whose tensors the bench laid out."""

    ended: Ended
    #: What is in the result's place.
    result: bytes
    #: Whether all the memory around the result is as it was: its operands,
    #: and what is between them and after it.
    rest_untouched: bool


class CardBench:
    """A card, and what its CPU does: `play` runs a part for it.

    What the card is made of is for the class that builds it to say.
    """

    def __init__(self, engine: EngineUnderContract) -> None:
        self.engine = engine
        self.platform = sp.Platform()
        self._parts: list[Any] = []
        #: Where the engine is that the CPU's parts drive.
        self._registers = ENGINE_BASE

    def _add_another_card(self, bus, port):
        """Adds the other card, on `bus` too, and a switch that joins its port
        to `port`."""
        platform = self.platform
        # Its atomics are an engine's own, so it needs no operations.
        other = platform.add("other_engine", sp.TensorEngine())
        bus.map(other.cpu, base=OTHER_ENGINE)
        platform.connect(other.local, bus.add_input())
        other_port = platform.add("other_port", sp.ScaleUpPort())
        bus.map(other_port.cpu, base=OTHER_PORT)
        platform.connect(other_port.local, bus.add_input())
        platform.connect(other.remote, other_port.engine)
        memory = platform.add("other_memory", sp.Memory(size=OTHER_MEMORY_SIZE))
        bus.map(memory.socket, base=OTHER_MEMORY)
        switch = platform.add("switch", sp.ScaleUpSwitch(port_count=2))
        bus.map(switch.host, base=SWITCH)
        for number, each in enumerate((port, other_port)):
            down, up = sp.ScaleUpSwitch.link_ports(number)
            platform.connect(each.link, getattr(switch, up))
            platform.connect(getattr(switch, down), each.from_link)

    def _script(self):
        while True:
            while not self._parts:
                yield sp.wait(sp.us(1))
            yield from self._parts.pop()

    def play(self, part):
        """Has the CPU play `part`, a generator, to its end. Returns what it
        returns."""
        returned = []

        def to_its_end():
            returned.append((yield from part))

        self._parts.append(to_its_end())
        # Every part ends by itself, `until_ended` in the engine's patience,
        # but for one that polls a word the engine never writes.
        self.platform.run_until(
            lambda: bool(returned), timeout=20 * self.engine.patience
        )
        assert returned, "The CPU's part did not get to its end."
        (value,) = returned
        return value

    # ---- What the CPU does, as parts for `play`.

    def read(self, register):
        """Reads one of the engine's registers."""
        return (yield sp.read32(self._registers + register))

    def write(self, register, value):
        """Writes one of the engine's registers."""
        yield sp.write32(self._registers + register, value)

    def start(self, steps, *, at=LIST):
        """Puts a list of steps in memory, and has the engine start on it."""
        yield sp.write(at, b"".join(step.descriptor() for step in steps))
        yield from self.start_what_is_at(at, len(steps))

    def start_what_is_at(self, address, length):
        """Has the engine start on the list of `length` that is there."""
        yield from self.write(tensor_engine.LIST_ADDRESS, address)
        yield from self.write(tensor_engine.LIST_LENGTH, length)
        yield from self.write(tensor_engine.COMMAND, tensor_engine.COMMAND_RUN)

    def until_ended(self):
        """Waits for the list to end. Returns how it did."""
        deadline = self.platform.time + self.engine.patience
        while (yield from self.read(tensor_engine.STATUS)) & (
            tensor_engine.STATUS_BUSY
        ):
            assert self.platform.time < deadline, (
                f"{self.engine.name} was still BUSY with a list after "
                f"{self.engine.patience / sp.ms(1):g} ms of simulated time."
            )
            yield sp.wait(sp.us(1))
        return (yield from self.how_it_ended())

    def how_it_ended(self):
        """Reads what the registers say of the last list."""
        status = yield from self.read(tensor_engine.STATUS)
        failed_at = yield from self.read(tensor_engine.FAILED_AT)
        fault = yield from self.read(tensor_engine.FAULT)
        return Ended(status, failed_at, fault)

    def carry_out(self, steps, *, at=LIST):
        """Has the engine carry a list out. Returns how it ended."""
        yield from self.start(steps, at=at)
        return (yield from self.until_ended())

    def start_and_end(self, address, length):
        """Has the engine carry out the list of `length` that is at
        `address` already. Returns how it ended."""
        yield from self.start_what_is_at(address, length)
        return (yield from self.until_ended())

    def abort(self):
        """Has the engine stop the list it is carrying out."""
        yield from self.write(
            tensor_engine.COMMAND, tensor_engine.COMMAND_ABORT
        )

    @staticmethod
    def ask_for_a_reset():
        """Has the card's reset rise."""
        yield sp.write32(
            BAR0 + accelerator_rings.RESET,
            accelerator_rings.RESET_CARD,
        )

    def reset(self):
        """Resets the card, and waits until it is out of its reset."""
        yield from self.ask_for_a_reset()
        yield sp.wait(2 * RESET_HELD)

    def a_while(self):
        """Lets pass as long as any list of the suite's is given to end."""
        yield sp.wait(self.engine.patience)

    def is_interrupted(self):
        """Whether the engine's line is high."""
        # What the last access changed has had its turn to reach the line.
        yield sp.wait(sp.ns(1))
        before = self.platform.time
        yield sp.wait_irq(timeout=sp.us(1))
        return self.platform.time == before

    def until_word(self, address, value):
        """Waits until the word at `address` is `value`."""
        while (yield sp.read32(address)) != value:
            yield sp.wait(sp.us(1))

    # ---- The link to the other card.

    def join(self, *, my_id=MINE):
        """Brings the link up, as the two cards' firmware and their host do:
        trained, each card with its ID, the other's window open, and a route
        to each. With no `my_id` this card is not given one."""
        for port in (PORT_BASE, OTHER_PORT):
            yield sp.write32(
                port + scale_up_port.CONTROL, scale_up_port.CONTROL_TRAIN
            )
        for port in (PORT_BASE, OTHER_PORT):
            while not (yield sp.read32(port + scale_up_port.STATUS)) & (
                scale_up_port.STATUS_UP
            ):
                yield sp.wait(sp.us(1))
        for number, (port, id_) in enumerate(
            ((PORT_BASE, my_id), (OTHER_PORT, PEER))
        ):
            if id_ is None:
                continue
            yield sp.write32(
                port + scale_up_port.ACCELERATOR_ID,
                id_ | scale_up_port.ACCELERATOR_ID_ASSIGNED,
            )
            yield sp.write32(SWITCH + scale_up_switch.ROUTE_ID, id_)
            yield sp.write32(
                SWITCH + scale_up_switch.ROUTE,
                number | scale_up_switch.ROUTE_VALID,
            )
        yield from self.open_a_window(PORT_BASE, MEMORY_BASE, MEMORY_SIZE)
        yield from self.open_a_window(OTHER_PORT, WINDOW, WINDOW_LENGTH)

    @staticmethod
    def open_a_window(port, base, length):
        yield sp.write32(port + scale_up_port.WINDOW_BASE, base)
        yield sp.write32(port + scale_up_port.WINDOW_LENGTH, length)
        yield sp.write32(
            port + scale_up_port.WINDOW_CONTROL,
            scale_up_port.WINDOW_CONTROL_ENABLED,
        )

    @staticmethod
    def close_the_others_window():
        yield sp.write32(OTHER_PORT + scale_up_port.WINDOW_CONTROL, 0)

    @staticmethod
    def take_the_others_link_down():
        yield sp.write32(
            SWITCH + scale_up_switch.PORT_CONTROL + WORD.size,
            scale_up_switch.PORT_CONTROL_DOWN,
        )

    @staticmethod
    def crossed():
        """How many reads, writes and atomics this card has sent across."""
        counts = []
        for register in (
            scale_up_switch.PORT_READS,
            scale_up_switch.PORT_WRITES,
            scale_up_switch.PORT_ATOMICS,
        ):
            counts.append((yield sp.read32(SWITCH + register)))
        return tuple(counts)

    @staticmethod
    def the_other_adds(address, value):
        """The other card's engine adds `value` to the word at `address` of
        this card's memory, across the link."""
        step = Step(
            tensor_descriptor.OPERATION_ATOMIC_ADD,
            [At(address - MEMORY_BASE, in_peer=True)],
            At(OTHER_MEMORY + 0x100),
            [value],
            peer=MINE,
        )
        yield sp.write(OTHER_MEMORY, step.descriptor())
        for register, written in (
            (tensor_engine.LIST_ADDRESS, OTHER_MEMORY),
            (tensor_engine.LIST_LENGTH, 1),
            (tensor_engine.COMMAND, tensor_engine.COMMAND_RUN),
        ):
            yield sp.write32(OTHER_ENGINE + register, written)
        while (
            status := (yield sp.read32(OTHER_ENGINE + tensor_engine.STATUS))
        ) & tensor_engine.STATUS_BUSY:
            yield sp.wait(sp.ns(10))
        assert status == tensor_engine.STATUS_DONE, "The other's add failed."

    # ---- One step, laid out for the test.

    def answer(
        self, operation, operands, parameters, result_length, *, over=None
    ):
        """What comes of one step on `operands`, each its bytes.

        They are laid out in the card's memory with a gap after each, each at
        a multiple of 4 and of nothing more, as the parts of a tensor may be.
        The result has a place of its own after them, or is `over` the operand
        of that number.
        """
        places = []
        end = TENSORS
        for index, length in enumerate([*map(len, operands), result_length]):
            # Past the gap, to the next multiple of 128, and a few words on.
            start = -(-(end + 64) // 128) * 128 + WORD.size * (index + 1)
            places.append(At(start, length))
            end = start + length
        *of_operands, result = places
        if over is not None:
            result = At(of_operands[over].address, result_length)
        before = bytearray([UNTOUCHED]) * (end + 256 - TENSORS)
        for place, operand in zip(of_operands, operands, strict=True):
            at = place.address - TENSORS
            before[at : at + place.length] = operand

        def part():
            yield sp.write(TENSORS, before)
            ended = yield from self.carry_out(
                [Step(operation, of_operands, result, parameters)]
            )
            return ended, (yield sp.read(TENSORS, len(before)))

        ended, after = self.play(part())
        at = result.address - TENSORS
        around = slice(at, at + result_length)
        found = after[around]
        rest, was = bytearray(after), bytearray(before)
        del rest[around], was[around]
        return Answer(ended, found, rest == was)


def reset_it_alone(card):
    """The CPU's part that resets the engine and not the card."""
    yield from card.write(tensor_engine.RESET, tensor_engine.RESET_HELD)
    yield from card.write(tensor_engine.RESET, 0)


class CardWithAnEngine(CardBench):
    """A card built around one engine, which may be any of the contract's, or
    around several of it. The CPU's parts drive engine 0, and those of `of(n)`
    engine n."""

    def __init__(
        self,
        engine: EngineUnderContract,
        *,
        joined: bool = False,
        traced: bool = False,
        memory_size: int = MEMORY_SIZE,
        engines: int = 1,
    ) -> None:
        """With `joined`, the card has a scale-up port, and there is another
        card across the link, once `join` has been played. With `traced`, what
        the engine does to the card's memory is recorded."""
        super().__init__(engine)
        platform = self.platform
        cpu = platform.add("cpu", sp.ScriptedBusMaster(self._script))
        bus = platform.add("bus", sp.Router())
        memory = platform.add("memory", sp.Memory(size=memory_size))
        # 💡 What resets a card is its frontend, as its host asks.
        frontend = platform.add("frontend", sp.AcceleratorFrontend())
        all_placed = [
            engine.add(platform, f"engine{number or ''}")
            for number in range(engines)
        ]
        # The CPU hears the first, and the rest have only its bus.
        self.placed_engine = placed = all_placed[0]
        platform.connect(cpu.socket, bus.target)
        bus.map(memory.socket, base=MEMORY_BASE)
        bus.map(frontend.cpu, base=FRONTEND_BASE)
        bus.map(frontend.bar0, base=BAR0)
        for number, each in enumerate(all_placed):
            bus.map(each.cpu, base=engine_base(number))
            platform.connect(each.local, bus.add_input(), trace=traced)
            platform.connect(frontend.card_reset, each.reset)
        platform.connect(placed.irq, cpu.irq)
        if joined:
            port = platform.add("port", sp.ScaleUpPort())
            bus.map(port.cpu, base=PORT_BASE)
            platform.connect(port.local, bus.add_input())
            if REMOTE in engine.has:
                platform.connect(placed.remote, port.engine)
            self._add_another_card(bus, port)
        platform.build()
        for each in all_placed:
            engine.load(platform, each)

    def of(self, number: int) -> "CardWithAnEngine":
        """The same card, for parts that drive engine `number`."""
        same = copy.copy(self)
        same._registers = engine_base(number)
        return same
