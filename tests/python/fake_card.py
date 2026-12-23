"""🎭 A card's driver with no card behind it, for the runtime's steps.

`sp.Card` reaches its card through a driver (`CardDriver`). This one
loads whatever it is sent and says what it was asked, in order, so a test
that plays a host's steps (`scripts.play`) sees which card was sent what
before which was waited for, with no simulator.
"""

from socpuppet.accelerator_messages import HostBuffer, Request, Response
from socpuppet.regs import accelerator_request, accelerator_response


class ADriverThatSaysWhatItIsAsked:
    """🎭 The driver of a card that loads whatever it is sent: it notes in
    `asked` each load it is sent and each wait for a response, as card
    `rank`'s, and answers each load in turn with `handle_of_card`, or,
    `refusing`, that it is not a program. Sent anything but a load, it
    raises OnlyLoads: a scene with these cards ends there. Unless it is
    `running` too: then a run is noted as a load is, and answered with an
    output of zeros."""

    def __init__(self, rank, asked, *, refusing=False, running=False):
        self._rank = rank
        self._asked = asked
        self._refusing = refusing
        self._running = running
        self._unanswered = []

    def enabled(self):
        yield from ()
        return True

    def allocate(self, length):
        return HostBuffer(address=0, length=length)

    def fill(self, buffer, data):
        yield from ()

    def free(self, buffer):
        pass

    def send(self, request):
        yield from ()
        sent = Request.from_bytes(request)
        if sent.opcode == accelerator_request.OPCODE_LOAD:
            self._asked.append(f"card {self._rank} is sent a load")
        elif (
            self._running and sent.opcode == accelerator_request.OPCODE_EXECUTE
        ):
            self._asked.append(f"card {self._rank} is sent a run")
        else:
            raise OnlyLoads(
                f"Card {self._rank} was sent opcode {sent.opcode}, and "
                "this driver's card only loads."
            )
        self._unanswered.append(sent.id)

    def poll(self):
        """A run's response: it has always finished by the time it is asked
        after."""
        return (yield from self.receive())

    def contents(self, buffer):
        yield from ()
        return bytes(buffer.length)

    def receive(self):
        yield from ()
        self._asked.append(f"card {self._rank} is waited for")
        return Response(
            id=self._unanswered.pop(0),
            status=(
                accelerator_response.STATUS_BAD_PROGRAM
                if self._refusing
                else accelerator_response.STATUS_OK
            ),
            handle=handle_of_card(self._rank),
        ).to_bytes()


def handle_of_card(rank):
    """The handle ADriverThatSaysWhatItIsAsked's card gives, by its rank:
    each card another."""
    return 10 + rank


class OnlyLoads(Exception):
    """ADriverThatSaysWhatItIsAsked's card was sent something to do with
    what it loaded: it only loads."""


class AReadyFabric:
    """🎭 A fabric that says it is ready, so that the runtime lets a
    program that uses the link through to its card. It notes in `asked`
    each time it is asked, as the fabric `name`."""

    def __init__(self, asked=None, name="the fabric"):
        self._asked = [] if asked is None else asked
        self._name = name

    def ready(self):
        self._asked.append(f"{self._name} is asked whether it is ready")
        return True
        yield
