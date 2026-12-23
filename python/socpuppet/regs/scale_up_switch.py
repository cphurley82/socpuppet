"""Scale-up switch: the registers.

What the host's fabric manager reads and writes of the switch: how many ports
it has, how each port's link is and what said it was at the far end, the route
table from accelerator ID to port, whether the fabric is ready, and what each
port's card has sent across it.

Generated from regs/scale_up_switch.rdl by tools/regs.py. Do not edit: change
the register map and run `uv run python tools/lint.py --fix`.
"""

#: How many bytes of address space the block takes.
SIZE = 0x100

#: How many ports the switch has, 1 to 8.
PORTS = 0x00

#: The fabric manager's mark that it has finished.
READY = 0x04
#: The fabric is ready: every card has its ID and every route is written. The
#: switch routes whether or not this is set; the host's runtime reads it
#: before it lets a program use the link.
READY_READY = 1 << 0

#: Which accelerator ID `ROUTE` is about.
ROUTE_ID = 0x08
#: The ID, ten bits.
ROUTE_ID_ID_MASK = 0x000003FF
ROUTE_ID_ID_SHIFT = 0

#: The route to the accelerator ID `ROUTE_ID` names: writing it writes the
#: table, and reading it reads it.
ROUTE = 0x0C
#: Which port an access for the ID goes out of.
ROUTE_PORT_MASK = 0x000000FF
ROUTE_PORT_SHIFT = 0
#: There is a route. An access for an ID with none is refused as having no
#: route.
ROUTE_VALID = 1 << 31

#: Which ports' links interrupt the host: a bit for each port, bit 0 for port
#: 0. While it is set, the port's `CHANGED` raises `irq0`, once however many
#: ports have changed. While it is clear the port is masked: a change is kept
#: in its `CHANGED`, and interrupts once the bit is set.
INTERRUPT_ENABLE = 0x10
INTERRUPT_ENABLE_PORTS_MASK = 0x000000FF
INTERRUPT_ENABLE_PORTS_SHIFT = 0

#: How each port's link is.
PORT_STATUS = 0x20
PORT_STATUS_SIZE = 0x20
#: The link is up: the far end trained it, and the port has not been held down
#: since.
PORT_STATUS_UP = 1 << 0
#: The link has come up or gone down since the host last cleared this: so a
#: link that went down and came up again between two looks is not missed, as a
#: card's reset would make it.
PORT_STATUS_CHANGED = 1 << 1

#: What the far end of each port said it was, as it trained the link: a card's
#: serial number. Zero for a port whose link has never come up.
PORT_FAR_END = 0x40
PORT_FAR_END_SIZE = 0x20

#: What the host asks of each port.
PORT_CONTROL = 0x60
PORT_CONTROL_SIZE = 0x20
#: Hold the link down: a link that is up goes down, and the far end is told;
#: none comes up while this is set. Clearing it lets the port up again, and
#: the far end is told that too, so that it trains the link again.
PORT_CONTROL_DOWN = 1 << 0

#: How many reads the card on each port has sent that the switch routed to
#: another port: what crossed the link, counted where it came in. Each count
#: wraps at 32 bits.
PORT_READS = 0x80
PORT_READS_SIZE = 0x20

#: How many writes the card on each port has sent that the switch routed.
PORT_WRITES = 0xA0
PORT_WRITES_SIZE = 0x20

#: How many atomics the card on each port has sent that the switch routed:
#: adds, and compares and swaps.
PORT_ATOMICS = 0xC0
PORT_ATOMICS_SIZE = 0x20

#: How many bytes of data those reads, writes and atomics carried, either way:
#: what a read brought back, what a write took, and an atomic's word.
PORT_BYTES = 0xE0
PORT_BYTES_SIZE = 0x20
