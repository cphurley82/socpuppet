/*
 * Accelerator rings: the registers.
 *
 * The host's side of the card's frontend: whether the card is on, and where
 * the host's two rings are, with the head and the tail of each.
 *
 * Generated from regs/accelerator_rings.rdl by tools/regs.py. Do not edit:
 * change the register map and run `uv run python tools/lint.py --fix`.
 */

#ifndef SOCPUPPET_REGS_ACCELERATOR_RINGS_H_
#define SOCPUPPET_REGS_ACCELERATOR_RINGS_H_

/* How many bytes of address space the block takes. */
#define ACCELERATOR_RINGS_SIZE 0x1000U

/* What the host asks of the card. */
#define ACCELERATOR_RINGS_CONTROL        0x000U
/*
 * The host has set its rings up and wants the card to take requests. Setting
 * it puts both rings' heads and tails at 0; clearing it is a reset, after
 * which the card holds nothing from before, and disables every data channel
 * with it.
 */
#define ACCELERATOR_RINGS_CONTROL_ENABLE (1U << 0U)

/* What the card says of itself. */
#define ACCELERATOR_RINGS_STATUS                0x004U
/*
 * The card's firmware has seen the host enable it and takes requests. Clear
 * while the host has not enabled it.
 */
#define ACCELERATOR_RINGS_STATUS_READY          (1U << 0U)
/*
 * How many data channels the card has beside its control channel, as the
 * board made it: the same from power-on, whatever `READY` says, and 0 for a
 * card with none.
 */
#define ACCELERATOR_RINGS_STATUS_CHANNELS_MASK  0x00000F00U
#define ACCELERATOR_RINGS_STATUS_CHANNELS_SHIFT 8U
/*
 * The card reports its errors, as the board made it: it has the registers
 * that are about errors and events. On a card that does not, an access to one
 * of those is refused.
 */
#define ACCELERATOR_RINGS_STATUS_ERRORS         (1U << 12U)

/*
 * Where the request ring is in the host's memory, the low 32 bits. Set it
 * before `ENABLE`.
 */
#define ACCELERATOR_RINGS_REQUEST_BASE_LOW 0x008U

/* The high 32 bits of where it is. */
#define ACCELERATOR_RINGS_REQUEST_BASE_HIGH 0x00CU

/*
 * How many requests of 64 bytes the ring has room for, one of them always
 * empty. Set it before `ENABLE`.
 */
#define ACCELERATOR_RINGS_REQUEST_SLOTS 0x010U

/*
 * The card's: the slot of the next request it will take. The slots from here
 * up to the tail hold requests it has not taken yet.
 */
#define ACCELERATOR_RINGS_REQUEST_HEAD 0x014U

/*
 * The host's: the slot after the last request it has put in the ring. Writing
 * it is the doorbell, which tells the card there is something new.
 */
#define ACCELERATOR_RINGS_REQUEST_TAIL 0x018U

/*
 * Where the response ring is in the host's memory, the low 32 bits. Set it
 * before `ENABLE`.
 */
#define ACCELERATOR_RINGS_RESPONSE_BASE_LOW 0x01CU

/* The high 32 bits of where it is. */
#define ACCELERATOR_RINGS_RESPONSE_BASE_HIGH 0x020U

/*
 * How many responses of 32 bytes the ring has room for, one of them always
 * empty. Set it before `ENABLE`.
 */
#define ACCELERATOR_RINGS_RESPONSE_SLOTS 0x024U

/*
 * The host's: the slot of the next response it will read. Writing it gives
 * the slots before it back to the card, and acknowledges the interrupt. After
 * writing it, read `RESPONSE_TAIL` again: a response the card wrote while the
 * head lagged behind raises no interrupt of its own.
 */
#define ACCELERATOR_RINGS_RESPONSE_HEAD 0x028U

/*
 * The card's: the slot after the last response it has written. When it moves
 * on from the head, the ring was empty and is not, the card interrupts on its
 * vector 0.
 */
#define ACCELERATOR_RINGS_RESPONSE_TAIL 0x02CU

/* Resets the whole card. Each bit is an action. */
#define ACCELERATOR_RINGS_RESET      0x030U
/*
 * Reset the card, as at power-on: its CPU starts its firmware again, and its
 * frontend, tensor engine and scale-up port forget everything, so that its
 * programs and its accelerator ID are gone and its link goes down until the
 * firmware trains it again. The host sets its rings up and enables the card
 * again afterwards, as it did at first.
 */
#define ACCELERATOR_RINGS_RESET_CARD (1U << 0U)

/*
 * Stops runs: every `EXECUTE` whose `ID` is this one, or one sent before it,
 * and that the card has not yet answered, ends with the status `ABORTED`,
 * whether it has started or not. The firmware reads it as the card's CPU's
 * `ABORT`. Enabling the card sets it to zero, which stops nothing.
 */
#define ACCELERATOR_RINGS_ABORT 0x034U

/*
 * Where the registers of the card's scale-up forwarder are, in bytes from the
 * start of this BAR. Zero for a card that has none: one whose scale-up port
 * is its only link. Its interrupt is on the vector after the last channel's,
 * 1 + `STATUS.CHANNELS`.
 */
#define ACCELERATOR_RINGS_FORWARDER 0x038U

/* The card's: how far it has got in its boot. */
#define ACCELERATOR_RINGS_BOOT_STAGE              0x040U
/*
 * The card boots by itself, from its own flash, and asks the host for
 * nothing. It is so from power-on, and stays so.
 */
#define ACCELERATOR_RINGS_BOOT_STAGE_BOOTS_ITSELF 0U
/*
 * The card boots from its host, and has just been powered on or reset: its
 * ROM has not spoken yet.
 */
#define ACCELERATOR_RINGS_BOOT_STAGE_STARTING     1U
/* Its ROM runs, and waits for the host to offer it a loader. */
#define ACCELERATOR_RINGS_BOOT_STAGE_ROM          2U
/* Its loader runs. */
#define ACCELERATOR_RINGS_BOOT_STAGE_LOADER       3U
/* Its firmware runs: the host can set its rings up and enable the card. */
#define ACCELERATOR_RINGS_BOOT_STAGE_FIRMWARE     4U

/*
 * The host's: where in its memory the loader it offers is, a boot image, the
 * low 32 bits.
 */
#define ACCELERATOR_RINGS_LOADER_ADDRESS_LOW 0x044U

/* The host's: the high 32 bits of where it is. */
#define ACCELERATOR_RINGS_LOADER_ADDRESS_HIGH 0x048U

/*
 * The host's: how many bytes the loader is, its header among them. Writing it
 * is the offer, so the address goes first. It clears `LOADER_RESULT`, and is
 * dropped unless `BOOT_STAGE` is `ROM`.
 */
#define ACCELERATOR_RINGS_LOADER_LENGTH 0x04CU

/*
 * The card's: what its ROM made of the loader. Until it is written the
 * loader's bytes have to stay where they are. After a refusal the ROM waits
 * for another offer.
 */
#define ACCELERATOR_RINGS_LOADER_RESULT              0x050U
/* The card has not said. */
#define ACCELERATOR_RINGS_LOADER_RESULT_NONE         0U
/* The card has the image, and it is whole. */
#define ACCELERATOR_RINGS_LOADER_RESULT_ACCEPTED     1U
/* What is there does not start as a boot image does. */
#define ACCELERATOR_RINGS_LOADER_RESULT_NOT_AN_IMAGE 2U
/* It is for a CPU whose registers are of another width. */
#define ACCELERATOR_RINGS_LOADER_RESULT_WRONG_WIDTH  3U
/* Its bytes do not come to the CRC in its header. */
#define ACCELERATOR_RINGS_LOADER_RESULT_BAD_CRC      4U
/* The card has no room for it where it is to go. */
#define ACCELERATOR_RINGS_LOADER_RESULT_TOO_BIG      5U
/* Its header says it has more bytes than the host has of it. */
#define ACCELERATOR_RINGS_LOADER_RESULT_CUT_SHORT    6U
/* The host's memory could not be read where the host said it was. */
#define ACCELERATOR_RINGS_LOADER_RESULT_HOST_MEMORY  7U
/* The host said it has no such image. */
#define ACCELERATOR_RINGS_LOADER_RESULT_MISSING      8U

/*
 * The card's: what its loader asks of the host. Writing it asks, so the
 * registers it is about go first, and clears `IMAGE_ANSWER`. One thing at a
 * time: the card waits for the answer, which puts this back to `NOTHING`.
 */
#define ACCELERATOR_RINGS_IMAGE_ASK         0x054U
/* Nothing, or the host has answered. */
#define ACCELERATOR_RINGS_IMAGE_ASK_NOTHING 0U
/* Where are `IMAGE_LENGTH` bytes of the image, from `IMAGE_OFFSET`? */
#define ACCELERATOR_RINGS_IMAGE_ASK_READ    1U
/* Nothing more of this image: `IMAGE_RESULT` says what became of it. */
#define ACCELERATOR_RINGS_IMAGE_ASK_END     2U
/* No more images: the host can let go of them all. */
#define ACCELERATOR_RINGS_IMAGE_ASK_DONE    3U

/* The card's: which image it asks about, by number. */
#define ACCELERATOR_RINGS_IMAGE_NUMBER          0x058U
/* The card's firmware. The only one yet. */
#define ACCELERATOR_RINGS_IMAGE_NUMBER_FIRMWARE 1U

/*
 * The card's: the first byte a `READ` is for, counted from the image's start.
 */
#define ACCELERATOR_RINGS_IMAGE_OFFSET 0x05CU

/* The card's: how many bytes a `READ` is for. */
#define ACCELERATOR_RINGS_IMAGE_LENGTH 0x060U

/* The card's: what became of the image an `END` is about. */
#define ACCELERATOR_RINGS_IMAGE_RESULT              0x064U
/* The card has not said. */
#define ACCELERATOR_RINGS_IMAGE_RESULT_NONE         0U
/* The card has the image, and it is whole. */
#define ACCELERATOR_RINGS_IMAGE_RESULT_ACCEPTED     1U
/* What is there does not start as a boot image does. */
#define ACCELERATOR_RINGS_IMAGE_RESULT_NOT_AN_IMAGE 2U
/* It is for a CPU whose registers are of another width. */
#define ACCELERATOR_RINGS_IMAGE_RESULT_WRONG_WIDTH  3U
/* Its bytes do not come to the CRC in its header. */
#define ACCELERATOR_RINGS_IMAGE_RESULT_BAD_CRC      4U
/* The card has no room for it where it is to go. */
#define ACCELERATOR_RINGS_IMAGE_RESULT_TOO_BIG      5U
/* Its header says it has more bytes than the host has of it. */
#define ACCELERATOR_RINGS_IMAGE_RESULT_CUT_SHORT    6U
/* The host's memory could not be read where the host said it was. */
#define ACCELERATOR_RINGS_IMAGE_RESULT_HOST_MEMORY  7U
/* The host said it has no such image. */
#define ACCELERATOR_RINGS_IMAGE_RESULT_MISSING      8U

/*
 * The host's: where in its memory the bytes a `READ` asked for are, the low
 * 32 bits.
 */
#define ACCELERATOR_RINGS_IMAGE_ADDRESS_LOW 0x068U

/* The host's: the high 32 bits of where they are. */
#define ACCELERATOR_RINGS_IMAGE_ADDRESS_HIGH 0x06CU

/*
 * The host's: its answer to `IMAGE_ASK`. Writing it answers, so the address
 * goes first. It is dropped if the card has asked nothing, and so is `NONE`,
 * which answers nothing.
 */
#define ACCELERATOR_RINGS_IMAGE_ANSWER               0x070U
/* The host has not answered. */
#define ACCELERATOR_RINGS_IMAGE_ANSWER_NONE          0U
/*
 * For a `READ`, the bytes are at `IMAGE_ADDRESS_LOW` and `HIGH`, and stay
 * there until the card asks something else. For the others, the host has seen
 * it.
 */
#define ACCELERATOR_RINGS_IMAGE_ANSWER_OK            1U
/* The host has no image of that number. */
#define ACCELERATOR_RINGS_IMAGE_ANSWER_NO_SUCH_IMAGE 2U
/* It has the image, and the image does not have all of those bytes. */
#define ACCELERATOR_RINGS_IMAGE_ANSWER_NOT_IN_IMAGE  3U

/*
 * The host's: where in its memory the card is to write its boot log, the text
 * its ROM and its loader say, the low 32 bits. Set it, and `BOOT_LOG_SIZE`,
 * before offering a loader.
 */
#define ACCELERATOR_RINGS_BOOT_LOG_ADDRESS_LOW 0x074U

/* The host's: the high 32 bits of where it is. */
#define ACCELERATOR_RINGS_BOOT_LOG_ADDRESS_HIGH 0x078U

/*
 * The host's: how many bytes of text there is room for there. Text past them
 * is not written. Zero for a host that wants none.
 */
#define ACCELERATOR_RINGS_BOOT_LOG_SIZE 0x07CU

/*
 * The card's: how many bytes of text it has written there, from the start.
 * Its ROM and then its loader each add to the end, and write this once the
 * bytes are there.
 */
#define ACCELERATOR_RINGS_BOOT_LOG_LENGTH 0x080U

/*
 * What the card has done in its boot that the host has not acknowledged yet.
 * Write the ones back first, and then read what they are about: the card goes
 * on meanwhile.
 */
#define ACCELERATOR_RINGS_BOOT_STATUS               0x084U
/* The card has got to another stage: read `BOOT_STAGE`. */
#define ACCELERATOR_RINGS_BOOT_STATUS_STAGE         (1U << 0U)
/* Its ROM has accepted or refused the loader: read `LOADER_RESULT`. */
#define ACCELERATOR_RINGS_BOOT_STATUS_LOADER_RESULT (1U << 1U)
/* Its loader has asked for something: read `IMAGE_ASK`. */
#define ACCELERATOR_RINGS_BOOT_STATUS_IMAGE_ASK     (1U << 2U)
/* It has written more of its boot log: read `BOOT_LOG_LENGTH`. */
#define ACCELERATOR_RINGS_BOOT_STATUS_LOG           (1U << 3U)

/*
 * Which bits of `BOOT_STATUS` interrupt the host, on vector 0, while they are
 * set. None at power-on, or after a reset of the card.
 */
#define ACCELERATOR_RINGS_BOOT_INTERRUPT_ENABLE               0x088U
#define ACCELERATOR_RINGS_BOOT_INTERRUPT_ENABLE_STAGE         (1U << 0U)
#define ACCELERATOR_RINGS_BOOT_INTERRUPT_ENABLE_LOADER_RESULT (1U << 1U)
#define ACCELERATOR_RINGS_BOOT_INTERRUPT_ENABLE_IMAGE_ASK     (1U << 2U)
#define ACCELERATOR_RINGS_BOOT_INTERRUPT_ENABLE_LOG           (1U << 3U)

/* What the host asks of the event ring. */
#define ACCELERATOR_RINGS_EVENT_CONTROL           0x08CU
/*
 * The host has set the event ring up and wants the card to write a record in
 * it of each error. Setting it puts the ring's head and tail at 0. It is
 * dropped, and reads back as 0, unless the card's own `STATUS.READY` is set
 * and `EVENT_STATUS.RELEASING` is clear. Disabling the card clears it.
 */
#define ACCELERATOR_RINGS_EVENT_CONTROL_ENABLE    (1U << 0U)
/*
 * There are 64 KiB in the host's memory right after the ring's last slot, and
 * they are the card's, for a crash dump. Write a one to give them, as the
 * ring is enabled or later, and again once a dump has been taken out: the
 * card clears it as it writes the record of an error that has a dump there.
 * Write `ENABLE`'s one with it, since a zero there disables the ring. It is
 * dropped while the ring is not enabled. Writing a zero here leaves it as it
 * is, since the card may be writing there: to take the room back, disable the
 * ring, which clears it, and wait until `EVENT_STATUS.RELEASING` is clear.
 */
#define ACCELERATOR_RINGS_EVENT_CONTROL_DUMP_ROOM (1U << 1U)

/* What the card says of the event ring. */
#define ACCELERATOR_RINGS_EVENT_STATUS           0x090U
/*
 * The card's firmware has seen the host enable the ring and writes records in
 * it.
 */
#define ACCELERATOR_RINGS_EVENT_STATUS_READY     (1U << 0U)
/*
 * The host has disabled the ring, and the firmware has not let go of it yet.
 * Until this is clear the card may still write to the ring, so its memory has
 * to stay where it is, and the ring cannot be enabled again.
 */
#define ACCELERATOR_RINGS_EVENT_STATUS_RELEASING (1U << 1U)

/*
 * The host's: where in its memory the event ring is, the low 32 bits. Set it
 * before `EVENT_CONTROL.ENABLE`.
 */
#define ACCELERATOR_RINGS_EVENT_BASE_LOW 0x094U

/* The host's: the high 32 bits of where it is. */
#define ACCELERATOR_RINGS_EVENT_BASE_HIGH 0x098U

/*
 * The host's: how many records of 32 bytes the ring has room for, one of them
 * always empty. Set it before `EVENT_CONTROL.ENABLE`.
 */
#define ACCELERATOR_RINGS_EVENT_SLOTS 0x09CU

/*
 * The host's: the slot of the next record it will read. Writing it gives the
 * slots before it back to the card, and acknowledges the interrupt. After
 * writing it, read `EVENT_TAIL` and `FATAL` again: what the card said while
 * the head lagged behind raises no interrupt of its own.
 */
#define ACCELERATOR_RINGS_EVENT_HEAD 0x0A0U

/*
 * The card's: the slot after the last record it has written. When it moves on
 * from the head, the ring was empty and is not, the card interrupts on
 * `EVENT_VECTOR`. It moves once more on a card that has died, for the record
 * of what it died of.
 */
#define ACCELERATOR_RINGS_EVENT_TAIL 0x0A4U

/*
 * How many errors since the card was powered on or reset have no record,
 * because the ring was full or was not enabled. They are counted in `ERRORS`
 * as any other is, and their numbers are missing from the records' sequence.
 * A watchdog's bite is one of them.
 */
#define ACCELERATOR_RINGS_EVENTS_LOST 0x0A8U

/*
 * How many errors the card has had since it was powered on or reset, of every
 * source and severity: the number of the last one, as its record has it. One
 * read tells a host that polls whether there is anything new.
 */
#define ACCELERATOR_RINGS_ERROR_SEQUENCE 0x0ACU

/*
 * Whether the card has had an error it cannot go on from, and where it arose.
 * The frontend says so by itself, whatever has become of the firmware: until
 * the host resets the card, its `READY` and every channel's read 0, nothing
 * can be enabled, and nothing its CPU writes about a ring or its boot is
 * heard.
 */
#define ACCELERATOR_RINGS_FATAL          0x0B0U
/* Nowhere: there is no error. */
#define ACCELERATOR_RINGS_FATAL_NONE     0U
/* The card's memory. */
#define ACCELERATOR_RINGS_FATAL_MEMORY   1U
/* The card's scale-up link. */
#define ACCELERATOR_RINGS_FATAL_LINK     2U
/* The card's tensor engine. */
#define ACCELERATOR_RINGS_FATAL_ENGINE   3U
/* The firmware itself. */
#define ACCELERATOR_RINGS_FATAL_FIRMWARE 4U
/*
 * One of the card's sensors: what it measures is past a limit, or it does not
 * answer.
 */
#define ACCELERATOR_RINGS_FATAL_SENSOR   5U

/*
 * Where the error that `FATAL` is about was: an address in the card's memory
 * for `MEMORY`, or for `FIRMWARE` a number of the firmware's own, or 0 if the
 * watchdog bit. Zero while `FATAL` is.
 */
#define ACCELERATOR_RINGS_FATAL_WHERE 0x0B4U

/*
 * Which vector the card interrupts on for its events: the ring is no longer
 * empty, or `FATAL` is no longer `NONE`. It is the card's last, after its
 * channels' and its forwarder's, if it has one. A fatal error interrupts
 * whether or not the ring is enabled.
 */
#define ACCELERATOR_RINGS_EVENT_VECTOR 0x0B8U

/*
 * Where the card's telemetry page is, in bytes from the start of this BAR:
 * its registers are regs/accelerator_telemetry.rdl's. Zero for a card that
 * has none.
 */
#define ACCELERATOR_RINGS_TELEMETRY 0x0BCU

/*
 * How many errors the card has had since it was powered on or reset, counted
 * by the frontend: a block for each source, `MEMORY` first, then `LINK`,
 * `ENGINE` and `FIRMWARE`, in the order of their numbers. `SENSOR`'s are in
 * the telemetry page, in `SENSOR_ERRORS`. Disabling the card leaves them as
 * they are.
 */
#define ACCELERATOR_RINGS_ERRORS        0x0C0U
#define ACCELERATOR_RINGS_ERRORS_STRIDE 0x010U
#define ACCELERATOR_RINGS_ERRORS_COUNT  4U

/* How many the card corrected. */
#define ACCELERATOR_RINGS_ERRORS_CORRECTED 0x000U

/* How many it could not correct, and went on from. */
#define ACCELERATOR_RINGS_ERRORS_CONTAINED 0x004U

/* How many it could not go on from, which is 0 or 1. */
#define ACCELERATOR_RINGS_ERRORS_FATAL 0x008U

/*
 * The data channels' registers: channel n's are at n times `0x100`, so the
 * first here is channel 1's. Each register is at the offset the control
 * channel has its own at. A card has the first `STATUS.CHANNELS` of them, and
 * an access to the others is refused.
 */
#define ACCELERATOR_RINGS_CHANNEL        0x100U
#define ACCELERATOR_RINGS_CHANNEL_STRIDE 0x100U
#define ACCELERATOR_RINGS_CHANNEL_COUNT  15U

/* What the host asks of the channel. */
#define ACCELERATOR_RINGS_CHANNEL_CONTROL        0x000U
/*
 * The host has set the channel's rings up and wants the card to take requests
 * from it. Setting it puts both rings' heads and tails at 0. It is dropped,
 * and reads back as 0, unless the card's own `STATUS.READY` is set and the
 * channel's `RELEASING` is clear. Clearing it closes the channel: its runs
 * are stopped, its programs are unloaded, and nothing more is answered on it.
 */
#define ACCELERATOR_RINGS_CHANNEL_CONTROL_ENABLE (1U << 0U)

/* What the card says of the channel. */
#define ACCELERATOR_RINGS_CHANNEL_STATUS           0x004U
/*
 * The card's firmware has seen the host enable the channel and takes requests
 * from it.
 */
#define ACCELERATOR_RINGS_CHANNEL_STATUS_READY     (1U << 0U)
/*
 * The host has disabled the channel, and the card's firmware has not let go
 * of what the channel held yet. Until this is clear the card may still read
 * and write the rings and the buffers, so their memory has to stay where it
 * is, and the channel cannot be enabled again.
 */
#define ACCELERATOR_RINGS_CHANNEL_STATUS_RELEASING (1U << 1U)

/*
 * Where the channel's request ring is in the host's memory, the low 32 bits.
 * Set it before `ENABLE`.
 */
#define ACCELERATOR_RINGS_CHANNEL_REQUEST_BASE_LOW 0x008U

/* The high 32 bits of where it is. */
#define ACCELERATOR_RINGS_CHANNEL_REQUEST_BASE_HIGH 0x00CU

/*
 * How many requests of 64 bytes the ring has room for, one of them always
 * empty. Set it before `ENABLE`.
 */
#define ACCELERATOR_RINGS_CHANNEL_REQUEST_SLOTS 0x010U

/* The card's: the slot of the next request it will take. */
#define ACCELERATOR_RINGS_CHANNEL_REQUEST_HEAD 0x014U

/*
 * The host's: the slot after the last request it has put in the ring. Writing
 * it is the channel's doorbell.
 */
#define ACCELERATOR_RINGS_CHANNEL_REQUEST_TAIL 0x018U

/*
 * Where the channel's response ring is in the host's memory, the low 32 bits.
 * Set it before `ENABLE`.
 */
#define ACCELERATOR_RINGS_CHANNEL_RESPONSE_BASE_LOW 0x01CU

/* The high 32 bits of where it is. */
#define ACCELERATOR_RINGS_CHANNEL_RESPONSE_BASE_HIGH 0x020U

/*
 * How many responses of 32 bytes the ring has room for, one of them always
 * empty. Set it before `ENABLE`.
 */
#define ACCELERATOR_RINGS_CHANNEL_RESPONSE_SLOTS 0x024U

/*
 * The host's: the slot of the next response it will read. Writing it gives
 * the slots before it back to the card, and acknowledges the channel's
 * interrupt and no other channel's. After writing it, read `RESPONSE_TAIL`
 * again, as on the control channel.
 */
#define ACCELERATOR_RINGS_CHANNEL_RESPONSE_HEAD 0x028U

/*
 * The card's: the slot after the last response it has written. When it moves
 * on from the head, the ring was empty and is not, the card interrupts on the
 * channel's own vector: vector n for channel n.
 */
#define ACCELERATOR_RINGS_CHANNEL_RESPONSE_TAIL 0x02CU

/*
 * Stops the channel's runs, as the control channel's `ABORT` stops its own:
 * every `EXECUTE` sent on this channel whose `ID` is this one, or one sent
 * before it, and that the card has not yet answered. IDs are each channel's
 * own, so no other channel's run is stopped. Enabling the channel sets it to
 * zero, which stops nothing.
 */
#define ACCELERATOR_RINGS_CHANNEL_ABORT 0x034U

#endif /* SOCPUPPET_REGS_ACCELERATOR_RINGS_H_ */
