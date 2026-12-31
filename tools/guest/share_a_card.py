"""🐧 A program in the QEMU guest that has several users share one card.

A card made with data channels (docs/models/accelerator-frontend.md#channels)
has a user for each: whoever opens its device has a channel of their own, and
none need know of the others (docs/models/card-linux-driver.md). The guest's
init (tools/guest/init) runs this once the card's driver
(drivers/accel/socpuppet) has bound a card with three of them, as accel0. Its
users are called spam, eggs and ham, and it says on the console how each
scene with them went:

    guest: share: at once: spam's job right, eggs's job right

Each user is a file opened on the card, with the runtime's `Card` over it.
Two jobs tell them apart: spam's is drive_the_cards.py's matrix multiply, and
eggs's adds ten to four numbers.
"""

import errno
import os
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from functools import partial
from pathlib import Path

from drive_the_cards import X, Y, floats, matrices
from drive_the_cards_by_their_driver import function_of
from stop_and_reset_a_card import waiting_for_nobody

from socpuppet.accel import AccelCardDriver, open_card
from socpuppet.accelerator_host import Activation, Card, Job, status_name
from socpuppet.accelerator_messages import HostBuffer, Request
from socpuppet.accelerator_program import Program
from socpuppet.errors import AcceleratorError, CardBootError, NoChannel
from socpuppet.ops import Steps
from socpuppet.regs import accelerator_request, accelerator_rings
from socpuppet.sysfs import SysfsFunction
from socpuppet.tensor_operations import ADD
from socpuppet.user_space import UserSpaceHost

DEVICE = "/dev/accel/accel0"
ADDRESS = function_of("accel0")
#: The card's driver, as Linux has it.
DRIVER = Path("/sys/bus/pci/drivers/socpuppet_accel")
#: A user with no privileges.
NOBODY = 65534
HOST = UserSpaceHost()
#: How many data channels the card has, and so how many users.
CHANNELS = 3
#: A buffer of 16 MiB, and nearly all of the 128 MiB that the kernel gives
#: buffers of: there is one so big to be had only while none of the others is
#: held. 💡 The kernel's count of what is free (CmaFree) does not say: it leaves
#: out pages that were freed and are kept to hand for the next to ask.
BIG = 16 << 20
NEARLY_ALL = 116 << 20
#: How long, in seconds, what is not held up may take: a close waits a second
#: for the card, and this is room for a slow machine.
SOON = 5.0
#: Long enough, in seconds, for a run that was sent to be under way, or for a
#: thread to be asleep in the kernel: each takes far less than a tenth of it.
UNDER_WAY = 1.0
#: How many times a card starts whose firmware is older or newer each time.
LIVES = 3
#: An ID for the requests that go round the runtime, whose own go from 1.
OUR_OWN_ID = 1000
#: What a card is given for its ID on its scale-up link, if it can be.
AN_ACCELERATOR_ID = 7
#: Which of a user's files, by their count, a close would run out of memory at
#: if it kept their big buffers: there are 128 MiB for them.
MANY = 12
#: What a card that boots from its host has its loader from.
LOADER = Path("/lib/firmware/socpuppet/accelerator_loader.img")


class User:
    """A user of the card: a file opened on it, enabled."""

    def __init__(self) -> None:
        self.driver = AccelCardDriver(DEVICE)
        try:
            self.enable()
        except OSError:
            HOST.carry_out(self.driver.close())
            raise

    def enable(self) -> None:
        """Enable the user's channel, with nothing on it."""
        HOST.carry_out(self.driver.enable())
        self.card = Card(self.driver)

    def runs(self, program: bytes, input_: bytes, length: int) -> Job:
        """Load `program`, and start a run of it on `input_`."""
        handle = HOST.carry_out(self.card.load(program))
        return HOST.carry_out(self.card.execute(handle, input_, length))

    def waits(self) -> Job:
        """Start a run that ends only if it is stopped."""
        return self.runs(waiting_for_nobody(), bytes(16), 16)

    def activates(self, program: bytes) -> Activation:
        """Load `program`, and set an engine aside for it."""
        handle = HOST.carry_out(self.card.load(program))
        return HOST.carry_out(self.card.activate(handle))

    def idle_engines(self) -> int:
        """How many of the card's engines are idle."""
        return HOST.carry_out(self.card.identify()).idle_engines

    def output(self, job: Job) -> bytes:
        """The output of `job`, waiting for it."""
        return HOST.carry_out(self.card.wait(job))

    def how_it_ended(self, job: Job) -> str:
        """What the card said of `job`, waiting for it."""
        try:
            self.output(job)
        except AcceleratorError as error:
            return status_name(error.status)
        return "OK"

    def job(self) -> str:
        """Whether the matrix multiply's answer is right."""
        return verdict(HOST.carry_out(matrix_multiply(self.card)), Y)

    def memory_free(self) -> int:
        """How much memory the card has left for programs."""
        return HOST.carry_out(self.card.identify()).memory_free

    def close(self) -> None:
        """Close the file, unless it is closed already."""
        if self.card.is_open:
            HOST.carry_out(self.card.close())


@contextmanager
def users(count: int) -> Iterator[list[User]]:
    """So many users of the card, who close it after."""
    with ExitStack() as opened:
        made = []
        for _ in range(count):
            user = User()
            opened.callback(user.close)
            made.append(user)
        yield made


def matrix_multiply(card: Card) -> Steps[bytes]:
    """Have the card run drive_the_cards.py's job: its answer."""
    handle = yield from card.load(matrices().image())
    return (yield from card.run(handle, X, len(Y)))


def adding_ten() -> bytes:
    """A program that adds ten to each of the four numbers it is given."""
    program = Program()
    x = program.input(len(Y))
    y = program.scratch(len(Y))
    ten = program.constant(floats(10, 10, 10, 10))
    program.step(ADD, [x, ten], y, parameters=(1, 4))
    program.output(y)
    return program.image()


#: What that program is given, and its answer.
FOUR = floats(1, 2, 3, 4)
FOURTEEN = floats(11, 12, 13, 14)


def verdict(answer: bytes, expected: bytes) -> str:
    """Whether `answer` is the one expected, in a word."""
    return "right" if answer == expected else "wrong"


def failure(do: Callable[[], object]) -> str:
    """The name of the errno that `do` fails with, or that it does not."""
    try:
        do()
    except OSError as error:
        return errno.errorcode[error.errno or 0]
    return "nothing"


def say(scene: str, what: str) -> None:
    """Say on the guest's console how a scene went."""
    print(f"guest: share: {scene}: {what}", flush=True)


def interrupts() -> dict[str, int]:
    """How many times each of the card's vectors has come, by its name.

    The driver names the first for the card's PCI function, and a data
    channel's for that and its number.
    """
    counted = {}
    for line in Path("/proc/interrupts").read_text().splitlines():
        words = line.split()
        if words and words[-1].startswith(ADDRESS):
            counted[words[-1].removeprefix(ADDRESS)] = sum(
                int(word) for word in words[1:] if word.isdigit()
            )
    return counted


def enabled_channels() -> list[int]:
    """Which of the card's data channels are enabled, as its registers say."""
    with SysfsFunction(ADDRESS) as card:
        return [
            number
            for number in range(1, CHANNELS + 1)
            if card.read32(
                number * accelerator_rings.CHANNEL_STRIDE
                + accelerator_rings.CHANNEL_CONTROL
            )
            & accelerator_rings.CHANNEL_CONTROL_ENABLE
        ]


def at_once() -> None:
    """Have two users' runs under way before either is waited for."""
    with users(2) as (spam, eggs):
        spams = spam.runs(matrices().image(), X, len(Y))
        eggss = eggs.runs(adding_ten(), FOUR, len(FOUR))
        eggs_answer = eggs.output(eggss)
        spams_answer = spam.output(spams)
    say(
        "at once",
        f"spam's job {verdict(spams_answer, Y)}, "
        f"eggs's job {verdict(eggs_answer, FOURTEEN)}",
    )


def woken() -> None:
    """Have a user asleep in the kernel for an answer, and then give it one."""
    with users(1) as (spam,):
        run = spam.waits()
        thread, ended = waiting(spam)
        asleep = not ended
        HOST.carry_out(spam.driver.abort(run.id))
        thread.join(SOON)
        say(
            "spam sleeps",
            f"{'asleep' if asleep else 'awake'}, "
            f"then {'woken' if ended else 'asleep still'}",
        )


def its_own_interrupt() -> None:
    """Have the second user alone run a job, and see which vectors come."""
    with users(2) as (_, eggs):
        before = interrupts()
        eggs.job()
        came = [
            name or "the card's"
            for name, count in interrupts().items()
            if count > before[name]
        ]
    say("eggs runs a job", f"interrupts {', '.join(came)}")


def one_too_many() -> None:
    """Open the card once more than it has channels, and again after a close."""
    with users(CHANNELS) as (spam, *_):
        refused = failure(User)
        spam.close()
        left = enabled_channels()
        with users(1) as (newcomer,):
            say(
                "one too many",
                f"{refused}; with spam's closed {left}; then "
                f"{enabled_channels()}, the newcomer's job {newcomer.job()}",
            )


def abort() -> None:
    """Stop one user's run, while another's by the same ID is behind it."""
    with users(2) as (spam, eggs):
        # Loaded first, so that the runs' IDs are the same.
        waits = HOST.carry_out(spam.card.load(waiting_for_nobody()))
        adds = HOST.carry_out(eggs.card.load(adding_ten()))
        spams = HOST.carry_out(spam.card.execute(waits, bytes(16), 16))
        eggss = HOST.carry_out(eggs.card.execute(adds, FOUR, len(FOUR)))
        HOST.carry_out(spam.card.abort(spams))
        say(
            "spam aborts",
            f"IDs {'the same' if spams.id == eggss.id else 'different'}; "
            f"spam's {spam.how_it_ended(spams)}, "
            f"eggs's {verdict(eggs.output(eggss), FOURTEEN)}",
        )


def anothers_program() -> None:
    """Name one user's program from another's file, in the card's own words.

    The runtime would refuse it by itself, so this goes round it.
    """
    with users(2) as (spam, eggs):
        handle = HOST.carry_out(spam.card.load(matrices().image()))
        refused = [
            failure(partial(ask, eggs, opcode, handle))
            for opcode in (
                accelerator_request.OPCODE_EXECUTE,
                accelerator_request.OPCODE_UNLOAD,
            )
        ]
        answer = HOST.carry_out(spam.card.run(handle, X, len(Y)))
        HOST.carry_out(spam.card.unload(handle))
        refused.append(
            failure(
                partial(ask, spam, accelerator_request.OPCODE_EXECUTE, handle)
            )
        )
    say(
        "spam's program",
        f"eggs runs it {refused[0]}, unloads it {refused[1]}; "
        f"spam's job {verdict(answer, Y)}, once unloaded {refused[2]}",
    )


def from_before_activations() -> None:
    """Ask a card to activate and deactivate, in the card's own words.

    Its firmware is from before there were any, until a reset brings newer, and
    from before again after another. The runtime would find that out by itself,
    so this goes round it.
    """
    said: list[str] = []
    with users(1) as (spam,):
        while True:
            adds = HOST.carry_out(spam.card.load(adding_ten()))
            asked = [
                failure(
                    partial(ask, spam, opcode, adds, id_=OUR_OWN_ID + opcode)
                )
                for opcode in (
                    accelerator_request.OPCODE_ACTIVATE,
                    accelerator_request.OPCODE_DEACTIVATE,
                )
            ]
            said.append(" and ".join(asked))
            # So that the card has got to what was sent.
            spam.memory_free()
            if len(said) == LIVES:
                break
            HOST.carry_out(spam.card.reset())
        with SysfsFunction(ADDRESS) as card:
            card.write32(accelerator_rings.RESET, accelerator_rings.RESET_CARD)
        # What it said before may be so no longer.
        lost = failure(
            partial(ask, spam, accelerator_request.OPCODE_ACTIVATE, adds)
        )
    say(
        "from before activations",
        f"{', then '.join(said)}; with the card reset beneath it {lost}",
    )


def from_before_with_one_user() -> None:
    """Ask such a card that has no data channels: it answers for itself.

    By the runtime, which finds out first, and then round that.
    """
    with users(1) as (spam,):
        adds = HOST.carry_out(spam.card.load(adding_ten()))
        try:
            HOST.carry_out(spam.card.activate(adds))
            by_the_runtime = "OK"
        except AcceleratorError as error:
            by_the_runtime = status_name(error.status)
        answers = [
            status_name(
                HOST.carry_out(
                    spam.card.ask(Request(opcode=opcode, handle=adds))
                ).status
            )
            for opcode in (
                accelerator_request.OPCODE_ACTIVATE,
                accelerator_request.OPCODE_DEACTIVATE,
            )
        ]
        output = HOST.carry_out(spam.card.run(adds, FOUR, len(FOUR)))
    say(
        "from before, with one user",
        f"the runtime {by_the_runtime}, the card {' and '.join(answers)}; "
        f"by the program's handle {verdict(output, FOURTEEN)}",
    )


def refuses_to_say() -> None:
    """Ask a card to activate and deactivate that will not say if it can.

    It refuses the driver's question twice, and then answers it.
    """
    with users(1) as (spam,):
        adds = HOST.carry_out(spam.card.load(adding_ten()))
        refused = [
            failure(partial(ask, spam, opcode, adds))
            for opcode in (
                accelerator_request.OPCODE_ACTIVATE,
                accelerator_request.OPCODE_DEACTIVATE,
            )
        ]
        running = HOST.carry_out(spam.card.activate(adds))
        output = HOST.carry_out(spam.card.run(running, FOUR, len(FOUR)))
        HOST.carry_out(spam.card.deactivate(running))
    say(
        "refuses to say",
        f"{' and '.join(refused)}; asked again, "
        f"its engine {', '.join(map(str, running.engines))}; "
        f"by the activation {verdict(output, FOURTEEN)}",
    )


def ask(
    user: User, opcode: int, handle: int = 0, *, id_: int = OUR_OWN_ID
) -> None:
    """Send the card a request from `user`'s file, as it is.

    What the driver refuses is raised as the kernel's error, which the runtime
    makes one of its own of for some.
    """
    request = Request(
        opcode=opcode,
        id=id_,
        handle=handle,
        accelerator_id=AN_ACCELERATOR_ID,
    )
    try:
        HOST.carry_out(user.driver.send(request.to_bytes()))
    except AcceleratorError as error:
        if error.__cause__ is None:
            raise
        raise error.__cause__ from None


def the_whole_cards() -> None:
    """Ask for what is the whole card's to be asked, from a user's file."""
    with users(1) as (spam,):
        refused = failure(
            partial(ask, spam, accelerator_request.OPCODE_ASSIGN_ID)
        )
        say("the card's ID", f"{refused}; spam's job {spam.job()}")
        os.seteuid(NOBODY)
        refused = failure(lambda: HOST.carry_out(spam.driver.reset()))
        os.seteuid(0)
        say("a reset by nobody", f"{refused}; spam's job {spam.job()}")


def in_a_process(
    do: Callable[[], object], then: Callable[[], object] = signal.pause
) -> int:
    """Start a program that does `do`, and `then` waits: its process's ID.

    Returns once it has done the first, or fails if it could not.
    """
    ready, tell = os.pipe()
    pid = os.fork()
    if not pid:
        do()
        os.write(tell, b"!")
        then()
        os._exit(0)
    os.close(tell)
    done = os.read(ready, 1)
    os.close(ready)
    if not done:
        raise RuntimeError("The other program failed before it was ready.")
    return pid


def killed() -> None:
    """Kill a program that has a run waiting."""
    pid = in_a_process(lambda: User().waits())
    before = enabled_channels()
    os.kill(pid, signal.SIGKILL)
    os.waitpid(pid, 0)
    with users(CHANNELS) as everyone:
        jobs = [user.job() for user in everyone]
    say("spam is killed", f"channels {before}, then jobs {jobs}")


def in_a_long_run() -> None:
    """Have others come and go in the middle of eggs's long run."""
    the_kernels_log()
    with users(2) as (eggs, spam):
        run = eggs.waits()
        time.sleep(UNDER_WAY)
        started = time.monotonic()
        with users(1) as (ham,):
            HOST.carry_out(ham.card.load(adding_ten()))
            channels = enabled_channels()
        big_and_unanswered(spam)
        spam.close()
        in_time = time.monotonic() - started < SOON
        given_back = all_is_free(eggs.driver)
        goes_on = not HOST.carry_out(eggs.card.finished(run))
        say(
            "in a long run",
            f"ham comes and loads, channels {channels}; ham and spam go, "
            f"{'in time' if in_time else 'late'}, memory "
            f"{'given back' if given_back else 'kept'}, "
            f"the log says {the_kernels_log() or 'nothing'}; "
            f"eggs's run {'goes on' if goes_on else 'has ended'}",
        )


# The scenes from here to `activated_by_its_one_user` are of activations, on a
# card with two engines.


def an_engine_each() -> None:
    """Have one user's run on its engine over in the middle of another's."""
    with users(2) as (spam, eggs):
        waits = spam.activates(waiting_for_nobody())
        run = HOST.carry_out(spam.card.execute(waits, bytes(16), 16))
        adds = eggs.activates(adding_ten())
        answer = HOST.carry_out(eggs.card.run(adds, FOUR, len(FOUR)))
        goes_on = not HOST.carry_out(spam.card.finished(run))
        say(
            "an engine each",
            f"engines {sorted([*waits.engines, *adds.engines])}; "
            f"eggs's job {verdict(answer, FOURTEEN)}, "
            f"spam's run {'goes on' if goes_on else 'has ended'}",
        )


def anothers_activation() -> None:
    """Name one user's activation from another's file, in the card's words."""
    with users(2) as (spam, eggs):
        handle = HOST.carry_out(spam.card.load(adding_ten()))
        running = HOST.carry_out(spam.card.activate(handle))
        refused = [
            failure(partial(ask, eggs, opcode, named))
            for opcode, named in (
                (accelerator_request.OPCODE_EXECUTE, running),
                (accelerator_request.OPCODE_DEACTIVATE, running),
                (accelerator_request.OPCODE_ACTIVATE, handle),
            )
        ]
        answer = HOST.carry_out(spam.card.run(running, FOUR, len(FOUR)))
        HOST.carry_out(spam.card.deactivate(running))
        refused.append(
            failure(
                partial(ask, spam, accelerator_request.OPCODE_EXECUTE, running)
            )
        )
        by_its_handle = HOST.carry_out(spam.card.run(handle, FOUR, len(FOUR)))
    say(
        "spam's activation",
        f"eggs runs it {refused[0]}, deactivates it {refused[1]}, activates "
        f"its program {refused[2]}; spam's job {verdict(answer, FOURTEEN)}, "
        f"once deactivated {refused[3]}, and by the program's handle "
        f"{verdict(by_its_handle, FOURTEEN)}",
    )


def killed_with_activations() -> None:
    """Kill a program that has every engine, and a run on one."""

    def takes_both() -> None:
        spam = User()
        waits = spam.activates(waiting_for_nobody())
        spam.activates(adding_ten())
        HOST.carry_out(spam.card.execute(waits, bytes(16), 16))

    with users(1) as (eggs,):
        free = eggs.memory_free()
        pid = in_a_process(takes_both)
        before = eggs.idle_engines()
        os.kill(pid, signal.SIGKILL)
        os.waitpid(pid, 0)
        given_back = eggs.memory_free() == free
        say(
            "spam is killed with both engines",
            f"idle {before}, then {eggs.idle_engines()}, the card's memory "
            f"{'given back' if given_back else 'kept'}",
        )


def activated_by_its_one_user() -> None:
    """The same with the one user of a card with no data channels."""
    with users(1) as (spam,):
        handle = HOST.carry_out(spam.card.load(adding_ten()))
        running = HOST.carry_out(spam.card.activate(handle))
        answer = HOST.carry_out(spam.card.run(running, FOUR, len(FOUR)))
        HOST.carry_out(spam.card.deactivate(running))
        try:
            HOST.carry_out(spam.card.deactivate(running))
            again = "OK"
        except AcceleratorError as error:
            again = status_name(error.status)
        HOST.carry_out(spam.card.activate(handle))
    with users(1) as (newcomer,):
        idle = newcomer.idle_engines()
    say(
        "its one user activates",
        f"the job {verdict(answer, FOURTEEN)}, deactivated again {again}; "
        f"once closed, idle {idle}",
    )


# The scenes from here to `full_and_busy` are of a card that is slow to hear its
# users: it hears nobody while a run goes on.


def held_up() -> None:
    """Have others waiting to come in while a long run is in the way."""
    with users(1) as (eggs,):
        eggs.waits()
        time.sleep(UNDER_WAY)
        impatient = in_a_process(lambda: None, then=User)
        time.sleep(UNDER_WAY)
        started = time.monotonic()
        os.kill(impatient, signal.SIGKILL)
        _, ended_by = os.waitpid(impatient, 0)
        killed_soon = (
            os.WIFSIGNALED(ended_by) and time.monotonic() - started < SOON
        )
    with users(2) as (spam, eggs):
        eggs.waits()
        time.sleep(UNDER_WAY)
        ended: list[str] = []
        newcomer = threading.Thread(target=lambda: ended.append(failure(User)))
        newcomer.start()
        time.sleep(UNDER_WAY)
        started = time.monotonic()
        HOST.carry_out(spam.card.reset())
        newcomer.join(SOON)
        reset_soon = time.monotonic() - started < SOON
        say(
            "held up",
            f"one that is killed goes {'at once' if killed_soon else 'late'}; "
            f"a reset is {'done at once' if reset_soon else 'held up too'}, "
            f"the other's ENABLE {ended or 'goes on'}, "
            f"spam's job {spam.job()}",
        )


def big_and_unanswered(user: User) -> None:
    """Send a load from a big buffer of `user`'s, and wait for nothing."""
    buffer = user.driver.allocate(BIG)
    HOST.carry_out(
        user.driver.send(
            Request(
                opcode=accelerator_request.OPCODE_LOAD,
                id=OUR_OWN_ID,
                from_host=HostBuffer(buffer.address, BIG),
            ).to_bytes()
        )
    )


def come_and_go() -> None:
    """Have more users, one after another, than there is memory for at once."""

    def visit() -> None:
        for _ in range(MANY):
            with users(1) as (user,):
                big_and_unanswered(user)

    failed = failure(visit)
    # A file that is not enabled has its channel as the last user left it.
    after = AccelCardDriver(DEVICE)
    given_back = all_is_free(after)
    HOST.carry_out(after.close())
    say(
        "they come and go",
        f"{failed} fails, memory {'given back' if given_back else 'kept'}",
    )


def comes_late() -> None:
    """Have a user come in the middle of another's long run."""
    with users(1) as (eggs,):
        run = eggs.waits()
        time.sleep(UNDER_WAY)
        ham = AccelCardDriver(DEVICE)
        came = failure(lambda: HOST.carry_out(ham.enable()))
        HOST.carry_out(eggs.card.abort(run))
        eggs.how_it_ended(run)
        # The card looks at every channel before it runs this.
        eggs.job()
        enabled = HOST.carry_out(ham.enabled())
        HOST.carry_out(ham.enable())
        answer = HOST.carry_out(matrix_multiply(Card(ham)))
        HOST.carry_out(ham.close())
    say(
        "ham comes late",
        f"{came}, and is {'enabled' if enabled else 'not enabled'} later; "
        f"asking again, ham's job {verdict(answer, Y)}",
    )


def in_the_way() -> None:
    """Have one user's long run in the way of another that goes.

    It goes with a big buffer in a request that the card has not got to.
    """
    the_kernels_log()
    with users(CHANNELS) as (spam, eggs, _):
        run = eggs.waits()
        time.sleep(UNDER_WAY)
        big_and_unanswered(spam)
        started = time.monotonic()
        spam.close()
        in_time = time.monotonic() - started < SOON
        kept = not all_is_free(eggs.driver)
        full = failure(lambda: AccelCardDriver(DEVICE))
        said = the_kernels_log()
        say(
            "in the way",
            f"spam goes {'in time' if in_time else 'late'}, its memory "
            f"{'kept' if kept else 'freed'}, another file {full}",
        )
        say("the log says", "; ".join(said))
        HOST.carry_out(eggs.card.abort(run))
        eggs.how_it_ended(run)
        deadline = time.monotonic() + SOON
        after: list[str] = []
        while not after and time.monotonic() < deadline:
            time.sleep(0.1)
            after = the_kernels_log()
        given_back = all_is_free(eggs.driver)
        say("then it says", "; ".join(after))
        with users(1) as (newcomer,):
            say(
                "out of the way",
                f"memory {'given back' if given_back else 'kept'}, "
                f"channels {enabled_channels()}, "
                f"the newcomer's job {newcomer.job()}",
            )


def the_kernels_log() -> list[str]:
    """What the kernel has said of the card's channels since last asked."""
    said = subprocess.run(
        ["dmesg", "-c"], capture_output=True, text=True, check=True
    ).stdout
    return [
        line[line.index("the card has") :]
        for line in said.splitlines()
        if "the card has" in line
    ]


def all_is_free(driver: AccelCardDriver) -> bool:
    """Whether no buffer but small ones is held, as `driver`'s file finds."""
    try:
        buffer = driver.allocate(NEARLY_ALL)
    except OSError as error:
        if error.errno != errno.ENOMEM:
            raise
        return False
    driver.free(buffer)
    return True


def waiting(user: User) -> tuple[threading.Thread, list[str]]:
    """Have `user` wait for a response: who waits, and what it fails with."""
    ended: list[str] = []
    thread = threading.Thread(
        target=lambda: ended.append(
            failure(lambda: HOST.carry_out(user.driver.receive()))
        )
    )
    thread.start()
    time.sleep(UNDER_WAY)
    return thread, ended


def reset_by_a_user() -> None:
    """Have one user reset the card while another waits for an answer.

    The one who waits has the card's last channel: a reset is news for all.
    """
    scene = "eggs resets the card"
    with users(CHANNELS) as (eggs, *_, spam):
        spam.waits()
        thread, ended = waiting(spam)
        HOST.carry_out(eggs.card.reset())
        thread.join(SOON)
        say(
            scene,
            f"spam's wait {ended or 'goes on'}, eggs's job {eggs.job()}",
        )
        lost_and_found(scene, spam)


def written_beneath(scene: str, register: int, value: int) -> None:
    """Write a register of the card's beneath its users, and carry on."""
    with users(1) as (spam,):
        with SysfsFunction(ADDRESS) as card:
            card.write32(register, value)
        with users(1) as (newcomer,):
            say(scene, f"the newcomer's job {newcomer.job()}")
            lost_and_found(scene, spam)


def lost_and_found(scene: str, spam: User) -> None:
    """Say how spam's file is, whose channel was lost, and once enabled."""
    enabled = HOST.carry_out(spam.driver.enabled())
    sends = failure(lambda: ask(spam, accelerator_request.OPCODE_IDENTIFY))
    aborts = failure(lambda: HOST.carry_out(spam.driver.abort(1)))
    spam.enable()
    say(
        f"spam after {scene}",
        f"{'enabled' if enabled else 'not enabled'}, SEND {sends}, "
        f"ABORT {aborts}, enabled again its job {spam.job()}",
    )


@contextmanager
def no_loader() -> Iterator[None]:
    """Have the host without the file it boots the card's loader from."""
    away = LOADER.with_suffix(".away")
    LOADER.rename(away)
    try:
        yield
    finally:
        away.rename(LOADER)


def reset_with_no_loader() -> None:
    """Have one user reset a card whose host has lost its loader's file.

    For a card that boots from its host alone.
    """
    with users(2) as (spam, eggs):
        spam.waits()
        thread, ended = waiting(spam)
        with no_loader():
            reset = failed_boot(eggs)
        thread.join(SOON)
        say(
            "a reset with no loader",
            f"{reset}, spam's wait {ended or 'goes on'}",
        )
        HOST.carry_out(eggs.card.reset())
        say("a reset with one", f"eggs's job {eggs.job()}")


def failed_boot(user: User) -> str:
    """Reset the card, and say what its boot fails with."""
    try:
        HOST.carry_out(user.card.reset())
    except CardBootError as error:
        return type(error).__name__
    return "no error"


def the_card_was_reset() -> bool:
    """Whether the card has been reset since it was enabled.

    A reset forgets where its rings are, which a disabling does not.
    """
    with SysfsFunction(ADDRESS) as card:
        return not card.read32(accelerator_rings.REQUEST_SLOTS)


def unbound() -> None:
    """Take the driver away from the card and its users, and give it back."""
    with users(2) as (spam, eggs):
        spam.waits()
        thread, ended = waiting(spam)
        (DRIVER / "unbind").write_text(ADDRESS)
        thread.join(SOON)
        sends = failure(lambda: ask(eggs, accelerator_request.OPCODE_IDENTIFY))
        # The runtime's card would ask the driver, which has gone.
        for user in (spam, eggs):
            HOST.carry_out(user.driver.close())
    was_reset = the_card_was_reset()
    (DRIVER / "bind").write_text(ADDRESS)
    with users(1) as (newcomer,):
        say(
            "the driver goes",
            f"spam's wait {ended or 'goes on'}, eggs's SEND {sends}, "
            f"the card {'reset' if was_reset else 'not reset'}; "
            f"back again, the newcomer's job {newcomer.job()}",
        )


def unbound_from_its_one_user() -> None:
    """The same with one user, as a card with no data channels has."""
    spam = User()
    spam.waits()
    time.sleep(UNDER_WAY)
    (DRIVER / "unbind").write_text(ADDRESS)
    HOST.carry_out(spam.driver.close())
    was_reset = the_card_was_reset()
    (DRIVER / "bind").write_text(ADDRESS)
    with users(1) as (newcomer,):
        say(
            "the driver goes with a run under way",
            f"the card {'reset' if was_reset else 'not reset'}; "
            f"back again, the newcomer's job {newcomer.job()}",
        )


def by_the_runtime() -> None:
    """Have the runtime's `Card` open its users' channels itself."""
    card = open_card(DEVICE)
    spam = HOST.carry_out(card.open_channel())
    eggs = HOST.carry_out(card.open_channel())
    answers = [
        HOST.carry_out(
            channel.run(
                HOST.carry_out(channel.load(program)), input_, len(expected)
            )
        )
        == expected
        for channel, program, input_, expected in (
            (spam, matrices().image(), X, Y),
            (eggs, adding_ten(), FOUR, FOURTEEN),
        )
    ]
    try:
        HOST.carry_out(card.open_channel())
        third = "a channel"
    except NoChannel:
        third = "NoChannel"
    before = enabled_channels()
    HOST.carry_out(card.close())
    say(
        "by the runtime",
        f"jobs right {answers}, one more {third}, channels {before}, "
        f"and with the card closed {enabled_channels()}",
    )


def full_and_busy() -> None:
    """Ask a card for a channel when each is taken and a run never ends.

    By the runtime, both ways it has. The card answers nobody meanwhile, so
    neither may wait for it.
    """
    card = open_card(DEVICE)
    with users(CHANNELS - 1) as (spam, *_):
        spam.waits()
        time.sleep(UNDER_WAY)
        ways: dict[str, Callable[[], object]] = {
            "open_channel": lambda: HOST.carry_out(card.open_channel()),
            "open_card": lambda: open_card(DEVICE),
        }
        said = [f"{name} {how_soon(ask)}" for name, ask in ways.items()]
    HOST.carry_out(card.close())
    say("full and busy", ", ".join(said))


def how_soon(ask: Callable[[], object]) -> str:
    """The error that `ask` raises, and whether it did at once."""
    started = time.monotonic()
    try:
        ask()
    except (NoChannel, OSError) as error:
        at_once = time.monotonic() - started < SOON
        return f"{type(error).__name__} {'at once' if at_once else 'late'}"
    return "nothing"


#: The scenes, by the names they can be asked for by.
SCENES: dict[str, Callable[[], None]] = {
    "at_once": at_once,
    "its_own_interrupt": its_own_interrupt,
    "woken": woken,
    "one_too_many": one_too_many,
    "abort": abort,
    "anothers_program": anothers_program,
    "the_whole_cards": the_whole_cards,
    "killed": killed,
    "in_a_long_run": in_a_long_run,
    "come_and_go": come_and_go,
    "reset_by_a_user": reset_by_a_user,
    "reset_beneath": partial(
        written_beneath,
        "a reset beneath",
        accelerator_rings.RESET,
        accelerator_rings.RESET_CARD,
    ),
    "disabled_beneath": partial(
        written_beneath, "a disabling beneath", accelerator_rings.CONTROL, 0
    ),
    "unbound": unbound,
    "by_the_runtime": by_the_runtime,
}


#: And those that are asked for by name alone, as they are of other cards.
OTHERS: dict[str, Callable[[], None]] = {
    "reset_with_no_loader": reset_with_no_loader,
    "unbound_from_its_one_user": unbound_from_its_one_user,
    "held_up": held_up,
    "comes_late": comes_late,
    "in_the_way": in_the_way,
    "full_and_busy": full_and_busy,
    "from_before_activations": from_before_activations,
    "from_before_with_one_user": from_before_with_one_user,
    "refuses_to_say": refuses_to_say,
    "an_engine_each": an_engine_each,
    "anothers_activation": anothers_activation,
    "killed_with_activations": killed_with_activations,
    "activated_by_its_one_user": activated_by_its_one_user,
}


def play(
    scenes: dict[str, Callable[[], None]], others: dict[str, Callable[[], None]]
) -> None:
    """Play the scenes named, of `others` too, or all of `scenes`.

    They are named on the command line, or on the kernel's, which gives them
    to the guest's init: `SCENES="abort killed"`.
    """
    asked = sys.argv[1:] or os.environ.get("SCENES", "").split()
    for scene in asked or scenes:
        (scenes | others)[scene]()


if __name__ == "__main__":
    play(SCENES, OTHERS)
    print("guest: share: the end", flush=True)
