/*
 * Accelerator frontend: the registers.
 *
 * The CPU's side of the card's frontend: what the host has done, where its
 * rings are, the heads and tails the firmware moves, how the card boots, and
 * the straps that say which card this is.
 *
 * Generated from regs/accelerator_frontend.rdl by tools/regs.py. Do not edit:
 * change the register map and run `uv run python tools/lint.py --fix`.
 */

#ifndef SOCPUPPET_REGS_ACCELERATOR_FRONTEND_H_
#define SOCPUPPET_REGS_ACCELERATOR_FRONTEND_H_

/* How many bytes of address space the block takes. */
#define ACCELERATOR_FRONTEND_SIZE 0x100U

/* What the firmware says of itself. */
#define ACCELERATOR_FRONTEND_CONTROL       0x00U
/*
 * The firmware takes requests. The host sees it as `READY` while it has the
 * card enabled; disabling the card clears it.
 */
#define ACCELERATOR_FRONTEND_CONTROL_READY (1U << 0U)

/* What the host has done. */
#define ACCELERATOR_FRONTEND_STATUS                0x04U
/* The host has enabled the card: its rings are set up, and empty. */
#define ACCELERATOR_FRONTEND_STATUS_ENABLED        (1U << 0U)
/*
 * The host has disabled the card, which is a reset. The firmware lets go of
 * everything it held for the host before it writes the one back.
 */
#define ACCELERATOR_FRONTEND_STATUS_DISABLED       (1U << 1U)
/* The host has rung the doorbell: it wrote the request ring's tail. */
#define ACCELERATOR_FRONTEND_STATUS_DOORBELL       (1U << 2U)
/*
 * The host has read responses: it wrote the response ring's head, which gives
 * slots back to a ring that may have been full.
 */
#define ACCELERATOR_FRONTEND_STATUS_RESPONSES_READ (1U << 3U)

/* Which bits of `STATUS` raise `cpu_irq` while they are set. */
#define ACCELERATOR_FRONTEND_INTERRUPT_ENABLE                0x08U
#define ACCELERATOR_FRONTEND_INTERRUPT_ENABLE_ENABLED        (1U << 0U)
#define ACCELERATOR_FRONTEND_INTERRUPT_ENABLE_DISABLED       (1U << 1U)
#define ACCELERATOR_FRONTEND_INTERRUPT_ENABLE_DOORBELL       (1U << 2U)
#define ACCELERATOR_FRONTEND_INTERRUPT_ENABLE_RESPONSES_READ (1U << 3U)

/* Where the host's request ring is, the low 32 bits. */
#define ACCELERATOR_FRONTEND_REQUEST_BASE_LOW 0x0CU

/* The high 32 bits of where it is. */
#define ACCELERATOR_FRONTEND_REQUEST_BASE_HIGH 0x10U

/* How many requests of 64 bytes it has room for. */
#define ACCELERATOR_FRONTEND_REQUEST_SLOTS 0x14U

/*
 * The slot of the next request the firmware will take. It writes the slot
 * after a request once it has dealt with it, which the host sees.
 */
#define ACCELERATOR_FRONTEND_REQUEST_HEAD 0x18U

/* The host's: the slot after the last request it has put in the ring. */
#define ACCELERATOR_FRONTEND_REQUEST_TAIL 0x1CU

/* Where the host's response ring is, the low 32 bits. */
#define ACCELERATOR_FRONTEND_RESPONSE_BASE_LOW 0x20U

/* The high 32 bits of where it is. */
#define ACCELERATOR_FRONTEND_RESPONSE_BASE_HIGH 0x24U

/* How many responses of 32 bytes it has room for. */
#define ACCELERATOR_FRONTEND_RESPONSE_SLOTS 0x28U

/* The host's: the slot of the next response it will read. */
#define ACCELERATOR_FRONTEND_RESPONSE_HEAD 0x2CU

/*
 * The slot after the last response the firmware has written into the ring.
 * Writing it hands the responses before it to the host, and interrupts the
 * host if the ring was empty.
 */
#define ACCELERATOR_FRONTEND_RESPONSE_TAIL 0x30U

/*
 * The card's serial number, which no other card on the host shares. The host
 * reads it in the card's identity.
 */
#define ACCELERATOR_FRONTEND_SERIAL_NUMBER 0x34U

/*
 * How many bytes of memory the card has, from where its devicetree says its
 * memory starts.
 */
#define ACCELERATOR_FRONTEND_MEMORY_SIZE 0x38U

/*
 * The host's `ABORT`: the ID of the last of the `EXECUTE`s the host wants
 * stopped. Zero until the host writes it, and again whenever the host enables
 * the card.
 */
#define ACCELERATOR_FRONTEND_ABORT 0x3CU

/* The card's: how far it has got in its boot. */
#define ACCELERATOR_FRONTEND_BOOT_STAGE              0x40U
/*
 * The card boots by itself, from its own flash, and asks the host for
 * nothing. It is so from power-on, and stays so.
 */
#define ACCELERATOR_FRONTEND_BOOT_STAGE_BOOTS_ITSELF 0U
/*
 * The card boots from its host, and has just been powered on or reset: its
 * ROM has not spoken yet.
 */
#define ACCELERATOR_FRONTEND_BOOT_STAGE_STARTING     1U
/* Its ROM runs, and waits for the host to offer it a loader. */
#define ACCELERATOR_FRONTEND_BOOT_STAGE_ROM          2U
/* Its loader runs. */
#define ACCELERATOR_FRONTEND_BOOT_STAGE_LOADER       3U
/* Its firmware runs: the host can set its rings up and enable the card. */
#define ACCELERATOR_FRONTEND_BOOT_STAGE_FIRMWARE     4U

#endif /* SOCPUPPET_REGS_ACCELERATOR_FRONTEND_H_ */
