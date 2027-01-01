"""Accelerator event: the registers.

One record of an error, 32 bytes in a slot of the event ring. The words it
does not use are zero.

Generated from regs/accelerator_event.rdl by tools/regs.py. Do not edit:
change the register map and run `uv run python tools/lint.py --fix`.
"""

#: How many bytes of address space the block takes.
SIZE = 0x20

#: The error's number, as `ERROR_SEQUENCE` was when it was counted. The first
#: since power-on or a reset is 1. One that is more than the last record's and
#: 1 says that the errors between have no record.
SEQUENCE = 0x00

#: Where in the card it arose.
SOURCE = 0x04
#: Nowhere: there is no error.
SOURCE_NONE = 0
#: The card's memory.
SOURCE_MEMORY = 1
#: The card's scale-up link.
SOURCE_LINK = 2
#: The card's tensor engine.
SOURCE_ENGINE = 3
#: The firmware itself.
SOURCE_FIRMWARE = 4
#: One of the card's sensors: what it measures is past a limit, or it does not
#: answer.
SOURCE_SENSOR = 5

#: How bad it is.
SEVERITY = 0x08
#: The card put it right and went on: nobody lost anything.
SEVERITY_CORRECTED = 1
#: The card could not put it right and can go on: what it hit is lost, and
#: nothing else.
SEVERITY_CONTAINED = 2
#: The card cannot go on. Only the host's reset brings it back.
SEVERITY_FATAL = 3

#: Where exactly, in the source's own terms. For `MEMORY`, bytes from the
#: start of the card's memory. For `LINK`, the switch's port the link was on.
#: For `ENGINE`, the step that failed or that the engine had got to, counted
#: from 0. For `FIRMWARE`, a number of the firmware's own that is not 0. For
#: `SENSOR`, the sensor's number.
WHERE = 0x0C
#: It is not known where, as for an error the memory's log had no room for, or
#: an engine that could not say its step.
WHERE_UNKNOWN = 4294967295

#: Whose work it hit, if it hit anybody's.
CHANNEL = 0x10
#: The channel, 0 for the control channel.
CHANNEL_NUMBER_MASK = 0x0000000F
CHANNEL_NUMBER_SHIFT = 0
#: It hit the work of a channel: a run, or a program it had loaded. Clear if
#: it was nobody's.
CHANNEL_HIT = 1 << 31

#: The `ID`, on that channel, of the request that failed by it, or 0 if none
#: was running.
REQUEST = 0x14

#: Which of the card's engines it has to do with. It says something only if
#: `SOURCE` is `ENGINE`, and then it is the engine the error arose in, or if
#: `REQUEST` is not 0, and then it is the engine that request's run was on.
ENGINE = 0x18
#: The engine, counted from 0.
ENGINE_NUMBER_MASK = 0x000000FF
ENGINE_NUMBER_SHIFT = 0
#: Of an error whose `SOURCE` is `ENGINE`, whether the engine crashed.
ENGINE_CRASH_MASK = 0x0000FF00
ENGINE_CRASH_SHIFT = 8
#: No crash: the engine refused a step, and is well.
ENGINE_CRASH_NONE = 0
#: It stopped: its `PROGRESS` did not change for 100 ms.
ENGINE_CRASH_HUNG = 1
#: It went on, 100 ms after it was told to stop.
ENGINE_CRASH_DEAF = 2
#: It said so itself: its `FAULT` was `TRAPPED`.
ENGINE_CRASH_TRAPPED = 3
#: Its registers said what cannot be.
ENGINE_CRASH_NONSENSE = 4
#: It did not come back from its reset, and is used no more. An error of its
#: own, after that of the crash.
ENGINE_CRASH_RETIRED = 5

#: Of an error whose `SOURCE` is `ENGINE`, how many bytes of crash dump
#: (regs/accelerator_dump.rdl) the card wrote for it, after the ring's last
#: slot, or 0 for none.
DUMP = 0x1C

#: Of an error whose `SOURCE` is `SENSOR`, what the sensor said, a signed
#: number in the units of its `KIND`.
READING = 0x1C
#: It said nothing, which is the error: it does not answer.
READING_NONE = 2147483648
