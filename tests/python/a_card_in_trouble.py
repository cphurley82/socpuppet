"""🧵 One card of a blade or a grid is in trouble, and the others are not.

Each of these describes a board (`blade` or `grid`) whose host has one of its
cards go wrong in one way, and then says on its console what each card has to
say for itself, a line for each:

    card1: error 1: ENGINE CONTAINED, at step 0, ...

What a card does about its trouble is its own contract's affair
(docs/models/card-errors.md, card-crashes.md, card-telemetry.md). What is to be
seen here is that it is that card, and no other, whose host hears of it.
"""

import contextlib
import struct

import socpuppet as sp
from card_kinds import programs_of
from card_programs import FLOAT, adding
from crashing_cards import NO_SUCH_OPERATION
from socpuppet.boards.accelerator_card import card_name
from socpuppet.boards.scripted_host import say

#: The card that it happens to: neither the first nor the last.
UNLUCKY = 1
#: What its engines' sensor says, and every other card's.
WARM, COOL = 71.5, 40.0
#: Past the limit at which a card does no more runs.
TOO_HOT = 100.0
#: What is said of a card whose run was answered: half of one, and one.
RAN_WELL = "1.5, dumps of runs []"


def the_cards_of(kind, firmware):
    """What a blade or a grid is given for cards of `kind` (`card_kinds`)."""
    programs = programs_of(kind, firmware)
    return {
        "card_image": programs.image,
        "card_rom": programs.rom,
        "boots_from_host": programs.from_host,
    }


def what_each_card_says(said, cards):
    """What the host said of each card, in the order of the cards."""
    each = [f"{card_name(number)}: " for number in range(cards)]
    lines = [line for line in said if line.startswith(tuple(each))]
    assert len(lines) == cards, said
    return [
        line.removeprefix(starts)
        for line, starts in zip(lines, each, strict=True)
    ]


def with_an_error(describe, board, **arguments):
    """A board one of whose cards is given a step that no engine can do."""

    def script(cards, _fabric, _ids):
        program = sp.Program()
        x = program.input(FLOAT)
        program.step(NO_SUCH_OPERATION, [x], x)
        program.output(x)
        handle = yield from cards[UNLUCKY].load(program.image())
        with contextlib.suppress(sp.AcceleratorError):
            yield from cards[UNLUCKY].run(handle, bytes(FLOAT), FLOAT)
        yield from say_of_each(cards, the_errors)

    describe(board, script=script, errors=True, **arguments)


def with_a_crash(describe, board, **arguments):
    """A board one of whose cards has an engine that hangs, for good."""

    def script(cards, _fabric, _ids):
        placed[UNLUCKY].engines[0].broken = True
        yield from say_of_each(cards, how_its_run_ends)

    placed = describe(board, script=script, errors=True, **arguments)


def with_a_warm_card(describe, board, **arguments):
    """A board one of whose cards is warmer than the others."""

    def script(cards, _fabric, _ids):
        for number in range(len(cards)):
            placed[number].sensors.engines.celsius = (
                WARM if number == UNLUCKY else COOL
            )
        yield from say_of_each(cards, how_warm_it_is)

    placed = describe(
        board, script=script, errors=True, telemetry=True, **arguments
    )


def say_of_each(cards, what):
    """Say of each card what the steps `what(card)` return."""
    for number, card in enumerate(cards):
        yield from say(f"{card_name(number)}: {(yield from what(card))}")


def the_errors(card):
    records = (yield from card.errors()).records
    return "; ".join(str(record) for record in records) or "no errors"


def how_its_run_ends(card):
    """The answer to a run, or the crash and what its dump is of."""
    handle = yield from card.load(adding(1))
    try:
        answer = yield from card.run(handle, struct.pack("<f", 0.5), FLOAT)
    except sp.WorkloadCrashed:
        ended = "crashed"
    else:
        ended = str(*struct.unpack("<f", answer))
    dumps = [sp.CrashDump.from_bytes(dump) for dump in card.crash_dumps]
    return f"{ended}, dumps of runs {[dump.request for dump in dumps]}"


def how_warm_it_is(card):
    """What its engines' sensor says, once the card has looked at it again."""
    # A look may be under way, so it is the one after that which counts.
    looks = (yield from card.telemetry()).looks + 2
    while (now := (yield from card.telemetry())).looks < looks:
        yield sp.wait(sp.ms(10))
    return now.engines.celsius
