"""Scale-up forwarder: the registers.

What the host reads and writes of a card's forwarder: how many ports it has,
the table of which port each accelerator ID leaves by, whether the fabric is
ready, how each port's link is and what said it was at the far end, what each
port has sent and how much of it was forwarded, and the last access that was
refused.

Generated from regs/scale_up_forwarder.rdl by tools/regs.py. Do not edit:
change the register map and run `uv run python tools/lint.py --fix`.
"""

#: How many bytes of address space the block takes.
SIZE = 0x800

#: How many ports the forwarder has: port 0, which is this card's own scale-up
#: port, and one for each neighbour. 2 to 32.
PORTS = 0x000

#: Which accelerator ID `ROUTE` is about.
ROUTE_ID = 0x004
#: The ID, ten bits.
ROUTE_ID_ID_MASK = 0x000003FF
ROUTE_ID_ID_SHIFT = 0

#: The route to the accelerator ID `ROUTE_ID` names: writing it writes the
#: table, and reading it reads it.
ROUTE = 0x008
#: Which port an access for the ID goes out of: 0 for this card's own ID, and
#: a neighbour's port for any other.
ROUTE_PORT_MASK = 0x000000FF
ROUTE_PORT_SHIFT = 0
#: There is a route. An access for an ID with none is refused as having no
#: route.
ROUTE_VALID = 1 << 31

#: Whether the fabric is ready, as whoever made it says on each of its cards.
READY = 0x00C
#: The fabric is ready: this card, and every other in it, has its ID and its
#: table. The card's reset clears this card's. The forwarder forwards whether
#: or not this is set; it is for the host's programs that did not make the
#: fabric, to read before they use the links.
READY_READY = 1 << 0

#: Which ports' links interrupt the host: a bit for each port, bit 0 for port
#: 0. While it is set, the port's `CHANGED` raises `irq0`, once however many
#: ports have changed. While it is clear the port is masked: a change is kept
#: in its `CHANGED`, and interrupts once the bit is set. The card's reset
#: clears every bit.
INTERRUPT_ENABLE = 0x010

#: How each port's link is.
PORT_STATUS = 0x080
PORT_STATUS_SIZE = 0x080
#: The link is up: both ends have asked for it, and neither has taken it down
#: since.
PORT_STATUS_UP = 1 << 0
#: The link has come up or gone down since the host last cleared this.
PORT_STATUS_CHANGED = 1 << 1

#: What the far end of each port said it was, as the link was trained: the
#: serial number of the card there. Zero for a port whose link has never come
#: up.
PORT_FAR_END = 0x100
PORT_FAR_END_SIZE = 0x080

#: What the host asks of each port.
PORT_CONTROL = 0x180
PORT_CONTROL_SIZE = 0x080
#: Hold the link down: a link that is up goes down, and the far end is told;
#: none comes up while this is set. Clearing it lets the port up again, and
#: the far end is told that too, so that it trains the link again.
PORT_CONTROL_DOWN = 1 << 0

#: The last access that came in by each port and was refused, here or further
#: on: port 0's is the last of this card's own. Zero if none was since the
#: card's reset.
PORT_REFUSED = 0x200
PORT_REFUSED_SIZE = 0x080
#: Which accelerator ID it was for.
PORT_REFUSED_ID_MASK = 0x000003FF
PORT_REFUSED_ID_SHIFT = 0
#: Which port its route here names, or zero if it has none. If the link it
#: came in by is the one that is down, that port.
PORT_REFUSED_PORT_MASK = 0x00FF0000
PORT_REFUSED_PORT_SHIFT = 16
#: Why.
PORT_REFUSED_REASON_MASK = 0x03000000
PORT_REFUSED_REASON_SHIFT = 24
#: None has been refused.
PORT_REFUSED_REASON_NONE = 0
#: It reached outside the window of the card it was for.
PORT_REFUSED_REASON_OUTSIDE_WINDOW = 1
#: No route leads to its ID, or the route leads back or round.
PORT_REFUSED_REASON_NO_ROUTE = 2
#: A link on its way is down.
PORT_REFUSED_REASON_LINK_DOWN = 3
#: It was refused further on: this forwarder sent it out of `PORT`, and the
#: refusal came back. Clear if it was refused here.
PORT_REFUSED_BEYOND = 1 << 31

#: How many reads each port has sent out, counted where they leave. Each count
#: wraps at 32 bits.
PORT_READS = 0x280
PORT_READS_SIZE = 0x080

#: How many writes each port has sent out.
PORT_WRITES = 0x300
PORT_WRITES_SIZE = 0x080

#: How many atomics each port has sent out: adds, and compares and swaps.
PORT_ATOMICS = 0x380
PORT_ATOMICS_SIZE = 0x080

#: How many bytes of data those reads, writes and atomics carried, either way:
#: what a read brought back, what a write took, and an atomic's word.
PORT_BYTES = 0x400
PORT_BYTES_SIZE = 0x080

#: How many of the accesses each port has sent out were forwarded: they came
#: in from one neighbour and went out to another. The rest were this card's
#: own. Zero for port 0, whose accesses have arrived.
PORT_FORWARDED = 0x480
PORT_FORWARDED_SIZE = 0x080

#: How many of the bytes in `PORT_BYTES` were those accesses'.
PORT_FORWARDED_BYTES = 0x500
PORT_FORWARDED_BYTES_SIZE = 0x080
