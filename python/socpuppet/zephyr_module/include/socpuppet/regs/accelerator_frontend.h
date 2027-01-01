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
#define ACCELERATOR_FRONTEND_SIZE 0x1000U

/* What the firmware says of itself. */
#define ACCELERATOR_FRONTEND_CONTROL               0x000U
/*
 * The firmware takes requests. The host sees it as `READY` while it has the
 * card enabled; disabling the card clears it.
 */
#define ACCELERATOR_FRONTEND_CONTROL_READY         (1U << 0U)
/*
 * The card reports its errors, as the board made it: it has the registers
 * that are about errors and events. On a card that does not, an access to one
 * of those is refused.
 */
#define ACCELERATOR_FRONTEND_CONTROL_ERRORS        (1U << 8U)
/*
 * The card has sensors, as the board made it, and a telemetry page for what
 * they say: its registers, regs/accelerator_telemetry.rdl's, come straight
 * after this block. On a card that has not, an access there is refused.
 */
#define ACCELERATOR_FRONTEND_CONTROL_TELEMETRY     (1U << 9U)
/*
 * How many tensor engines the card has, as the board made it: the same from
 * power-on, and through a reset. 0 if the board does not say.
 */
#define ACCELERATOR_FRONTEND_CONTROL_ENGINES_MASK  0x001F0000U
#define ACCELERATOR_FRONTEND_CONTROL_ENGINES_SHIFT 16U

/* What the host has done. */
#define ACCELERATOR_FRONTEND_STATUS                0x004U
/* The host has enabled the card: its rings are set up, and empty. */
#define ACCELERATOR_FRONTEND_STATUS_ENABLED        (1U << 0U)
/*
 * The host has disabled the card, which is a reset. The firmware lets go of
 * everything it held for the host, on every channel, before it writes the one
 * back. Writing it clears `DISABLED` of every data channel too.
 */
#define ACCELERATOR_FRONTEND_STATUS_DISABLED       (1U << 1U)
/* The host has rung the doorbell: it wrote the request ring's tail. */
#define ACCELERATOR_FRONTEND_STATUS_DOORBELL       (1U << 2U)
/*
 * The host has read responses: it wrote the response ring's head, which gives
 * slots back to a ring that may have been full.
 */
#define ACCELERATOR_FRONTEND_STATUS_RESPONSES_READ (1U << 3U)
/* The host has offered the card's ROM a loader: it wrote `LOADER_LENGTH`. */
#define ACCELERATOR_FRONTEND_STATUS_LOADER_OFFERED (1U << 4U)
/* The host has answered the card's loader: read `IMAGE_ANSWER`. */
#define ACCELERATOR_FRONTEND_STATUS_IMAGE_ANSWERED (1U << 5U)
/*
 * The host has asked for a warning limit: it wrote the `WARNING_ASKED` of a
 * sensor in the telemetry page. Write the one back first, and then read what
 * every sensor's is.
 */
#define ACCELERATOR_FRONTEND_STATUS_WARNING_ASKED  (1U << 6U)

/* Which bits of `STATUS` raise `cpu_irq` while they are set. */
#define ACCELERATOR_FRONTEND_INTERRUPT_ENABLE                0x008U
#define ACCELERATOR_FRONTEND_INTERRUPT_ENABLE_ENABLED        (1U << 0U)
#define ACCELERATOR_FRONTEND_INTERRUPT_ENABLE_DISABLED       (1U << 1U)
#define ACCELERATOR_FRONTEND_INTERRUPT_ENABLE_DOORBELL       (1U << 2U)
#define ACCELERATOR_FRONTEND_INTERRUPT_ENABLE_RESPONSES_READ (1U << 3U)
#define ACCELERATOR_FRONTEND_INTERRUPT_ENABLE_LOADER_OFFERED (1U << 4U)
#define ACCELERATOR_FRONTEND_INTERRUPT_ENABLE_IMAGE_ANSWERED (1U << 5U)
#define ACCELERATOR_FRONTEND_INTERRUPT_ENABLE_WARNING_ASKED  (1U << 6U)

/* Where the host's request ring is, the low 32 bits. */
#define ACCELERATOR_FRONTEND_REQUEST_BASE_LOW 0x00CU

/* The high 32 bits of where it is. */
#define ACCELERATOR_FRONTEND_REQUEST_BASE_HIGH 0x010U

/* How many requests of 64 bytes it has room for. */
#define ACCELERATOR_FRONTEND_REQUEST_SLOTS 0x014U

/*
 * The slot of the next request the firmware will take. It writes the slot
 * after a request once it has dealt with it, which the host sees.
 */
#define ACCELERATOR_FRONTEND_REQUEST_HEAD 0x018U

/* The host's: the slot after the last request it has put in the ring. */
#define ACCELERATOR_FRONTEND_REQUEST_TAIL 0x01CU

/* Where the host's response ring is, the low 32 bits. */
#define ACCELERATOR_FRONTEND_RESPONSE_BASE_LOW 0x020U

/* The high 32 bits of where it is. */
#define ACCELERATOR_FRONTEND_RESPONSE_BASE_HIGH 0x024U

/* How many responses of 32 bytes it has room for. */
#define ACCELERATOR_FRONTEND_RESPONSE_SLOTS 0x028U

/* The host's: the slot of the next response it will read. */
#define ACCELERATOR_FRONTEND_RESPONSE_HEAD 0x02CU

/*
 * The slot after the last response the firmware has written into the ring.
 * Writing it hands the responses before it to the host, and interrupts the
 * host if the ring was empty.
 */
#define ACCELERATOR_FRONTEND_RESPONSE_TAIL 0x030U

/*
 * The card's serial number, which no other card on the host shares. The host
 * reads it in the card's identity.
 */
#define ACCELERATOR_FRONTEND_SERIAL_NUMBER 0x034U

/*
 * How many bytes of memory the card has, from where its devicetree says its
 * memory starts.
 */
#define ACCELERATOR_FRONTEND_MEMORY_SIZE 0x038U

/*
 * The host's `ABORT`: the ID of the last of the `EXECUTE`s the host wants
 * stopped. Zero until the host writes it, and again whenever the host enables
 * the card.
 */
#define ACCELERATOR_FRONTEND_ABORT 0x03CU

/* The card's: how far it has got in its boot. */
#define ACCELERATOR_FRONTEND_BOOT_STAGE              0x040U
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

/*
 * The host's: where in its memory the loader it offers is, a boot image, the
 * low 32 bits.
 */
#define ACCELERATOR_FRONTEND_LOADER_ADDRESS_LOW 0x044U

/* The host's: the high 32 bits of where it is. */
#define ACCELERATOR_FRONTEND_LOADER_ADDRESS_HIGH 0x048U

/*
 * The host's: how many bytes the loader is, its header among them. Writing it
 * is the offer, so the address goes first. It clears `LOADER_RESULT`, and is
 * dropped unless `BOOT_STAGE` is `ROM`.
 */
#define ACCELERATOR_FRONTEND_LOADER_LENGTH 0x04CU

/*
 * The card's: what its ROM made of the loader. Until it is written the
 * loader's bytes have to stay where they are. After a refusal the ROM waits
 * for another offer.
 */
#define ACCELERATOR_FRONTEND_LOADER_RESULT              0x050U
/* The card has not said. */
#define ACCELERATOR_FRONTEND_LOADER_RESULT_NONE         0U
/* The card has the image, and it is whole. */
#define ACCELERATOR_FRONTEND_LOADER_RESULT_ACCEPTED     1U
/* What is there does not start as a boot image does. */
#define ACCELERATOR_FRONTEND_LOADER_RESULT_NOT_AN_IMAGE 2U
/* It is for a CPU whose registers are of another width. */
#define ACCELERATOR_FRONTEND_LOADER_RESULT_WRONG_WIDTH  3U
/* Its bytes do not come to the CRC in its header. */
#define ACCELERATOR_FRONTEND_LOADER_RESULT_BAD_CRC      4U
/* The card has no room for it where it is to go. */
#define ACCELERATOR_FRONTEND_LOADER_RESULT_TOO_BIG      5U
/* Its header says it has more bytes than the host has of it. */
#define ACCELERATOR_FRONTEND_LOADER_RESULT_CUT_SHORT    6U
/* The host's memory could not be read where the host said it was. */
#define ACCELERATOR_FRONTEND_LOADER_RESULT_HOST_MEMORY  7U
/* The host said it has no such image. */
#define ACCELERATOR_FRONTEND_LOADER_RESULT_MISSING      8U

/*
 * The card's: what its loader asks of the host. Writing it asks, so the
 * registers it is about go first, and clears `IMAGE_ANSWER`. One thing at a
 * time: the card waits for the answer, which puts this back to `NOTHING`.
 */
#define ACCELERATOR_FRONTEND_IMAGE_ASK         0x054U
/* Nothing, or the host has answered. */
#define ACCELERATOR_FRONTEND_IMAGE_ASK_NOTHING 0U
/* Where are `IMAGE_LENGTH` bytes of the image, from `IMAGE_OFFSET`? */
#define ACCELERATOR_FRONTEND_IMAGE_ASK_READ    1U
/* Nothing more of this image: `IMAGE_RESULT` says what became of it. */
#define ACCELERATOR_FRONTEND_IMAGE_ASK_END     2U
/* No more images: the host can let go of them all. */
#define ACCELERATOR_FRONTEND_IMAGE_ASK_DONE    3U

/* The card's: which image it asks about, by number. */
#define ACCELERATOR_FRONTEND_IMAGE_NUMBER          0x058U
/* The card's firmware. The only one yet. */
#define ACCELERATOR_FRONTEND_IMAGE_NUMBER_FIRMWARE 1U

/*
 * The card's: the first byte a `READ` is for, counted from the image's start.
 */
#define ACCELERATOR_FRONTEND_IMAGE_OFFSET 0x05CU

/* The card's: how many bytes a `READ` is for. */
#define ACCELERATOR_FRONTEND_IMAGE_LENGTH 0x060U

/* The card's: what became of the image an `END` is about. */
#define ACCELERATOR_FRONTEND_IMAGE_RESULT              0x064U
/* The card has not said. */
#define ACCELERATOR_FRONTEND_IMAGE_RESULT_NONE         0U
/* The card has the image, and it is whole. */
#define ACCELERATOR_FRONTEND_IMAGE_RESULT_ACCEPTED     1U
/* What is there does not start as a boot image does. */
#define ACCELERATOR_FRONTEND_IMAGE_RESULT_NOT_AN_IMAGE 2U
/* It is for a CPU whose registers are of another width. */
#define ACCELERATOR_FRONTEND_IMAGE_RESULT_WRONG_WIDTH  3U
/* Its bytes do not come to the CRC in its header. */
#define ACCELERATOR_FRONTEND_IMAGE_RESULT_BAD_CRC      4U
/* The card has no room for it where it is to go. */
#define ACCELERATOR_FRONTEND_IMAGE_RESULT_TOO_BIG      5U
/* Its header says it has more bytes than the host has of it. */
#define ACCELERATOR_FRONTEND_IMAGE_RESULT_CUT_SHORT    6U
/* The host's memory could not be read where the host said it was. */
#define ACCELERATOR_FRONTEND_IMAGE_RESULT_HOST_MEMORY  7U
/* The host said it has no such image. */
#define ACCELERATOR_FRONTEND_IMAGE_RESULT_MISSING      8U

/*
 * The host's: where in its memory the bytes a `READ` asked for are, the low
 * 32 bits.
 */
#define ACCELERATOR_FRONTEND_IMAGE_ADDRESS_LOW 0x068U

/* The host's: the high 32 bits of where they are. */
#define ACCELERATOR_FRONTEND_IMAGE_ADDRESS_HIGH 0x06CU

/*
 * The host's: its answer to `IMAGE_ASK`. Writing it answers, so the address
 * goes first. It is dropped if the card has asked nothing, and so is `NONE`,
 * which answers nothing.
 */
#define ACCELERATOR_FRONTEND_IMAGE_ANSWER               0x070U
/* The host has not answered. */
#define ACCELERATOR_FRONTEND_IMAGE_ANSWER_NONE          0U
/*
 * For a `READ`, the bytes are at `IMAGE_ADDRESS_LOW` and `HIGH`, and stay
 * there until the card asks something else. For the others, the host has seen
 * it.
 */
#define ACCELERATOR_FRONTEND_IMAGE_ANSWER_OK            1U
/* The host has no image of that number. */
#define ACCELERATOR_FRONTEND_IMAGE_ANSWER_NO_SUCH_IMAGE 2U
/* It has the image, and the image does not have all of those bytes. */
#define ACCELERATOR_FRONTEND_IMAGE_ANSWER_NOT_IN_IMAGE  3U

/*
 * The host's: where in its memory the card is to write its boot log, the text
 * its ROM and its loader say, the low 32 bits. Set it, and `BOOT_LOG_SIZE`,
 * before offering a loader.
 */
#define ACCELERATOR_FRONTEND_BOOT_LOG_ADDRESS_LOW 0x074U

/* The host's: the high 32 bits of where it is. */
#define ACCELERATOR_FRONTEND_BOOT_LOG_ADDRESS_HIGH 0x078U

/*
 * The host's: how many bytes of text there is room for there. Text past them
 * is not written. Zero for a host that wants none.
 */
#define ACCELERATOR_FRONTEND_BOOT_LOG_SIZE 0x07CU

/*
 * The card's: how many bytes of text it has written there, from the start.
 * Its ROM and then its loader each add to the end, and write this once the
 * bytes are there.
 */
#define ACCELERATOR_FRONTEND_BOOT_LOG_LENGTH 0x080U

/*
 * How many data channels the card has beside its control channel, as the
 * board made it. 0 for a card with none. The host reads it as `CHANNELS` of
 * its `STATUS`.
 */
#define ACCELERATOR_FRONTEND_CHANNELS 0x084U

/*
 * Which channels are raising `cpu_irq`, bit n for channel n and bit 0 for the
 * control channel: each has a bit of its `STATUS` set that its
 * `INTERRUPT_ENABLE` enables. It is one read to find whose `STATUS` to look
 * at, and it clears as they are acknowledged there.
 */
#define ACCELERATOR_FRONTEND_INTERRUPTING             0x088U
#define ACCELERATOR_FRONTEND_INTERRUPTING_VALUE_MASK  0x0000FFFFU
#define ACCELERATOR_FRONTEND_INTERRUPTING_VALUE_SHIFT 0U
/* The event ring is: look at `EVENT_STATUS`. */
#define ACCELERATOR_FRONTEND_INTERRUPTING_EVENTS      (1U << 16U)

/* What the firmware says of the event ring. */
#define ACCELERATOR_FRONTEND_EVENT_CONTROL       0x08CU
/*
 * The firmware writes a record of each error in the ring. The host sees it as
 * `EVENT_STATUS.READY` while it has the ring enabled.
 */
#define ACCELERATOR_FRONTEND_EVENT_CONTROL_READY (1U << 0U)

/*
 * What the host has done to the event ring. The bits are where a channel's
 * `STATUS` has its own.
 */
#define ACCELERATOR_FRONTEND_EVENT_STATUS             0x090U
/* The host has enabled the ring: it is set up, and empty. */
#define ACCELERATOR_FRONTEND_EVENT_STATUS_ENABLED     (1U << 0U)
/*
 * The host has disabled the ring, which clears the other bits here. The
 * firmware lets go of it before it writes the one back. Writing the one back
 * to the card's own `DISABLED` clears this one too.
 */
#define ACCELERATOR_FRONTEND_EVENT_STATUS_DISABLED    (1U << 1U)
/* The host has read records: it wrote `EVENT_HEAD`. */
#define ACCELERATOR_FRONTEND_EVENT_STATUS_EVENTS_READ (1U << 3U)
/*
 * There is room in the host's memory for a crash dump, 64 KiB right after the
 * ring's last slot: the host's `EVENT_CONTROL.DUMP_ROOM`. It raises no
 * interrupt, and goes with the ring when the host disables it.
 */
#define ACCELERATOR_FRONTEND_EVENT_STATUS_DUMP_ROOM   (1U << 8U)

/*
 * The host's: where in its memory the event ring is, the low 32 bits. Set it
 * before `EVENT_CONTROL.ENABLE`.
 */
#define ACCELERATOR_FRONTEND_EVENT_BASE_LOW 0x094U

/* The host's: the high 32 bits of where it is. */
#define ACCELERATOR_FRONTEND_EVENT_BASE_HIGH 0x098U

/*
 * The host's: how many records of 32 bytes the ring has room for, one of them
 * always empty. Set it before `EVENT_CONTROL.ENABLE`.
 */
#define ACCELERATOR_FRONTEND_EVENT_SLOTS 0x09CU

/*
 * The host's: the slot of the next record it will read. Writing it gives the
 * slots before it back to the card, and acknowledges the interrupt. After
 * writing it, read `EVENT_TAIL` and `FATAL` again: what the card said while
 * the head lagged behind raises no interrupt of its own.
 */
#define ACCELERATOR_FRONTEND_EVENT_HEAD 0x0A0U

/*
 * The card's: where the host reads how far its records go, and who has the
 * room for a dump, in one write.
 */
#define ACCELERATOR_FRONTEND_EVENT_TAIL            0x0A4U
/*
 * The slot after the last record the firmware has written. When it moves on
 * from the head, the ring was empty and is not, the host is interrupted.
 */
#define ACCELERATOR_FRONTEND_EVENT_TAIL_SLOT_MASK  0x7FFFFFFFU
#define ACCELERATOR_FRONTEND_EVENT_TAIL_SLOT_SHIFT 0U
/*
 * The last of these records has a crash dump, and the room for one is the
 * host's again: `EVENT_STATUS.DUMP_ROOM` clears with this write. Reads as
 * zero.
 */
#define ACCELERATOR_FRONTEND_EVENT_TAIL_DUMP       (1U << 31U)

/*
 * How many errors since the card was powered on or reset have no record, as
 * the host reads it. What is written is added to it, so the firmware writes 1
 * for an error that the ring has no room for, or that comes while there is no
 * ring.
 */
#define ACCELERATOR_FRONTEND_EVENTS_LOST 0x0A8U

/*
 * How many errors the card has had since it was powered on or reset, of every
 * source and severity: the number of the last one, as its record has it. One
 * read tells a host that polls whether there is anything new.
 */
#define ACCELERATOR_FRONTEND_ERROR_SEQUENCE 0x0ACU

/*
 * Whether the card has had an error it cannot go on from, and where it arose.
 * The frontend says so by itself, whatever has become of the firmware: until
 * the host resets the card, its `READY` and every channel's read 0, nothing
 * can be enabled, and nothing its CPU writes about a ring or its boot is
 * heard.
 */
#define ACCELERATOR_FRONTEND_FATAL          0x0B0U
/* Nowhere: there is no error. */
#define ACCELERATOR_FRONTEND_FATAL_NONE     0U
/* The card's memory. */
#define ACCELERATOR_FRONTEND_FATAL_MEMORY   1U
/* The card's scale-up link. */
#define ACCELERATOR_FRONTEND_FATAL_LINK     2U
/* The card's tensor engine. */
#define ACCELERATOR_FRONTEND_FATAL_ENGINE   3U
/* The firmware itself. */
#define ACCELERATOR_FRONTEND_FATAL_FIRMWARE 4U
/*
 * One of the card's sensors: what it measures is past a limit, or it does not
 * answer.
 */
#define ACCELERATOR_FRONTEND_FATAL_SENSOR   5U

/*
 * Where the error that `REPORT` is about to report was. The host reads it, as
 * `FATAL_WHERE`, if that one is `FATAL`, and after that it stays as it is.
 */
#define ACCELERATOR_FRONTEND_ERROR_WHERE 0x0B4U

/* Which bits of `EVENT_STATUS` raise `cpu_irq` while they are set. */
#define ACCELERATOR_FRONTEND_EVENT_INTERRUPT_ENABLE             0x0B8U
#define ACCELERATOR_FRONTEND_EVENT_INTERRUPT_ENABLE_ENABLED     (1U << 0U)
#define ACCELERATOR_FRONTEND_EVENT_INTERRUPT_ENABLE_DISABLED    (1U << 1U)
#define ACCELERATOR_FRONTEND_EVENT_INTERRUPT_ENABLE_EVENTS_READ (1U << 3U)

/*
 * Reports an error: the frontend counts it in `ERRORS`, or in the telemetry
 * page if its source is `SENSOR`, and gives it its number, `ERROR_SEQUENCE`.
 * One that is `FATAL` puts the card in the state that `FATAL` says, and
 * nothing is counted after it: of what the firmware writes then, only the
 * record of this error is heard, which is one write of `EVENT_TAIL`, or of
 * `EVENTS_LOST`. A source or a severity there is not is refused, and so is
 * `SENSOR` on a card with no telemetry page. Reads as zero.
 */
#define ACCELERATOR_FRONTEND_REPORT                    0x0BCU
/* Where it arose. */
#define ACCELERATOR_FRONTEND_REPORT_SOURCE_MASK        0x000000FFU
#define ACCELERATOR_FRONTEND_REPORT_SOURCE_SHIFT       0U
/* Nowhere: there is no error. */
#define ACCELERATOR_FRONTEND_REPORT_SOURCE_NONE        0U
/* The card's memory. */
#define ACCELERATOR_FRONTEND_REPORT_SOURCE_MEMORY      1U
/* The card's scale-up link. */
#define ACCELERATOR_FRONTEND_REPORT_SOURCE_LINK        2U
/* The card's tensor engine. */
#define ACCELERATOR_FRONTEND_REPORT_SOURCE_ENGINE      3U
/* The firmware itself. */
#define ACCELERATOR_FRONTEND_REPORT_SOURCE_FIRMWARE    4U
/*
 * One of the card's sensors: what it measures is past a limit, or it does not
 * answer.
 */
#define ACCELERATOR_FRONTEND_REPORT_SOURCE_SENSOR      5U
/* How bad it is. */
#define ACCELERATOR_FRONTEND_REPORT_SEVERITY_MASK      0x0000FF00U
#define ACCELERATOR_FRONTEND_REPORT_SEVERITY_SHIFT     8U
/* The card put it right and went on: nobody lost anything. */
#define ACCELERATOR_FRONTEND_REPORT_SEVERITY_CORRECTED 1U
/*
 * The card could not put it right and can go on: what it hit is lost, and
 * nothing else.
 */
#define ACCELERATOR_FRONTEND_REPORT_SEVERITY_CONTAINED 2U
/* The card cannot go on. Only the host's reset brings it back. */
#define ACCELERATOR_FRONTEND_REPORT_SEVERITY_FATAL     3U

/*
 * How many errors the card has had since it was powered on or reset, counted
 * by the frontend: a block for each source, `MEMORY` first, then `LINK`,
 * `ENGINE` and `FIRMWARE`, in the order of their numbers. `SENSOR`'s are in
 * the telemetry page, in `SENSOR_ERRORS`. Disabling the card leaves them as
 * they are.
 */
#define ACCELERATOR_FRONTEND_ERRORS        0x0C0U
#define ACCELERATOR_FRONTEND_ERRORS_STRIDE 0x010U
#define ACCELERATOR_FRONTEND_ERRORS_COUNT  4U

/* How many the card corrected. */
#define ACCELERATOR_FRONTEND_ERRORS_CORRECTED 0x000U

/* How many it could not correct, and went on from. */
#define ACCELERATOR_FRONTEND_ERRORS_CONTAINED 0x004U

/* How many it could not go on from, which is 0 or 1. */
#define ACCELERATOR_FRONTEND_ERRORS_FATAL 0x008U

/*
 * The data channels' registers: channel n's are at n times `0x100`, so the
 * first here is channel 1's. Each register is at the offset the control
 * channel has its own at. A card has the first `CHANNELS` of them, and an
 * access to the others is refused.
 */
#define ACCELERATOR_FRONTEND_CHANNEL        0x100U
#define ACCELERATOR_FRONTEND_CHANNEL_STRIDE 0x100U
#define ACCELERATOR_FRONTEND_CHANNEL_COUNT  15U

/* What the firmware says of the channel. */
#define ACCELERATOR_FRONTEND_CHANNEL_CONTROL       0x000U
/*
 * The firmware takes requests from the channel. The host sees it as the
 * channel's `READY` while it has the channel enabled.
 */
#define ACCELERATOR_FRONTEND_CHANNEL_CONTROL_READY (1U << 0U)

/* What the host has done to the channel. */
#define ACCELERATOR_FRONTEND_CHANNEL_STATUS                0x004U
/* The host has enabled the channel: its rings are set up, and empty. */
#define ACCELERATOR_FRONTEND_CHANNEL_STATUS_ENABLED        (1U << 0U)
/*
 * The host has disabled the channel, which clears the other bits here. The
 * firmware lets go of everything it held for the channel before it writes the
 * one back, and until then the host cannot enable the channel again.
 */
#define ACCELERATOR_FRONTEND_CHANNEL_STATUS_DISABLED       (1U << 1U)
/*
 * The host has rung the channel's doorbell: it wrote the request ring's tail.
 */
#define ACCELERATOR_FRONTEND_CHANNEL_STATUS_DOORBELL       (1U << 2U)
/*
 * The host has read responses of the channel's: it wrote the response ring's
 * head.
 */
#define ACCELERATOR_FRONTEND_CHANNEL_STATUS_RESPONSES_READ (1U << 3U)

/* Which bits of the channel's `STATUS` raise `cpu_irq` while they are set. */
#define ACCELERATOR_FRONTEND_CHANNEL_INTERRUPT_ENABLE                0x008U
#define ACCELERATOR_FRONTEND_CHANNEL_INTERRUPT_ENABLE_ENABLED        (1U << 0U)
#define ACCELERATOR_FRONTEND_CHANNEL_INTERRUPT_ENABLE_DISABLED       (1U << 1U)
#define ACCELERATOR_FRONTEND_CHANNEL_INTERRUPT_ENABLE_DOORBELL       (1U << 2U)
#define ACCELERATOR_FRONTEND_CHANNEL_INTERRUPT_ENABLE_RESPONSES_READ (1U << 3U)

/*
 * Where the channel's request ring is in the host's memory, the low 32 bits.
 */
#define ACCELERATOR_FRONTEND_CHANNEL_REQUEST_BASE_LOW 0x00CU

/* The high 32 bits of where it is. */
#define ACCELERATOR_FRONTEND_CHANNEL_REQUEST_BASE_HIGH 0x010U

/* How many requests of 64 bytes it has room for. */
#define ACCELERATOR_FRONTEND_CHANNEL_REQUEST_SLOTS 0x014U

/*
 * The slot of the next request the firmware will take. It writes the slot
 * after a request once it has dealt with it, which the host sees.
 */
#define ACCELERATOR_FRONTEND_CHANNEL_REQUEST_HEAD 0x018U

/* The host's: the slot after the last request it has put in the ring. */
#define ACCELERATOR_FRONTEND_CHANNEL_REQUEST_TAIL 0x01CU

/*
 * Where the channel's response ring is in the host's memory, the low 32 bits.
 */
#define ACCELERATOR_FRONTEND_CHANNEL_RESPONSE_BASE_LOW 0x020U

/* The high 32 bits of where it is. */
#define ACCELERATOR_FRONTEND_CHANNEL_RESPONSE_BASE_HIGH 0x024U

/* How many responses of 32 bytes it has room for. */
#define ACCELERATOR_FRONTEND_CHANNEL_RESPONSE_SLOTS 0x028U

/* The host's: the slot of the next response it will read. */
#define ACCELERATOR_FRONTEND_CHANNEL_RESPONSE_HEAD 0x02CU

/*
 * The slot after the last response the firmware has written into the ring.
 * Writing it hands the responses before it to the host, and interrupts the
 * host on the channel's own vector if the ring was empty.
 */
#define ACCELERATOR_FRONTEND_CHANNEL_RESPONSE_TAIL 0x030U

/*
 * The host's `ABORT` of the channel: the ID of the last of the `EXECUTE`s on
 * it that the host wants stopped. Zero until the host writes it, and again
 * whenever the host enables the channel.
 */
#define ACCELERATOR_FRONTEND_CHANNEL_ABORT 0x03CU

#endif /* SOCPUPPET_REGS_ACCELERATOR_FRONTEND_H_ */
