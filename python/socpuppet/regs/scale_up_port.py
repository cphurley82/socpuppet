"""Scale-up port: the registers.

The card's end of its scale-up link: bringing the link up, which of the
switch's ports is at the far end, the card's accelerator ID, and the window of
the card's memory its peers may reach.

Generated from regs/scale_up_port.rdl by tools/regs.py. Do not edit: change
the register map and run `uv run python tools/lint.py --fix`.
"""

#: How many bytes of address space the block takes.
SIZE = 0x40

#: What the firmware asks of the link. Each bit is an action, and reads as
#: zero.
CONTROL = 0x00
#: Bring the link up: train it with whatever is at the far end, which takes
#: `training_ns`. `CHANGED` says when training has ended, up or not.
CONTROL_TRAIN = 1 << 0

#: How the link is.
STATUS = 0x04
#: The link is up: a switch's port answered at the far end, and nothing has
#: taken it down since.
STATUS_UP = 1 << 0
#: The link is being trained.
STATUS_TRAINING = 1 << 1
#: The link has come up or gone down, or training has ended, since this was
#: cleared.
STATUS_CHANGED = 1 << 2

#: Which bits of `STATUS` raise `irq` while they are set.
INTERRUPT_ENABLE = 0x08
INTERRUPT_ENABLE_CHANGED = 1 << 2

#: What this end tells the far end it is, as the link is trained: the card's
#: serial number, which the switch's manager reads to know which card is on
#: which of its ports.
SERIAL_NUMBER = 0x0C

#: Which of the switch's ports is at the far end, as it said when the link
#: came up. Zero while the link is down.
FAR_END = 0x10

#: The card's accelerator ID, which the host gives it: every access the card
#: sends says it is from this ID, and the switch routes accesses for it to
#: this card's port.
ACCELERATOR_ID = 0x14
#: The ID, ten bits.
ACCELERATOR_ID_ID_MASK = 0x000003FF
ACCELERATOR_ID_ID_SHIFT = 0
#: The card has been given its ID. Until then the port sends nothing, since no
#: route leads back to it.
ACCELERATOR_ID_ASSIGNED = 1 << 31

#: Where in the card's own memory the window its peers reach starts. A peer's
#: address counts from here.
WINDOW_BASE = 0x18

#: How many bytes the window is. A peer's access that reaches past it is
#: refused.
WINDOW_LENGTH = 0x1C

#: Whether the window is open.
WINDOW_CONTROL = 0x20
#: Peers may reach the window. While it is not open, every access a peer sends
#: is refused.
WINDOW_CONTROL_ENABLED = 1 << 0
