"""Accelerator frontend: the registers.

The CPU's side of the card's frontend: what the host has done, where its rings
are, the heads and tails the firmware moves, how the card boots, and the
straps that say which card this is.

Generated from regs/accelerator_frontend.rdl by tools/regs.py. Do not edit:
change the register map and run `uv run python tools/lint.py --fix`.
"""

#: How many bytes of address space the block takes.
SIZE = 0x1000

#: What the firmware says of itself.
CONTROL = 0x000
#: The firmware takes requests. The host sees it as `READY` while it has the
#: card enabled; disabling the card clears it.
CONTROL_READY = 1 << 0
#: The card reports its errors, as the board made it: it has the registers
#: that are about errors and events. On a card that does not, an access to one
#: of those is refused.
CONTROL_ERRORS = 1 << 8
#: The card has sensors, as the board made it, and a telemetry page for what
#: they say: its registers, regs/accelerator_telemetry.rdl's, come straight
#: after this block. On a card that has not, an access there is refused.
CONTROL_TELEMETRY = 1 << 9
#: How many tensor engines the card has, as the board made it: the same from
#: power-on, and through a reset. 0 if the board does not say.
CONTROL_ENGINES_MASK = 0x001F0000
CONTROL_ENGINES_SHIFT = 16

#: What the host has done.
STATUS = 0x004
#: The host has enabled the card: its rings are set up, and empty.
STATUS_ENABLED = 1 << 0
#: The host has disabled the card, which is a reset. The firmware lets go of
#: everything it held for the host, on every channel, before it writes the one
#: back. Writing it clears `DISABLED` of every data channel too.
STATUS_DISABLED = 1 << 1
#: The host has rung the doorbell: it wrote the request ring's tail.
STATUS_DOORBELL = 1 << 2
#: The host has read responses: it wrote the response ring's head, which gives
#: slots back to a ring that may have been full.
STATUS_RESPONSES_READ = 1 << 3
#: The host has offered the card's ROM a loader: it wrote `LOADER_LENGTH`.
STATUS_LOADER_OFFERED = 1 << 4
#: The host has answered the card's loader: read `IMAGE_ANSWER`.
STATUS_IMAGE_ANSWERED = 1 << 5
#: The host has asked for a warning limit: it wrote the `WARNING_ASKED` of a
#: sensor in the telemetry page. Write the one back first, and then read what
#: every sensor's is.
STATUS_WARNING_ASKED = 1 << 6

#: Which bits of `STATUS` raise `cpu_irq` while they are set.
INTERRUPT_ENABLE = 0x008
INTERRUPT_ENABLE_ENABLED = 1 << 0
INTERRUPT_ENABLE_DISABLED = 1 << 1
INTERRUPT_ENABLE_DOORBELL = 1 << 2
INTERRUPT_ENABLE_RESPONSES_READ = 1 << 3
INTERRUPT_ENABLE_LOADER_OFFERED = 1 << 4
INTERRUPT_ENABLE_IMAGE_ANSWERED = 1 << 5
INTERRUPT_ENABLE_WARNING_ASKED = 1 << 6

#: Where the host's request ring is, the low 32 bits.
REQUEST_BASE_LOW = 0x00C

#: The high 32 bits of where it is.
REQUEST_BASE_HIGH = 0x010

#: How many requests of 64 bytes it has room for.
REQUEST_SLOTS = 0x014

#: The slot of the next request the firmware will take. It writes the slot
#: after a request once it has dealt with it, which the host sees.
REQUEST_HEAD = 0x018

#: The host's: the slot after the last request it has put in the ring.
REQUEST_TAIL = 0x01C

#: Where the host's response ring is, the low 32 bits.
RESPONSE_BASE_LOW = 0x020

#: The high 32 bits of where it is.
RESPONSE_BASE_HIGH = 0x024

#: How many responses of 32 bytes it has room for.
RESPONSE_SLOTS = 0x028

#: The host's: the slot of the next response it will read.
RESPONSE_HEAD = 0x02C

#: The slot after the last response the firmware has written into the ring.
#: Writing it hands the responses before it to the host, and interrupts the
#: host if the ring was empty.
RESPONSE_TAIL = 0x030

#: The card's serial number, which no other card on the host shares. The host
#: reads it in the card's identity.
SERIAL_NUMBER = 0x034

#: How many bytes of memory the card has, from where its devicetree says its
#: memory starts.
MEMORY_SIZE = 0x038

#: The host's `ABORT`: the ID of the last of the `EXECUTE`s the host wants
#: stopped. Zero until the host writes it, and again whenever the host enables
#: the card.
ABORT = 0x03C

#: The card's: how far it has got in its boot.
BOOT_STAGE = 0x040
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

#: The host's: where in its memory the loader it offers is, a boot image, the
#: low 32 bits.
LOADER_ADDRESS_LOW = 0x044

#: The host's: the high 32 bits of where it is.
LOADER_ADDRESS_HIGH = 0x048

#: The host's: how many bytes the loader is, its header among them. Writing it
#: is the offer, so the address goes first. It clears `LOADER_RESULT`, and is
#: dropped unless `BOOT_STAGE` is `ROM`.
LOADER_LENGTH = 0x04C

#: The card's: what its ROM made of the loader. Until it is written the
#: loader's bytes have to stay where they are. After a refusal the ROM waits
#: for another offer.
LOADER_RESULT = 0x050
#: The card has not said.
LOADER_RESULT_NONE = 0
#: The card has the image, and it is whole.
LOADER_RESULT_ACCEPTED = 1
#: What is there does not start as a boot image does.
LOADER_RESULT_NOT_AN_IMAGE = 2
#: It is for a CPU whose registers are of another width.
LOADER_RESULT_WRONG_WIDTH = 3
#: Its bytes do not come to the CRC in its header.
LOADER_RESULT_BAD_CRC = 4
#: The card has no room for it where it is to go.
LOADER_RESULT_TOO_BIG = 5
#: Its header says it has more bytes than the host has of it.
LOADER_RESULT_CUT_SHORT = 6
#: The host's memory could not be read where the host said it was.
LOADER_RESULT_HOST_MEMORY = 7
#: The host said it has no such image.
LOADER_RESULT_MISSING = 8

#: The card's: what its loader asks of the host. Writing it asks, so the
#: registers it is about go first, and clears `IMAGE_ANSWER`. One thing at a
#: time: the card waits for the answer, which puts this back to `NOTHING`.
IMAGE_ASK = 0x054
#: Nothing, or the host has answered.
IMAGE_ASK_NOTHING = 0
#: Where are `IMAGE_LENGTH` bytes of the image, from `IMAGE_OFFSET`?
IMAGE_ASK_READ = 1
#: Nothing more of this image: `IMAGE_RESULT` says what became of it.
IMAGE_ASK_END = 2
#: No more images: the host can let go of them all.
IMAGE_ASK_DONE = 3

#: The card's: which image it asks about, by number.
IMAGE_NUMBER = 0x058
#: The card's firmware. The only one yet.
IMAGE_NUMBER_FIRMWARE = 1

#: The card's: the first byte a `READ` is for, counted from the image's start.
IMAGE_OFFSET = 0x05C

#: The card's: how many bytes a `READ` is for.
IMAGE_LENGTH = 0x060

#: The card's: what became of the image an `END` is about.
IMAGE_RESULT = 0x064
#: The card has not said.
IMAGE_RESULT_NONE = 0
#: The card has the image, and it is whole.
IMAGE_RESULT_ACCEPTED = 1
#: What is there does not start as a boot image does.
IMAGE_RESULT_NOT_AN_IMAGE = 2
#: It is for a CPU whose registers are of another width.
IMAGE_RESULT_WRONG_WIDTH = 3
#: Its bytes do not come to the CRC in its header.
IMAGE_RESULT_BAD_CRC = 4
#: The card has no room for it where it is to go.
IMAGE_RESULT_TOO_BIG = 5
#: Its header says it has more bytes than the host has of it.
IMAGE_RESULT_CUT_SHORT = 6
#: The host's memory could not be read where the host said it was.
IMAGE_RESULT_HOST_MEMORY = 7
#: The host said it has no such image.
IMAGE_RESULT_MISSING = 8

#: The host's: where in its memory the bytes a `READ` asked for are, the low
#: 32 bits.
IMAGE_ADDRESS_LOW = 0x068

#: The host's: the high 32 bits of where they are.
IMAGE_ADDRESS_HIGH = 0x06C

#: The host's: its answer to `IMAGE_ASK`. Writing it answers, so the address
#: goes first. It is dropped if the card has asked nothing, and so is `NONE`,
#: which answers nothing.
IMAGE_ANSWER = 0x070
#: The host has not answered.
IMAGE_ANSWER_NONE = 0
#: For a `READ`, the bytes are at `IMAGE_ADDRESS_LOW` and `HIGH`, and stay
#: there until the card asks something else. For the others, the host has seen
#: it.
IMAGE_ANSWER_OK = 1
#: The host has no image of that number.
IMAGE_ANSWER_NO_SUCH_IMAGE = 2
#: It has the image, and the image does not have all of those bytes.
IMAGE_ANSWER_NOT_IN_IMAGE = 3

#: The host's: where in its memory the card is to write its boot log, the text
#: its ROM and its loader say, the low 32 bits. Set it, and `BOOT_LOG_SIZE`,
#: before offering a loader.
BOOT_LOG_ADDRESS_LOW = 0x074

#: The host's: the high 32 bits of where it is.
BOOT_LOG_ADDRESS_HIGH = 0x078

#: The host's: how many bytes of text there is room for there. Text past them
#: is not written. Zero for a host that wants none.
BOOT_LOG_SIZE = 0x07C

#: The card's: how many bytes of text it has written there, from the start.
#: Its ROM and then its loader each add to the end, and write this once the
#: bytes are there.
BOOT_LOG_LENGTH = 0x080

#: How many data channels the card has beside its control channel, as the
#: board made it. 0 for a card with none. The host reads it as `CHANNELS` of
#: its `STATUS`.
CHANNELS = 0x084

#: Which channels are raising `cpu_irq`, bit n for channel n and bit 0 for the
#: control channel: each has a bit of its `STATUS` set that its
#: `INTERRUPT_ENABLE` enables. It is one read to find whose `STATUS` to look
#: at, and it clears as they are acknowledged there.
INTERRUPTING = 0x088
INTERRUPTING_VALUE_MASK = 0x0000FFFF
INTERRUPTING_VALUE_SHIFT = 0
#: The event ring is: look at `EVENT_STATUS`.
INTERRUPTING_EVENTS = 1 << 16

#: What the firmware says of the event ring.
EVENT_CONTROL = 0x08C
#: The firmware writes a record of each error in the ring. The host sees it as
#: `EVENT_STATUS.READY` while it has the ring enabled.
EVENT_CONTROL_READY = 1 << 0

#: What the host has done to the event ring. The bits are where a channel's
#: `STATUS` has its own.
EVENT_STATUS = 0x090
#: The host has enabled the ring: it is set up, and empty.
EVENT_STATUS_ENABLED = 1 << 0
#: The host has disabled the ring, which clears the other bits here. The
#: firmware lets go of it before it writes the one back. Writing the one back
#: to the card's own `DISABLED` clears this one too.
EVENT_STATUS_DISABLED = 1 << 1
#: The host has read records: it wrote `EVENT_HEAD`.
EVENT_STATUS_EVENTS_READ = 1 << 3
#: There is room in the host's memory for a crash dump, 64 KiB right after the
#: ring's last slot: the host's `EVENT_CONTROL.DUMP_ROOM`. It raises no
#: interrupt, and goes with the ring when the host disables it.
EVENT_STATUS_DUMP_ROOM = 1 << 8

#: The host's: where in its memory the event ring is, the low 32 bits. Set it
#: before `EVENT_CONTROL.ENABLE`.
EVENT_BASE_LOW = 0x094

#: The host's: the high 32 bits of where it is.
EVENT_BASE_HIGH = 0x098

#: The host's: how many records of 32 bytes the ring has room for, one of them
#: always empty. Set it before `EVENT_CONTROL.ENABLE`.
EVENT_SLOTS = 0x09C

#: The host's: the slot of the next record it will read. Writing it gives the
#: slots before it back to the card, and acknowledges the interrupt. After
#: writing it, read `EVENT_TAIL` and `FATAL` again: what the card said while
#: the head lagged behind raises no interrupt of its own.
EVENT_HEAD = 0x0A0

#: The card's: where the host reads how far its records go, and who has the
#: room for a dump, in one write.
EVENT_TAIL = 0x0A4
#: The slot after the last record the firmware has written. When it moves on
#: from the head, the ring was empty and is not, the host is interrupted.
EVENT_TAIL_SLOT_MASK = 0x7FFFFFFF
EVENT_TAIL_SLOT_SHIFT = 0
#: The last of these records has a crash dump, and the room for one is the
#: host's again: `EVENT_STATUS.DUMP_ROOM` clears with this write. Reads as
#: zero.
EVENT_TAIL_DUMP = 1 << 31

#: How many errors since the card was powered on or reset have no record, as
#: the host reads it. What is written is added to it, so the firmware writes 1
#: for an error that the ring has no room for, or that comes while there is no
#: ring.
EVENTS_LOST = 0x0A8

#: How many errors the card has had since it was powered on or reset, of every
#: source and severity: the number of the last one, as its record has it. One
#: read tells a host that polls whether there is anything new.
ERROR_SEQUENCE = 0x0AC

#: Whether the card has had an error it cannot go on from, and where it arose.
#: The frontend says so by itself, whatever has become of the firmware: until
#: the host resets the card, its `READY` and every channel's read 0, nothing
#: can be enabled, and nothing its CPU writes about a ring or its boot is
#: heard.
FATAL = 0x0B0
#: Nowhere: there is no error.
FATAL_NONE = 0
#: The card's memory.
FATAL_MEMORY = 1
#: The card's scale-up link.
FATAL_LINK = 2
#: The card's tensor engine.
FATAL_ENGINE = 3
#: The firmware itself.
FATAL_FIRMWARE = 4
#: One of the card's sensors: what it measures is past a limit, or it does not
#: answer.
FATAL_SENSOR = 5

#: Where the error that `REPORT` is about to report was. The host reads it, as
#: `FATAL_WHERE`, if that one is `FATAL`, and after that it stays as it is.
ERROR_WHERE = 0x0B4

#: Which bits of `EVENT_STATUS` raise `cpu_irq` while they are set.
EVENT_INTERRUPT_ENABLE = 0x0B8
EVENT_INTERRUPT_ENABLE_ENABLED = 1 << 0
EVENT_INTERRUPT_ENABLE_DISABLED = 1 << 1
EVENT_INTERRUPT_ENABLE_EVENTS_READ = 1 << 3

#: Reports an error: the frontend counts it in `ERRORS`, or in the telemetry
#: page if its source is `SENSOR`, and gives it its number, `ERROR_SEQUENCE`.
#: One that is `FATAL` puts the card in the state that `FATAL` says, and
#: nothing is counted after it: of what the firmware writes then, only the
#: record of this error is heard, which is one write of `EVENT_TAIL`, or of
#: `EVENTS_LOST`. A source or a severity there is not is refused, and so is
#: `SENSOR` on a card with no telemetry page. Reads as zero.
REPORT = 0x0BC
#: Where it arose.
REPORT_SOURCE_MASK = 0x000000FF
REPORT_SOURCE_SHIFT = 0
#: Nowhere: there is no error.
REPORT_SOURCE_NONE = 0
#: The card's memory.
REPORT_SOURCE_MEMORY = 1
#: The card's scale-up link.
REPORT_SOURCE_LINK = 2
#: The card's tensor engine.
REPORT_SOURCE_ENGINE = 3
#: The firmware itself.
REPORT_SOURCE_FIRMWARE = 4
#: One of the card's sensors: what it measures is past a limit, or it does not
#: answer.
REPORT_SOURCE_SENSOR = 5
#: How bad it is.
REPORT_SEVERITY_MASK = 0x0000FF00
REPORT_SEVERITY_SHIFT = 8
#: The card put it right and went on: nobody lost anything.
REPORT_SEVERITY_CORRECTED = 1
#: The card could not put it right and can go on: what it hit is lost, and
#: nothing else.
REPORT_SEVERITY_CONTAINED = 2
#: The card cannot go on. Only the host's reset brings it back.
REPORT_SEVERITY_FATAL = 3

#: How many errors the card has had since it was powered on or reset, counted
#: by the frontend: a block for each source, `MEMORY` first, then `LINK`,
#: `ENGINE` and `FIRMWARE`, in the order of their numbers. `SENSOR`'s are in
#: the telemetry page, in `SENSOR_ERRORS`. Disabling the card leaves them as
#: they are.
ERRORS = 0x0C0
ERRORS_STRIDE = 0x010
ERRORS_COUNT = 4

#: How many the card corrected.
ERRORS_CORRECTED = 0x000

#: How many it could not correct, and went on from.
ERRORS_CONTAINED = 0x004

#: How many it could not go on from, which is 0 or 1.
ERRORS_FATAL = 0x008

#: The data channels' registers: channel n's are at n times `0x100`, so the
#: first here is channel 1's. Each register is at the offset the control
#: channel has its own at. A card has the first `CHANNELS` of them, and an
#: access to the others is refused.
CHANNEL = 0x100
CHANNEL_STRIDE = 0x100
CHANNEL_COUNT = 15

#: What the firmware says of the channel.
CHANNEL_CONTROL = 0x000
#: The firmware takes requests from the channel. The host sees it as the
#: channel's `READY` while it has the channel enabled.
CHANNEL_CONTROL_READY = 1 << 0

#: What the host has done to the channel.
CHANNEL_STATUS = 0x004
#: The host has enabled the channel: its rings are set up, and empty.
CHANNEL_STATUS_ENABLED = 1 << 0
#: The host has disabled the channel, which clears the other bits here. The
#: firmware lets go of everything it held for the channel before it writes the
#: one back, and until then the host cannot enable the channel again.
CHANNEL_STATUS_DISABLED = 1 << 1
#: The host has rung the channel's doorbell: it wrote the request ring's tail.
CHANNEL_STATUS_DOORBELL = 1 << 2
#: The host has read responses of the channel's: it wrote the response ring's
#: head.
CHANNEL_STATUS_RESPONSES_READ = 1 << 3

#: Which bits of the channel's `STATUS` raise `cpu_irq` while they are set.
CHANNEL_INTERRUPT_ENABLE = 0x008
CHANNEL_INTERRUPT_ENABLE_ENABLED = 1 << 0
CHANNEL_INTERRUPT_ENABLE_DISABLED = 1 << 1
CHANNEL_INTERRUPT_ENABLE_DOORBELL = 1 << 2
CHANNEL_INTERRUPT_ENABLE_RESPONSES_READ = 1 << 3

#: Where the channel's request ring is in the host's memory, the low 32 bits.
CHANNEL_REQUEST_BASE_LOW = 0x00C

#: The high 32 bits of where it is.
CHANNEL_REQUEST_BASE_HIGH = 0x010

#: How many requests of 64 bytes it has room for.
CHANNEL_REQUEST_SLOTS = 0x014

#: The slot of the next request the firmware will take. It writes the slot
#: after a request once it has dealt with it, which the host sees.
CHANNEL_REQUEST_HEAD = 0x018

#: The host's: the slot after the last request it has put in the ring.
CHANNEL_REQUEST_TAIL = 0x01C

#: Where the channel's response ring is in the host's memory, the low 32 bits.
CHANNEL_RESPONSE_BASE_LOW = 0x020

#: The high 32 bits of where it is.
CHANNEL_RESPONSE_BASE_HIGH = 0x024

#: How many responses of 32 bytes it has room for.
CHANNEL_RESPONSE_SLOTS = 0x028

#: The host's: the slot of the next response it will read.
CHANNEL_RESPONSE_HEAD = 0x02C

#: The slot after the last response the firmware has written into the ring.
#: Writing it hands the responses before it to the host, and interrupts the
#: host on the channel's own vector if the ring was empty.
CHANNEL_RESPONSE_TAIL = 0x030

#: The host's `ABORT` of the channel: the ID of the last of the `EXECUTE`s on
#: it that the host wants stopped. Zero until the host writes it, and again
#: whenever the host enables the channel.
CHANNEL_ABORT = 0x03C
