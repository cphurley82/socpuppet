/*
 * Scale-up switch: the registers.
 *
 * What the host's fabric manager reads and writes of the switch: how many
 * ports it has, how each port's link is and what said it was at the far end,
 * the route table from accelerator ID to port, whether the fabric is ready,
 * and what each port's card has sent across it.
 *
 * Generated from regs/scale_up_switch.rdl by tools/regs.py. Do not edit:
 * change the register map and run `uv run python tools/lint.py --fix`.
 */

#ifndef SOCPUPPET_REGS_SCALE_UP_SWITCH_H_
#define SOCPUPPET_REGS_SCALE_UP_SWITCH_H_

/* How many bytes of address space the block takes. */
#define SCALE_UP_SWITCH_SIZE 0x100U

/* How many ports the switch has, 1 to 8. */
#define SCALE_UP_SWITCH_PORTS 0x00U

/* The fabric manager's mark that it has finished. */
#define SCALE_UP_SWITCH_READY       0x04U
/*
 * The fabric is ready: every card has its ID and every route is written. The
 * switch routes whether or not this is set; the host's runtime reads it
 * before it lets a program use the link.
 */
#define SCALE_UP_SWITCH_READY_READY (1U << 0U)

/* Which accelerator ID `ROUTE` is about. */
#define SCALE_UP_SWITCH_ROUTE_ID          0x08U
/* The ID, ten bits. */
#define SCALE_UP_SWITCH_ROUTE_ID_ID_MASK  0x000003FFU
#define SCALE_UP_SWITCH_ROUTE_ID_ID_SHIFT 0U

/*
 * The route to the accelerator ID `ROUTE_ID` names: writing it writes the
 * table, and reading it reads it.
 */
#define SCALE_UP_SWITCH_ROUTE            0x0CU
/* Which port an access for the ID goes out of. */
#define SCALE_UP_SWITCH_ROUTE_PORT_MASK  0x000000FFU
#define SCALE_UP_SWITCH_ROUTE_PORT_SHIFT 0U
/*
 * There is a route. An access for an ID with none is refused as having no
 * route.
 */
#define SCALE_UP_SWITCH_ROUTE_VALID      (1U << 31U)

/*
 * Which ports' links interrupt the host: a bit for each port, bit 0 for port
 * 0. While it is set, the port's `CHANGED` raises `irq0`, once however many
 * ports have changed. While it is clear the port is masked: a change is kept
 * in its `CHANGED`, and interrupts once the bit is set.
 */
#define SCALE_UP_SWITCH_INTERRUPT_ENABLE             0x10U
#define SCALE_UP_SWITCH_INTERRUPT_ENABLE_PORTS_MASK  0x000000FFU
#define SCALE_UP_SWITCH_INTERRUPT_ENABLE_PORTS_SHIFT 0U

/* How each port's link is. */
#define SCALE_UP_SWITCH_PORT_STATUS         0x20U
#define SCALE_UP_SWITCH_PORT_STATUS_SIZE    0x20U
/*
 * The link is up: the far end trained it, and the port has not been held down
 * since.
 */
#define SCALE_UP_SWITCH_PORT_STATUS_UP      (1U << 0U)
/*
 * The link has come up or gone down since the host last cleared this: so a
 * link that went down and came up again between two looks is not missed, as a
 * card's reset would make it.
 */
#define SCALE_UP_SWITCH_PORT_STATUS_CHANGED (1U << 1U)

/*
 * What the far end of each port said it was, as it trained the link: a card's
 * serial number. Zero for a port whose link has never come up.
 */
#define SCALE_UP_SWITCH_PORT_FAR_END      0x40U
#define SCALE_UP_SWITCH_PORT_FAR_END_SIZE 0x20U

/* What the host asks of each port. */
#define SCALE_UP_SWITCH_PORT_CONTROL      0x60U
#define SCALE_UP_SWITCH_PORT_CONTROL_SIZE 0x20U
/*
 * Hold the link down: a link that is up goes down, and the far end is told;
 * none comes up while this is set. Clearing it lets the port up again, and
 * the far end is told that too, so that it trains the link again.
 */
#define SCALE_UP_SWITCH_PORT_CONTROL_DOWN (1U << 0U)

/*
 * How many reads the card on each port has sent that the switch routed to
 * another port: what crossed the link, counted where it came in. Each count
 * wraps at 32 bits.
 */
#define SCALE_UP_SWITCH_PORT_READS      0x80U
#define SCALE_UP_SWITCH_PORT_READS_SIZE 0x20U

/* How many writes the card on each port has sent that the switch routed. */
#define SCALE_UP_SWITCH_PORT_WRITES      0xA0U
#define SCALE_UP_SWITCH_PORT_WRITES_SIZE 0x20U

/*
 * How many atomics the card on each port has sent that the switch routed:
 * adds, and compares and swaps.
 */
#define SCALE_UP_SWITCH_PORT_ATOMICS      0xC0U
#define SCALE_UP_SWITCH_PORT_ATOMICS_SIZE 0x20U

/*
 * How many bytes of data those reads, writes and atomics carried, either way:
 * what a read brought back, what a write took, and an atomic's word.
 */
#define SCALE_UP_SWITCH_PORT_BYTES      0xE0U
#define SCALE_UP_SWITCH_PORT_BYTES_SIZE 0x20U

#endif /* SOCPUPPET_REGS_SCALE_UP_SWITCH_H_ */
