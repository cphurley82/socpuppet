/*
 * Scale-up port: the registers.
 *
 * The card's end of its scale-up link: bringing the link up, which of the
 * switch's ports is at the far end, the card's accelerator ID, and the window
 * of the card's memory its peers may reach.
 *
 * Generated from regs/scale_up_port.rdl by tools/regs.py. Do not edit: change
 * the register map and run `uv run python tools/lint.py --fix`.
 */

#ifndef SOCPUPPET_REGS_SCALE_UP_PORT_H_
#define SOCPUPPET_REGS_SCALE_UP_PORT_H_

/* How many bytes of address space the block takes. */
#define SCALE_UP_PORT_SIZE 0x40U

/*
 * What the firmware asks of the link. Each bit is an action, and reads as
 * zero.
 */
#define SCALE_UP_PORT_CONTROL       0x00U
/*
 * Bring the link up: train it with whatever is at the far end, which takes
 * `training_ns`. `CHANGED` says when training has ended, up or not.
 */
#define SCALE_UP_PORT_CONTROL_TRAIN (1U << 0U)

/* How the link is. */
#define SCALE_UP_PORT_STATUS          0x04U
/*
 * The link is up: a switch's port answered at the far end, and nothing has
 * taken it down since.
 */
#define SCALE_UP_PORT_STATUS_UP       (1U << 0U)
/* The link is being trained. */
#define SCALE_UP_PORT_STATUS_TRAINING (1U << 1U)
/*
 * The link has come up or gone down, or training has ended, since this was
 * cleared.
 */
#define SCALE_UP_PORT_STATUS_CHANGED  (1U << 2U)

/* Which bits of `STATUS` raise `irq` while they are set. */
#define SCALE_UP_PORT_INTERRUPT_ENABLE         0x08U
#define SCALE_UP_PORT_INTERRUPT_ENABLE_CHANGED (1U << 2U)

/*
 * What this end tells the far end it is, as the link is trained: the card's
 * serial number, which the switch's manager reads to know which card is on
 * which of its ports.
 */
#define SCALE_UP_PORT_SERIAL_NUMBER 0x0CU

/*
 * Which of the switch's ports is at the far end, as it said when the link
 * came up. Zero while the link is down.
 */
#define SCALE_UP_PORT_FAR_END 0x10U

/*
 * The card's accelerator ID, which the host gives it: every access the card
 * sends says it is from this ID, and the switch routes accesses for it to
 * this card's port.
 */
#define SCALE_UP_PORT_ACCELERATOR_ID          0x14U
/* The ID, ten bits. */
#define SCALE_UP_PORT_ACCELERATOR_ID_ID_MASK  0x000003FFU
#define SCALE_UP_PORT_ACCELERATOR_ID_ID_SHIFT 0U
/*
 * The card has been given its ID. Until then the port sends nothing, since no
 * route leads back to it.
 */
#define SCALE_UP_PORT_ACCELERATOR_ID_ASSIGNED (1U << 31U)

/*
 * Where in the card's own memory the window its peers reach starts. A peer's
 * address counts from here.
 */
#define SCALE_UP_PORT_WINDOW_BASE 0x18U

/*
 * How many bytes the window is. A peer's access that reaches past it is
 * refused.
 */
#define SCALE_UP_PORT_WINDOW_LENGTH 0x1CU

/* Whether the window is open. */
#define SCALE_UP_PORT_WINDOW_CONTROL         0x20U
/*
 * Peers may reach the window. While it is not open, every access a peer sends
 * is refused.
 */
#define SCALE_UP_PORT_WINDOW_CONTROL_ENABLED (1U << 0U)

#endif /* SOCPUPPET_REGS_SCALE_UP_PORT_H_ */
