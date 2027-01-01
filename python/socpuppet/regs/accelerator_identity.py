"""Accelerator identity: the registers.

What the card has. The words it does not use are zero.

Generated from regs/accelerator_identity.rdl by tools/regs.py. Do not edit:
change the register map and run `uv run python tools/lint.py --fix`.
"""

#: How many bytes of address space the block takes.
SIZE = 0x40

#: How many bytes of memory the card has for programs.
MEMORY_SIZE = 0x00

#: How many of those bytes no program has.
MEMORY_FREE = 0x04

#: How many programs the card holds.
PROGRAMS = 0x08

#: The most programs it can hold at once.
MOST_PROGRAMS = 0x0C

#: Which card it is: no other card on the host says the same number.
SERIAL_NUMBER = 0x10

#: Which version of the host interface it speaks: of its requests, responses,
#: identity and program image.
INTERFACE_VERSION = 0x14
#: The requests, responses, identity and program image these maps lay out,
#: before the scale-up link.
INTERFACE_VERSION_FIRST = 1
#: The first's, and the scale-up link: `ASSIGN_ID`, the identity's
#: `ACCELERATOR_ID`, `LINK` and `SWITCH_PORT`, a program's export, and the
#: link's three refusals.
INTERFACE_VERSION_SECOND = 2
#: The second's, and what a fault in the middle of a job needs: a program's
#: step that waits (`WAIT`), the host's `ABORT` and `RESET`, the status
#: `ABORTED`, and an export that starts as zeros.
INTERFACE_VERSION_THIRD = 3
#: The third's, and a program's entries: the image's third layout with its
#: table of them, an `EXECUTE`'s `ENTRY`, and the status `BAD_ENTRY`.
INTERFACE_VERSION_FOURTH = 4
#: The fourth's, and data channels: the firmware answers on each that the card
#: has, a program belongs to the channel it was loaded on, and the status
#: `CONTROL_CHANNEL_ONLY`.
INTERFACE_VERSION_FIFTH = 5
#: The fifth's, and errors: on a card whose `STATUS.ERRORS` is set the
#: firmware reports each error it has and writes a record of it in the event
#: ring, and the status `MEMORY_ERROR`.
INTERFACE_VERSION_SIXTH = 6
#: The sixth's, on every card, with errors or without, which `STATUS.ERRORS`
#: alone says; and activations: `ACTIVATE`, `DEACTIVATE`, a response's
#: `ENGINES`, the identity's `ENGINES`, the `ENGINE` of an error's record, and
#: the statuses `NO_ENGINE` and `ACTIVATED`.
INTERFACE_VERSION_SEVENTH = 7
#: The seventh's, on every card, and crashes: an engine that fails is reset by
#: itself, the status `CRASHED`, an `ACTIVATE` that restarts an activation,
#: the identity's `RETIRED`, and, of an error's record, `CRASH` and `DUMP`,
#: with the dump they tell of.
INTERFACE_VERSION_EIGHTH = 8
#: The eighth's, on every card, and telemetry: on a card whose `TELEMETRY` is
#: not 0 the firmware looks at its sensors and keeps the telemetry page, the
#: status `TOO_HOT`, and, of an error's record, the source `SENSOR` and its
#: `READING`.
INTERFACE_VERSION_NINTH = 9

#: Which version of its firmware it runs, as the firmware numbers them.
FIRMWARE_VERSION = 0x18

#: Which firmware it runs: its name, in up to 16 bytes of ASCII, with zeros
#: after it if it is shorter.
FIRMWARE_NAME = 0x20
FIRMWARE_NAME_SIZE = 0x10

#: The card's accelerator ID on the scale-up link, as its port has it.
ACCELERATOR_ID = 0x30
#: The ID, ten bits.
ACCELERATOR_ID_ID_MASK = 0x000003FF
ACCELERATOR_ID_ID_SHIFT = 0
#: The host has given the card an ID: until then it has none.
ACCELERATOR_ID_ASSIGNED = 1 << 31

#: How the card's scale-up link is.
LINK = 0x34
#: It is up.
LINK_UP = 1 << 0

#: Which of the switch's ports the card's link is on, while it is up.
SWITCH_PORT = 0x38

#: The card's engines. Zero from firmware that speaks an interface version
#: before `SEVENTH`.
ENGINES = 0x3C
#: How many it has.
ENGINES_COUNT_MASK = 0x000000FF
ENGINES_COUNT_SHIFT = 0
#: How many of them were idle when the card looked: no activation has them,
#: and no run is on them.
ENGINES_IDLE_MASK = 0x0000FF00
ENGINES_IDLE_SHIFT = 8
#: How many of them are not used any more, since they did not come back from a
#: crash. 0 from firmware before `EIGHTH`.
ENGINES_RETIRED_MASK = 0x00FF0000
ENGINES_RETIRED_SHIFT = 16
