/*
 * Scale-up forwarder: the registers.
 *
 * What the host reads and writes of a card's forwarder: how many ports it
 * has, the table of which port each accelerator ID leaves by, whether the
 * fabric is ready, how each port's link is and what said it was at the far
 * end, what each port has sent and how much of it was forwarded, and the last
 * access that was refused.
 *
 * Generated from regs/scale_up_forwarder.rdl by tools/regs.py. Do not edit:
 * change the register map and run `uv run python tools/lint.py --fix`.
 */

#ifndef SOCPUPPET_REGS_SCALE_UP_FORWARDER_H_
#define SOCPUPPET_REGS_SCALE_UP_FORWARDER_H_

/* How many bytes of address space the block takes. */
#define SCALE_UP_FORWARDER_SIZE 0x800U

/*
 * How many ports the forwarder has: port 0, which is this card's own scale-up
 * port, and one for each neighbour. 2 to 32.
 */
#define SCALE_UP_FORWARDER_PORTS 0x000U

/* Which accelerator ID `ROUTE` is about. */
#define SCALE_UP_FORWARDER_ROUTE_ID          0x004U
/* The ID, ten bits. */
#define SCALE_UP_FORWARDER_ROUTE_ID_ID_MASK  0x000003FFU
#define SCALE_UP_FORWARDER_ROUTE_ID_ID_SHIFT 0U

/*
 * The route to the accelerator ID `ROUTE_ID` names: writing it writes the
 * table, and reading it reads it.
 */
#define SCALE_UP_FORWARDER_ROUTE            0x008U
/*
 * Which port an access for the ID goes out of: 0 for this card's own ID, and
 * a neighbour's port for any other.
 */
#define SCALE_UP_FORWARDER_ROUTE_PORT_MASK  0x000000FFU
#define SCALE_UP_FORWARDER_ROUTE_PORT_SHIFT 0U
/*
 * There is a route. An access for an ID with none is refused as having no
 * route.
 */
#define SCALE_UP_FORWARDER_ROUTE_VALID      (1U << 31U)

/*
 * Whether the fabric is ready, as whoever made it says on each of its cards.
 */
#define SCALE_UP_FORWARDER_READY       0x00CU
/*
 * The fabric is ready: this card, and every other in it, has its ID and its
 * table. The card's reset clears this card's. The forwarder forwards whether
 * or not this is set; it is for the host's programs that did not make the
 * fabric, to read before they use the links.
 */
#define SCALE_UP_FORWARDER_READY_READY (1U << 0U)

/*
 * Which ports' links interrupt the host: a bit for each port, bit 0 for port
 * 0. While it is set, the port's `CHANGED` raises `irq0`, once however many
 * ports have changed. While it is clear the port is masked: a change is kept
 * in its `CHANGED`, and interrupts once the bit is set. The card's reset
 * clears every bit.
 */
#define SCALE_UP_FORWARDER_INTERRUPT_ENABLE 0x010U

/* How each port's link is. */
#define SCALE_UP_FORWARDER_PORT_STATUS         0x080U
#define SCALE_UP_FORWARDER_PORT_STATUS_SIZE    0x080U
/*
 * The link is up: both ends have asked for it, and neither has taken it down
 * since.
 */
#define SCALE_UP_FORWARDER_PORT_STATUS_UP      (1U << 0U)
/* The link has come up or gone down since the host last cleared this. */
#define SCALE_UP_FORWARDER_PORT_STATUS_CHANGED (1U << 1U)

/*
 * What the far end of each port said it was, as the link was trained: the
 * serial number of the card there. Zero for a port whose link has never come
 * up.
 */
#define SCALE_UP_FORWARDER_PORT_FAR_END      0x100U
#define SCALE_UP_FORWARDER_PORT_FAR_END_SIZE 0x080U

/* What the host asks of each port. */
#define SCALE_UP_FORWARDER_PORT_CONTROL      0x180U
#define SCALE_UP_FORWARDER_PORT_CONTROL_SIZE 0x080U
/*
 * Hold the link down: a link that is up goes down, and the far end is told;
 * none comes up while this is set. Clearing it lets the port up again, and
 * the far end is told that too, so that it trains the link again.
 */
#define SCALE_UP_FORWARDER_PORT_CONTROL_DOWN (1U << 0U)

/*
 * The last access that came in by each port and was refused, here or further
 * on: port 0's is the last of this card's own. Zero if none was since the
 * card's reset.
 */
#define SCALE_UP_FORWARDER_PORT_REFUSED                       0x200U
#define SCALE_UP_FORWARDER_PORT_REFUSED_SIZE                  0x080U
/* Which accelerator ID it was for. */
#define SCALE_UP_FORWARDER_PORT_REFUSED_ID_MASK               0x000003FFU
#define SCALE_UP_FORWARDER_PORT_REFUSED_ID_SHIFT              0U
/*
 * Which port its route here names, or zero if it has none. If the link it
 * came in by is the one that is down, that port.
 */
#define SCALE_UP_FORWARDER_PORT_REFUSED_PORT_MASK             0x00FF0000U
#define SCALE_UP_FORWARDER_PORT_REFUSED_PORT_SHIFT            16U
/* Why. */
#define SCALE_UP_FORWARDER_PORT_REFUSED_REASON_MASK           0x03000000U
#define SCALE_UP_FORWARDER_PORT_REFUSED_REASON_SHIFT          24U
/* None has been refused. */
#define SCALE_UP_FORWARDER_PORT_REFUSED_REASON_NONE           0U
/* It reached outside the window of the card it was for. */
#define SCALE_UP_FORWARDER_PORT_REFUSED_REASON_OUTSIDE_WINDOW 1U
/* No route leads to its ID, or the route leads back or round. */
#define SCALE_UP_FORWARDER_PORT_REFUSED_REASON_NO_ROUTE       2U
/* A link on its way is down. */
#define SCALE_UP_FORWARDER_PORT_REFUSED_REASON_LINK_DOWN      3U
/*
 * It was refused further on: this forwarder sent it out of `PORT`, and the
 * refusal came back. Clear if it was refused here.
 */
#define SCALE_UP_FORWARDER_PORT_REFUSED_BEYOND                (1U << 31U)

/*
 * How many reads each port has sent out, counted where they leave. Each count
 * wraps at 32 bits.
 */
#define SCALE_UP_FORWARDER_PORT_READS      0x280U
#define SCALE_UP_FORWARDER_PORT_READS_SIZE 0x080U

/* How many writes each port has sent out. */
#define SCALE_UP_FORWARDER_PORT_WRITES      0x300U
#define SCALE_UP_FORWARDER_PORT_WRITES_SIZE 0x080U

/* How many atomics each port has sent out: adds, and compares and swaps. */
#define SCALE_UP_FORWARDER_PORT_ATOMICS      0x380U
#define SCALE_UP_FORWARDER_PORT_ATOMICS_SIZE 0x080U

/*
 * How many bytes of data those reads, writes and atomics carried, either way:
 * what a read brought back, what a write took, and an atomic's word.
 */
#define SCALE_UP_FORWARDER_PORT_BYTES      0x400U
#define SCALE_UP_FORWARDER_PORT_BYTES_SIZE 0x080U

/*
 * How many of the accesses each port has sent out were forwarded: they came
 * in from one neighbour and went out to another. The rest were this card's
 * own. Zero for port 0, whose accesses have arrived.
 */
#define SCALE_UP_FORWARDER_PORT_FORWARDED      0x480U
#define SCALE_UP_FORWARDER_PORT_FORWARDED_SIZE 0x080U

/* How many of the bytes in `PORT_BYTES` were those accesses'. */
#define SCALE_UP_FORWARDER_PORT_FORWARDED_BYTES      0x500U
#define SCALE_UP_FORWARDER_PORT_FORWARDED_BYTES_SIZE 0x080U

#endif /* SOCPUPPET_REGS_SCALE_UP_FORWARDER_H_ */
