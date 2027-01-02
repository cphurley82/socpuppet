"""The four kinds of card that a card's contract is held to.

Two are played by 🎭 the stand-in for the card's firmware, and two run the
real thing, the Zephyr application in firmware/accelerator on the card's own
CPU. One of each boots itself, and the other has no flash and is booted by
its host (docs/models/accelerator-card.md). What a host sees has to be the
same: a test takes a kind from `CARD_KINDS`, and gives its board what
`programs_of` says.
"""

import socpuppet as sp
from card_with_a_cpu import FIRMWARE, LOADER, ROM
from cast import ROM_FOR_A_32_BIT_CPU
from socpuppet.boards.accelerator_card import CardPrograms

STAND_IN = "the stand-in"
STAND_IN_FROM_HOST = "the stand-in, booted by its host"
ZEPHYR = "Zephyr"
ZEPHYR_FROM_HOST = "Zephyr, booted by its host"
CARD_KINDS = (STAND_IN, STAND_IN_FROM_HOST, ZEPHYR, ZEPHYR_FROM_HOST)
#: Those whose firmware runs on the card's own CPU.
KINDS_WITH_A_CPU = (ZEPHYR, ZEPHYR_FROM_HOST)
#: Those whose firmware contains a crash (docs/models/card-crashes.md).
KINDS_THAT_CONTAIN_A_CRASH = CARD_KINDS
#: 🚧 And those whose firmware looks at the card's sensors
#: (docs/models/card-telemetry.md), which the Zephyr application's will do too.
KINDS_THAT_LOOK_AT_THEIR_SENSORS = (STAND_IN, STAND_IN_FROM_HOST)


def programs_of(kind, firmware, *, from_rom=False):
    """What a card of `kind` runs, and where from: a `CardPrograms`.

    `firmware` is the fixture that finds an image by its file's name, or
    skips the test.

    With `from_rom`, Zephyr's card that boots itself starts in its boot ROM,
    which copies the firmware from its flash each time the card starts, as
    silicon's does. ⚠️ A test that resets the card needs it: Zephyr loaded
    the quick way, into RAM, sets its variables only once, when it is loaded,
    so after a reset it starts with what it had.
    """
    if kind == STAND_IN:
        return CardPrograms()
    if kind == STAND_IN_FROM_HOST:
        return CardPrograms(from_host=True)
    image = str(firmware(FIRMWARE))
    if kind == ZEPHYR_FROM_HOST:
        # The card's `CardPrograms` finds these beside the image.
        for program in (ROM, LOADER):
            firmware(program)
        return CardPrograms(image=image, from_host=True)
    rom = str(firmware(ROM_FOR_A_32_BIT_CPU)) if from_rom else None
    return CardPrograms(image=image, rom=rom)


#: How long the stand-in takes over each thing it does, unless a test says.
A_MICROSECOND = sp.us(1)


def taking_its_time(script, each_takes=A_MICROSECOND):
    """🎭 `script`, with so much time gone before each thing it does."""

    def steps():
        doing = script()
        answer = None
        while True:
            try:
                operation = doing.send(answer)
            except StopIteration:
                return
            yield sp.wait(each_takes)
            answer = yield operation

    return steps
