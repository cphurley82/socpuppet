"""🧵 Three accelerator cards in an L, and what their host has them do.

    a ─ 1 ══ row ══ 1 ─ b
                        2
                        ║ column
                        1
                        c

Card a shares a row with b and b a column with c, and no switch stands
between them: what a sends to c goes to b's forwarder, which sends it on
(docs/models/scale-up-forwarder.md). These are the host's steps, the same
whether the three are in one kernel or a process each.
"""

from typing import NamedTuple

import numpy as np

import socpuppet as sp
from socpuppet import tensor_operations
from socpuppet.accelerator_program import Program
from socpuppet.boards.accelerator import card_registers
from socpuppet.fabric_manager import MappedFabricRegisters
from socpuppet.regs import accelerator_rings, scale_up_forwarder

#: The cards, in the order of the root ports they are beneath, and their
#: accelerator IDs.
CARDS = ("a", "b", "c")
A, B, C = range(3)
IDS = (0x0A, 0x2B, 0x3C)
#: How many neighbours each card's forwarder has room for: a chip of a 2
#: by 2 grid's. The L leaves one of a's and one of c's with nothing on it.
NEIGHBOURS = 2
#: The two links: which card's which port, at each end.
ROW = (("a", 1), ("b", 1))
COLUMN = (("b", 2), ("c", 1))
B_S_PORT_TO_C = 2
A_S_PORT_TO_B = 1
#: Each card's table: which port each card's ID leaves by. 0 is its own.
TABLES = ((0, 1, 1), (1, 0, 2), (1, 1, 0))
#: What c exports, as its program lays it out: four floats for a to read,
#: four for a to write, and a counter for atomics.
SOURCE, LANDING, COUNTER, EXPORTED = 0, 16, 32, 36
#: What c's program puts in SOURCE, and what a's is given to add to it.
C_SOURCE = np.array([1.0, 2.0, 3.0, 4.0], dtype=np.float32)
A_INPUT = np.array([1.0, -10.0, 1.0, 1.0], dtype=np.float32)
#: What a adds to the counter.
ADDED = 5
#: What a's program sends to c: a read of 16 bytes, a write of 16 and an
#: atomic on a word.
A_SENT, A_SENT_BYTES = 3, 16 + 16 + 4


class CameOfIt(NamedTuple):
    """What a's run gave, and what c then saw in its own memory."""

    total: list[float]
    landed: list[float]
    counter: int


class Refusal(NamedTuple):
    """What a forwarder says of the last access it saw refused."""

    reason: int
    id: int
    beyond: bool


class _TheTestSaysItIsReady:
    """The fabric, to the cards' runtime: the test's host has made it."""

    def ready(self):
        """Steps that say so."""
        yield from ()
        return True


def forwarder_of(number):
    """Steps that find card `number`'s forwarder's registers in its BAR0,
    as its host does. Returns their driver, or None if it has none."""
    registers = card_registers(number)
    offset = yield sp.read32(registers + accelerator_rings.FORWARDER)
    return (
        MappedFabricRegisters(registers=registers + offset) if offset else None
    )


def bring_up_the_l(cards):
    """The host's part: each card's links up, its ID, and its table.

    Returns each card's forwarder.
    """
    forwarders = []
    for number in range(len(cards)):
        forwarders.append((yield from forwarder_of(number)))
    for name, port in (*ROW, *COLUMN):
        while not (yield from is_up(forwarders[CARDS.index(name)], port)):
            yield sp.wait(sp.us(1))
    for card, forwarder, id_, table in zip(
        cards, forwarders, IDS, TABLES, strict=True
    ):
        yield from card.assign_id(id_)
        for to, port in zip(IDS, table, strict=True):
            yield from forwarder.write(scale_up_forwarder.ROUTE_ID, to)
            yield from forwarder.write(
                scale_up_forwarder.ROUTE, port | scale_up_forwarder.ROUTE_VALID
            )
        card.fabric = _TheTestSaysItIsReady()
    return forwarders


def is_up(forwarder, port):
    """Steps that say whether the link of one of a forwarder's ports is up."""
    status = yield from of_port(forwarder, scale_up_forwarder.PORT_STATUS, port)
    return bool(status & scale_up_forwarder.PORT_STATUS_UP)


def of_port(forwarder, registers, port):
    """Steps that read `port`'s of the per-port `registers`."""
    return (yield from forwarder.read(registers + port * 4))


def hold_down(forwarder, port):
    """Steps that have a forwarder hold one of its ports' links down."""
    yield from forwarder.write(
        scale_up_forwarder.PORT_CONTROL + port * 4,
        scale_up_forwarder.PORT_CONTROL_DOWN,
    )


def last_refusal(forwarder, port):
    """Steps that read what the last access that came in by `port`, and was
    refused, came to."""
    said = yield from of_port(forwarder, scale_up_forwarder.PORT_REFUSED, port)
    return Refusal(
        reason=(said & scale_up_forwarder.PORT_REFUSED_REASON_MASK)
        >> scale_up_forwarder.PORT_REFUSED_REASON_SHIFT,
        id=said & scale_up_forwarder.PORT_REFUSED_ID_MASK,
        beyond=bool(said & scale_up_forwarder.PORT_REFUSED_BEYOND),
    )


def a_reaches_c(cards):
    """Steps in which a's program reads c's memory, writes to it and adds to
    a word of it, once c's has put C_SOURCE there. Returns what came of it.
    """
    on_c = yield from cards[C].load(_c_s_program().image())
    yield from _what_c_exports(cards[C], on_c)
    on_a = yield from cards[A].load(_a_s_program().image())
    total = yield from cards[A].run(on_a, A_INPUT.tobytes(), 16)
    landed, counter = yield from _what_c_exports(cards[C], on_c)
    return CameOfIt(np.frombuffer(total, dtype="<f4").tolist(), landed, counter)


def _c_s_program():
    """It exports its memory for a, and puts its input in SOURCE. Its output
    is the whole of what it exports, as c sees it."""
    program = Program()
    source = program.input(16)
    exported = program.export(EXPORTED)
    # C_SOURCE is all above 0, so a ReLU of it is a copy.
    program.step(
        tensor_operations.RELU, [source], program.part(exported, SOURCE, 16)
    )
    program.output(exported)
    return program


def _what_c_exports(card, handle):
    seen = yield from card.run(handle, C_SOURCE.tobytes(), EXPORTED)
    landed = np.frombuffer(seen[LANDING:COUNTER], dtype="<f4").tolist()
    return landed, int.from_bytes(seen[COUNTER:EXPORTED], "little")


def _a_s_program():
    """It reads c's SOURCE, adds its input, writes a ReLU of that to c's
    LANDING, and adds ADDED to c's COUNTER. Its output is the sum."""
    program = Program()
    x = program.input(16)
    total = program.scratch(16)
    c = IDS[C]
    program.step(
        tensor_operations.ADD,
        [x, program.peer(c, SOURCE, 16)],
        total,
        parameters=(1, 4),
    )
    program.step(tensor_operations.RELU, [total], program.peer(c, LANDING, 16))
    program.atomic_add(program.peer(c, COUNTER, 4), ADDED, program.scratch(4))
    program.output(total)
    return program
