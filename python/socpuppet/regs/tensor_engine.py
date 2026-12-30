"""Tensor engine: the registers.

Carries out a list of operations on tensors in the card's memory, one list for
each command.

Generated from regs/tensor_engine.rdl by tools/regs.py. Do not edit: change
the register map and run `uv run python tools/lint.py --fix`.
"""

#: How many bytes of address space the block takes.
SIZE = 0x40

#: Write a command to have the list the other registers say carried out, or
#: stopped. Reads as zero.
COMMAND = 0x00
#: Carry out the list of descriptors that `LIST_ADDRESS` and `LIST_LENGTH`
#: say, one after the other.
COMMAND_RUN = 1
#: Stop the list being carried out: a step that waits stops waiting, and the
#: list ends there with `ERROR`, its `FAULT` `ABORTED`. One that does not wait
#: may end first, and then the list ends at the next. Taken while `BUSY`,
#: unlike `RUN`. With no list being carried out it does nothing, so that it
#: cannot stop the next.
COMMAND_ABORT = 2

#: How the last command went. Giving the next command forgets it.
STATUS = 0x04
#: The command was carried out.
STATUS_DONE = 1 << 0
#: The command was not carried out, or not all of it.
STATUS_ERROR = 1 << 1
#: A command has been given and is not yet carried out. No other is taken
#: meanwhile.
STATUS_BUSY = 1 << 2

#: Which bits of `STATUS` raise the interrupt line while they are set.
INTERRUPT_ENABLE = 0x08
INTERRUPT_ENABLE_DONE = 1 << 0
INTERRUPT_ENABLE_ERROR = 1 << 1

#: Where in the card's memory the list of descriptors starts. Each is 64
#: bytes, laid out as `tensor_descriptor` says, and the next follows at once.
LIST_ADDRESS = 0x0C

#: How many descriptors the list has.
LIST_LENGTH = 0x10

#: Which descriptor of the last list could not be carried out, counted from 0,
#: when `STATUS` says `ERROR`. The ones before it were. 0 for an empty list,
#: which is an error too.
FAILED_AT = 0x14

#: Why the descriptor `FAILED_AT` names could not be carried out, when
#: `STATUS` says `ERROR`: a refusal across the scale-up link says which.
#: `NONE` otherwise.
FAULT = 0x18
#: Nothing failed: the last list was carried out whole.
FAULT_NONE = 0
#: The step itself could not be carried out: its descriptor, its operation, or
#: the card's own memory.
FAULT_STEP = 1
#: A peer refused the step's access across the scale-up link: it reached
#: outside the window the peer opened, or the peer's window is closed.
FAULT_OUTSIDE_WINDOW = 2
#: The scale-up link has no route to the peer the step named, or this card has
#: no accelerator ID yet.
FAULT_NO_ROUTE = 3
#: A link on the way to the peer is down.
FAULT_LINK_DOWN = 4
#: The CPU stopped the list at this step, with the command `ABORT`.
FAULT_ABORTED = 5
#: The engine itself has crashed, at this step, and takes nothing more until
#: it is reset.
FAULT_TRAPPED = 6

#: That the engine is alive, while it has a list: one of the two fields
#: changes at least every 10 ms, whether a step works or waits. 0 with no
#: list.
PROGRESS = 0x1C
#: The step it is at, counted from 0.
PROGRESS_STEP_MASK = 0x00FFFFFF
PROGRESS_STEP_SHIFT = 0
#: The engine's sign of life within a step: a number that changes, and takes
#: at least 200 ms to come round to where it was.
PROGRESS_BEAT_MASK = 0xFF000000
PROGRESS_BEAT_SHIFT = 24

#: Resets this engine and no other part of the card. It is no part of what it
#: resets, so an engine that hears nothing else obeys it.
RESET = 0x20
#: The engine is held in reset: every other register reads as at power-on, and
#: a write to one is refused. A list it was carrying out has stopped, saying
#: nothing of how it went. Write a zero to let the engine go. The card's own
#: reset clears it.
RESET_HELD = 1 << 0
