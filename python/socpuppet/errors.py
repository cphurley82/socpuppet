"""The exceptions socpuppet raises."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING

from socpuppet.regs import accelerator_response

if TYPE_CHECKING:
    from socpuppet.accelerator_errors import CardDeath


class ExpectationFailed(AssertionError):
    """A script expected one value in memory and read another."""


class AcceleratorError(RuntimeError):
    """The accelerator card answered a request with a status other than OK.

    `status` is the status, one of `socpuppet.regs.accelerator_response`'s
    `STATUS_*`, and `detail` the response's `DETAIL` word: more about the
    failure.
    """

    def __init__(self, message: str, *, status: int, detail: int) -> None:
        super().__init__(message)
        self.status = status
        self.detail = detail


class CardMemoryError(AcceleratorError):
    """A program's memory on the card had an error that was not corrected.

    🎓 A memory finds two flipped bits in a word and cannot put them right, so
    what the program's weights or tensors were is lost. The card is well, and
    so is every other program on it, but this one is not run again: load it
    again, which writes its memory afresh. `detail` is the step a run was at,
    if one was under way (docs/models/card-errors.md).
    """


class CardTooHot(AcceleratorError):
    """The card is past one of its own limits, and does no runs until it cools.

    🎓 A card saves itself: nobody on the host can switch that off. Its
    programs and activations stay as they are, and it says how hot it is
    (`Card.telemetry`). Run it again once it has cooled, which the runtime
    leaves to you: how long to wait is yours to say. The message says what else
    to see to (docs/models/card-telemetry.md).
    """

    @property
    def was_refused(self) -> bool:
        """Whether nothing was done, since the card was too hot already.

        False for a run that was under way as the card passed its limit.
        """
        return self.detail == accelerator_response.DETAIL_NOT_STARTED

    @property
    def step(self) -> int | None:
        """The step that the run was stopped at, counted from 0.

        None if it `was_refused`.
        """
        return None if self.was_refused else self.detail


class WorkloadCrashed(AcceleratorError):
    """The engine that a program was on crashed, and its workload with it.

    🎓 The card resets that engine alone, and nobody else's work notices. It
    starts nothing over by itself, since only the user knows what the crash
    cost them: an activation takes runs again once the user has restarted it
    (`CardUser.restart`). The message says what to do
    (docs/models/card-crashes.md).
    """

    @property
    def was_refused(self) -> bool:
        """Whether nothing was done, for a crash before this request.

        False for the run that was on the engine as it crashed.
        """
        return self.detail == accelerator_response.DETAIL_NOT_STARTED

    @property
    def step(self) -> int | None:
        """The step that the engine crashed at, counted from 0.

        None if the engine could not say, and if the request `was_refused`.
        """
        is_a_step = self.detail not in (
            accelerator_response.DETAIL_NOT_STARTED,
            accelerator_response.DETAIL_UNKNOWN_STEP,
        )
        return self.detail if is_a_step else None


class NoEngine(AcceleratorError):
    """There was no engine of the card's to have: activations have them.

    Asked to activate a program, the card found no engine idle. Or a run
    named a program that is not activated, and each engine belongs to an
    activation, so there is none that the run could borrow. The message says
    which, and what to do (docs/models/card-engines.md).
    """


class FabricNotReady(RuntimeError):
    """A program that uses the scale-up link was refused: no fabric yet.

    🎓 Until the host's fabric manager has given every card its ID and the
    switch its routes, a program's step for another card could go nowhere,
    so the runtime will not load one, as CUDA will not start on a machine
    whose NVIDIA Fabric Manager has not finished.
    """


class CardWasReset(RuntimeError):
    """A run's card was reset before it answered, and never will.

    🎓 A reset forgets every request the card held, so nothing comes back
    for them: the runtime, which looks at its card every so often while
    it waits, sees the card is no longer enabled and ends the wait with
    this, as a GPU's runtime reports a job lost to the GPU's reset.

    `death` is what the card died of, if that is why it was reset: an error it
    could not go on from, which a card that reports its errors tells its host
    of (docs/models/card-errors.md). It is None for any other reset.
    """

    def __init__(self, message: str, *, death: CardDeath | None = None) -> None:
        super().__init__(message)
        self.death = death


class ChannelLost(CardWasReset):
    """A user's channel went with its card, which was reset or closed.

    🎓 Either way the card has forgotten every program and every request, on
    every channel. A user's channel does not come back with the card: open
    another, once the card is up, and load its programs there again. It is a
    CardWasReset, so what catches a lost run of a card's catches a user's.
    """


class NoErrorReports(RuntimeError):
    """There is nothing to read of a card's errors.

    The card was described without `errors=True`, or its driver does not read
    them: the message says which (docs/models/card-errors.md).
    """


class NoTelemetry(RuntimeError):
    """There is nothing to read of how hot a card is.

    The card was described without `telemetry=True`, its firmware is not
    looking at its sensors, or under Linux the kernel has no files of them yet:
    the message says which, and what to do (docs/models/card-telemetry.md).
    """


class NoChannel(RuntimeError):
    """A user asked for a channel of a card's, and there is none to give.

    Every data channel the card has may be in use, or it has none, or its
    firmware or its driver does not know of them: the message says which, and
    what to do. One who has the card open can go without, and use the card
    itself.
    """


class CardBootError(RuntimeError):
    """A card that boots from its host did not get to its firmware.

    `boot_log` is what its ROM and its loader had said by then, which the
    message ends with. The runtime has reset the card, so that it reads and
    writes nothing more of the host's memory, and bringing it up again boots
    it from the start.

    `card` is which card it was, by its place among them, if several were
    being brought up together, and the message then starts with it. It is
    None for a card brought up alone, and in `CardsDidNotBoot.errors`, which
    are by the card's place already.
    """

    #: What the message ends with if there is no `boot_log`.
    _if_silent = " It said nothing."

    def __init__(self, message: str, *, boot_log: str) -> None:
        said = f" It said:\n{boot_log}" if boot_log else self._if_silent
        super().__init__(message + said)
        self.boot_log = boot_log
        self.card: int | None = None

    def __str__(self) -> str:
        which = "" if self.card is None else f"Card {self.card}: "
        return which + super().__str__()


class CardBootRefused(CardBootError):
    """The card refused an image its host gave it to boot from.

    `image` is which, "loader" or "firmware", and `reason` why, one of
    `socpuppet.regs.accelerator_rings`'s `IMAGE_RESULT_*`.
    """

    def __init__(
        self, message: str, *, image: str, reason: int, boot_log: str
    ) -> None:
        super().__init__(message, boot_log=boot_log)
        self.image = image
        self.reason = reason


class CardBootStalled(CardBootError):
    """A card said nothing for too long in the middle of its boot.

    `stage` is the stage it had got to, one of
    `socpuppet.regs.accelerator_rings`'s `BOOT_STAGE_*`.
    """

    def __init__(self, message: str, *, stage: int, boot_log: str) -> None:
        super().__init__(message, boot_log=boot_log)
        self.stage = stage


class CardKeepsDying(CardBootError):
    """A card came up and died again, as often as its host would try it.

    A card that reports its errors can have one it cannot go on from, and the
    runtime resets it then and brings it up again. `death` is what it died of
    the last time (docs/models/card-errors.md). 🎓 A driver that did so for
    ever would keep the card from whoever could find out what is wrong with
    it. The card's `errors` has the whole story, and its `reset` tries again.
    """

    #: A card that boots itself is not heard to boot.
    _if_silent = ""

    def __init__(
        self, message: str, *, death: CardDeath, boot_log: str
    ) -> None:
        super().__init__(message, boot_log=boot_log)
        self.death = death


class CardsDidNotBoot(RuntimeError):
    """The fabric is up again, without the cards that did not boot.

    `errors` has the CardBootError of each, by the card's place among the
    fabric manager's cards, and with it the card's `boot_log`. The other
    cards are in the fabric, which is ready for them. `events` is what the
    manager saw and did meanwhile, as its `mend` returns it.
    """

    def __init__(
        self, errors: Mapping[int, CardBootError], *, events: Sequence[object]
    ) -> None:
        super().__init__(
            "The fabric is ready again, without the cards that did not boot. "
            + " ".join(
                f"Of card {card}: {error}" for card, error in errors.items()
            )
        )
        self.errors = dict(errors)
        self.events = tuple(events)


class CollectiveError(RuntimeError):
    """A group's runs did not all finish: at least one card's failed.

    `outcomes` has each card's, by rank: its output if its run finished,
    the AcceleratorError it ended with, or CardWasReset if its card was
    reset under it. The runs that were still going when the first failed
    were aborted, so every card has stopped.
    """

    def __init__(
        self,
        message: str,
        *,
        outcomes: list[bytes | AcceleratorError | CardWasReset],
    ) -> None:
        super().__init__(message)
        self.outcomes = outcomes


class StaleHandle(RuntimeError):
    """A handle the card gave before it was reset, which it holds no more.

    🎓 A reset card has forgotten every program, and gives handles from the
    start again, so the number may now be another program's: the runtime
    refuses it before anything is sent, as CUDA refuses a module loaded in
    a context that has since been destroyed.
    """


class BusError(RuntimeError):
    """A script's read or write was refused by the bus.

    Nothing is mapped at the address, or the target would not take an
    access of that size.
    """


class NvmeError(RuntimeError):
    """An NVMe controller did not do what the host's driver asked."""


class PcieError(RuntimeError):
    """A PCIe device does not have what the host's PCI code needs of it."""


class VirtioError(RuntimeError):
    """A virtio device did not do what its driver expected of it."""


class SlirpUnavailable(RuntimeError):
    """libslirp, which plugs a card into this machine's network, is missing."""
