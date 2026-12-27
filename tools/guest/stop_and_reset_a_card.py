"""🐧 A program in the QEMU guest that stops and resets a card by its driver.

The guest's init (tools/guest/init) runs it once the card's driver
(drivers/accel/socpuppet) has bound the card, as accel0. Through the
driver (socpuppet.accel), with the runtime's Card, it does what
docs/models/accelerator-card.md says a host does when a run must stop,
and says on the console how the card took each:

    guest: abort on accel0: ABORTED at step 0; the next job right
    guest: closed with a run waiting on accel0; the next job right
    guest: reset accel0: programs 0; old handle stale; the next job right
    guest: reset behind the driver on accel0: not enabled; \
poll None; receive EIO; the run lost; the next job right

- **An abort.** A run whose program waits for a word no card will ever
  add waits for ever, until the host aborts it: it ends ABORTED, saying
  the step it stopped at, and the card answers the next job.
- **A program that goes with a run waiting.** Its driver stops the run as
  the device closes, so the next program to open the card has it.
- **A reset.** The card forgets its programs, a handle from before is
  refused as stale, and a program loaded again runs.
- **A reset behind the driver's back.** A write to the card's RESET
  register through sysfs, which neither the driver nor the program is
  told of, with a run waiting: the driver says the card is not enabled. A
  poll finds no response, and a receive, which would wait for one, fails
  with EIO, since the rings are of a card that is no more. The runtime calls
  the run lost, and enables the card again as it is next asked for
  something.

Each next job is drive_the_cards.py's matrix multiply.
"""

import errno

from drive_the_cards import X, Y, matrices
from drive_the_cards_by_their_driver import function_of

from socpuppet.accel import AccelCardDriver, open_card
from socpuppet.accelerator_host import Card, status_name
from socpuppet.accelerator_program import Program
from socpuppet.errors import AcceleratorError, CardWasReset, StaleHandle
from socpuppet.regs import accelerator_rings
from socpuppet.sysfs import SysfsFunction
from socpuppet.user_space import UserSpaceHost

DEVICE = "/dev/accel/accel0"
HOST = UserSpaceHost()


def waiting_for_nobody() -> bytes:
    """A program that waits, at its step 0, for a word nobody adds to."""
    program = Program()
    x = program.input(16)
    exported = program.export(16)
    program.wait_for(
        program.part(exported, 0, 4), at_least=1, seen=program.scratch(4)
    )
    program.output(x)
    return program.image()


def the_next_job(card: Card) -> str:
    """Run the matrix multiply: whether its answer is right."""
    handle = HOST.carry_out(card.load(matrices().image()))
    answer = HOST.carry_out(card.run(handle, X, len(Y)))
    return "right" if answer == Y else "wrong"


def abort() -> str:
    """Abort a run that waits: what the card says of it, and of the next."""
    card = open_card(DEVICE)
    try:
        handle = HOST.carry_out(card.load(waiting_for_nobody()))
        job = HOST.carry_out(card.execute(handle, bytes(16), 16))
        HOST.carry_out(card.abort(job))
        try:
            HOST.carry_out(card.wait(job))
            stopped = "not stopped"
        except AcceleratorError as error:
            stopped = f"{status_name(error.status)} at step {error.detail}"
        return f"{stopped}; the next job {the_next_job(card)}"
    finally:
        HOST.carry_out(card.close())


def close_with_a_run_waiting() -> str:
    """Leave a run waiting as the card is closed: how the next job goes."""
    card = open_card(DEVICE)
    handle = HOST.carry_out(card.load(waiting_for_nobody()))
    HOST.carry_out(card.execute(handle, bytes(16), 16))
    HOST.carry_out(card.close())
    card = open_card(DEVICE)
    try:
        return f"the next job {the_next_job(card)}"
    finally:
        HOST.carry_out(card.close())


def reset() -> str:
    """Reset the card: what it holds, and how an old handle and a job go."""
    card = open_card(DEVICE)
    try:
        before = HOST.carry_out(card.load(matrices().image()))
        HOST.carry_out(card.reset())
        programs = HOST.carry_out(card.identify()).programs
        try:
            HOST.carry_out(card.run(before, X, len(Y)))
            old = "old handle taken"
        except StaleHandle:
            old = "old handle stale"
        return f"programs {programs}; {old}; the next job {the_next_job(card)}"
    finally:
        HOST.carry_out(card.close())


def reset_behind_the_driver() -> str:
    """Reset the card by its register, with a run waiting.

    Returns what its driver says, and how the run and the next job go.
    """
    driver = AccelCardDriver(DEVICE)
    HOST.carry_out(driver.enable())
    card = Card(driver)
    try:
        handle = HOST.carry_out(card.load(waiting_for_nobody()))
        job = HOST.carry_out(card.execute(handle, bytes(16), 16))
        with SysfsFunction(function_of("accel0")) as function:
            function.write32(
                accelerator_rings.RESET, accelerator_rings.RESET_CARD
            )
        enabled = (
            "enabled" if HOST.carry_out(driver.enabled()) else "not enabled"
        )
        polled = HOST.carry_out(driver.poll())
        try:
            HOST.carry_out(driver.receive())
            received = "something"
        except OSError as error:
            received = errno.errorcode[error.errno or 0]
        try:
            HOST.carry_out(card.wait(job))
            run = "the run finished"
        except CardWasReset:
            run = "the run lost"
        return (
            f"{enabled}; poll {polled!r}; receive {received}; {run}; "
            f"the next job {the_next_job(card)}"
        )
    finally:
        HOST.carry_out(card.close())


def main() -> None:
    """Stop and reset the card, and say how each went."""
    print(f"guest: abort on accel0: {abort()}", flush=True)
    print(
        f"guest: closed with a run waiting on accel0; "
        f"{close_with_a_run_waiting()}",
        flush=True,
    )
    print(f"guest: reset accel0: {reset()}", flush=True)
    print(
        f"guest: reset behind the driver on accel0: "
        f"{reset_behind_the_driver()}",
        flush=True,
    )


if __name__ == "__main__":
    main()
