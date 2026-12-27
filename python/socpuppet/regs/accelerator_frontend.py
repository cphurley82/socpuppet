"""Accelerator frontend: the registers.

The CPU's side of the card's frontend: what the host has done, where its rings
are, the heads and tails the firmware moves, how the card boots, and the
straps that say which card this is.

Generated from regs/accelerator_frontend.rdl by tools/regs.py. Do not edit:
change the register map and run `uv run python tools/lint.py --fix`.
"""

#: How many bytes of address space the block takes.
SIZE = 0x100

#: What the firmware says of itself.
CONTROL = 0x00
#: The firmware takes requests. The host sees it as `READY` while it has the
#: card enabled; disabling the card clears it.
CONTROL_READY = 1 << 0

#: What the host has done.
STATUS = 0x04
#: The host has enabled the card: its rings are set up, and empty.
STATUS_ENABLED = 1 << 0
#: The host has disabled the card, which is a reset. The firmware lets go of
#: everything it held for the host before it writes the one back.
STATUS_DISABLED = 1 << 1
#: The host has rung the doorbell: it wrote the request ring's tail.
STATUS_DOORBELL = 1 << 2
#: The host has read responses: it wrote the response ring's head, which gives
#: slots back to a ring that may have been full.
STATUS_RESPONSES_READ = 1 << 3

#: Which bits of `STATUS` raise `cpu_irq` while they are set.
INTERRUPT_ENABLE = 0x08
INTERRUPT_ENABLE_ENABLED = 1 << 0
INTERRUPT_ENABLE_DISABLED = 1 << 1
INTERRUPT_ENABLE_DOORBELL = 1 << 2
INTERRUPT_ENABLE_RESPONSES_READ = 1 << 3

#: Where the host's request ring is, the low 32 bits.
REQUEST_BASE_LOW = 0x0C

#: The high 32 bits of where it is.
REQUEST_BASE_HIGH = 0x10

#: How many requests of 64 bytes it has room for.
REQUEST_SLOTS = 0x14

#: The slot of the next request the firmware will take. It writes the slot
#: after a request once it has dealt with it, which the host sees.
REQUEST_HEAD = 0x18

#: The host's: the slot after the last request it has put in the ring.
REQUEST_TAIL = 0x1C

#: Where the host's response ring is, the low 32 bits.
RESPONSE_BASE_LOW = 0x20

#: The high 32 bits of where it is.
RESPONSE_BASE_HIGH = 0x24

#: How many responses of 32 bytes it has room for.
RESPONSE_SLOTS = 0x28

#: The host's: the slot of the next response it will read.
RESPONSE_HEAD = 0x2C

#: The slot after the last response the firmware has written into the ring.
#: Writing it hands the responses before it to the host, and interrupts the
#: host if the ring was empty.
RESPONSE_TAIL = 0x30

#: The card's serial number, which no other card on the host shares. The host
#: reads it in the card's identity.
SERIAL_NUMBER = 0x34

#: How many bytes of memory the card has, from where its devicetree says its
#: memory starts.
MEMORY_SIZE = 0x38

#: The host's `ABORT`: the ID of the last of the `EXECUTE`s the host wants
#: stopped. Zero until the host writes it, and again whenever the host enables
#: the card.
ABORT = 0x3C

#: The card's: how far it has got in its boot.
BOOT_STAGE = 0x40
#: The card boots by itself, from its own flash, and asks the host for
#: nothing. It is so from power-on, and stays so.
BOOT_STAGE_BOOTS_ITSELF = 0
#: The card boots from its host, and has just been powered on or reset: its
#: ROM has not spoken yet.
BOOT_STAGE_STARTING = 1
#: Its ROM runs, and waits for the host to offer it a loader.
BOOT_STAGE_ROM = 2
#: Its loader runs.
BOOT_STAGE_LOADER = 3
#: Its firmware runs: the host can set its rings up and enable the card.
BOOT_STAGE_FIRMWARE = 4
