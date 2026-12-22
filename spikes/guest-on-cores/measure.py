"""How long the guest's cards take on one core and on several.

    uv run python spikes/guest-on-cores/measure.py small --runs 5
    uv run python spikes/guest-on-cores/measure.py vllm --runs 3

It boots the guests of tests/python/test_qemu_guest.py and
test_vllm_in_the_guest.py as those tests do, once for each layout of the
cards in turn, `--runs` times over, so that a change in what else the
machine does falls on every layout. OPENBLAS_NUM_THREADS=1 in the
environment keeps numpy, which does the cards' arithmetic, to one thread a
process: unset, each process has a thread for every core of the machine.

It prints each run as it ends, then a table of the medians, with each
figure's lowest and highest. Every run's tokens are checked.
"""

import argparse
import contextlib
import json
import os
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve()
REPO = HERE.parents[2]
sys.path[:0] = [
    str(HERE.parent),
    str(REPO / "python"),
    str(REPO / "tests/python"),
]

import test_qemu_guest as small  # noqa: E402
from socpuppet.boards import guest_accelerator as guest  # noqa: E402

FIRMWARE = os.environ.get("SOCPUPPET_FIRMWARE_DIR", REPO / "build" / "firmware")
IMAGE = Path(FIRMWARE) / small.IMAGE
#: Each layout, and what it is given: how many cores. "pumped" is the board
#: of the tests, in one process and with no placement; "own server" is
#: `guest_cards`; and "one server" is one_server.py's.
LAYOUTS = {
    "pumped": ("pumped", 1),
    "1": ("own server", 1),
    "2": ("own server", 2),
    "3": ("own server", 3),
    "5": ("own server", 5),
    "one server, 5": ("one server", 5),
}


@contextlib.contextmanager
def serving(layout, cores, directory, image, memory):
    """The cards served in `directory`: the board to pump, if any."""
    if layout == "pumped":
        board = guest.guest_accelerator(
            cards=4,
            firmware=None
            if image
            else [guest.scripted_firmware().script for _ in range(4)],
            scale_up=True,
            memory_size=memory,
        )
        board.platform.build()
        for card in board.cards if image else ():
            board.platform.load_elf(image, via=card.cpu.socket)
        guest.listen(board, directory)
        yield board
        return
    if layout == "own server":
        with guest.serve_in_a_process(
            directory,
            cards=4,
            card_image=image,
            scale_up=True,
            memory_size=memory,
            cores=cores,
        ):
            yield None
        return
    told, tell = os.pipe()
    server = subprocess.Popen(
        [
            sys.executable,
            str(HERE),
            "serve",
            directory,
            str(cores),
            str(memory),
            str(image or ""),
            str(tell),
        ],
        stdin=subprocess.PIPE,
        pass_fds=(tell,),
    )
    os.close(tell)
    try:
        with os.fdopen(told) as where:
            assert where.readline()
        yield None
    finally:
        server.stdin.close()
        server.wait(30)


def serve(directory, cores, memory, image, tell):
    """The process that serves the cards as one_server.py has them."""
    import one_server

    until = guest.UntilToldToStop()
    guest.run_on_cores(
        one_server.one_server,
        cores=int(cores),
        until=lambda _: until.told,
        far_ends=[until],
        once_loaded=lambda _: guest.tell_where([], int(tell)),
        directory=directory,
        cards=4,
        card_image=image or None,
        memory_size=int(memory),
    )


def run_small(board, sockets, directory):
    """Seconds the small guest takes from its fabric to each answer."""
    said = Stamped()
    small_said, _ = with_lines_in(
        said,
        lambda: small.run_the_small_guest(
            board, sockets, directory, program=small.ANSWERS_THE_PROMPT
        ),
    )
    assert set(small.answers(small_said).values()) == {
        small.python_host_s_answer()
    }, small_said
    at = [
        when
        for when, line in said.lines
        if line.startswith(("guest: fabric", "guest: tokens"))
    ]
    names = ("tensor parallel", "pipeline", "one card")
    return {
        name: after - before
        for name, before, after in zip(names, at, at[1:], strict=False)
    }


class Stamped:
    """The guest's lines, each with when it came."""

    def __init__(self):
        self.lines = []


def with_lines_in(stamped, run):
    """`run()`, with each line QEMU prints stamped as it is read."""
    popen = subprocess.Popen

    class Popen(popen):
        def __init__(self, *arguments, **options):
            super().__init__(*arguments, **options)
            if options.get("text"):
                self.stdout = self._stamp(self.stdout)

        @staticmethod
        def _stamp(lines):
            for line in lines:
                stamped.lines.append((time.monotonic(), line))
                yield line

    small.subprocess.Popen = Popen
    try:
        return run(), None
    finally:
        small.subprocess.Popen = popen


def run_vllm(board, sockets, directory):
    """Seconds vLLM's engine takes to start and to answer."""
    import test_vllm_in_the_guest as vllm

    run = vllm.run_the_vllm_guest(board, sockets, directory, vllm.STORIES42M)
    answer = vllm.answer(run)
    assert answer["tokens"] == vllm.REFERENCE
    (sent,) = vllm.writes_across_the_link(run)
    assert all(sent)
    return {
        "engine started": answer["started"],
        "answered": answer["answered"],
        "whole guest": run.wall,
    }


def one(which, name, firmware):
    """One run, in this process: its figures, as JSON."""
    layout, cores = LAYOUTS[name]
    image = IMAGE if firmware == "Zephyr" else None
    memory = guest.MEMORY_SIZE if which == "small" else 256 << 20
    with (
        tempfile.TemporaryDirectory(prefix="sp-") as directory,
        serving(layout, cores, directory, image, memory) as board,
    ):
        sockets = guest.sockets_in(directory, cards=4, scale_up=True)
        run = run_small if which == "small" else run_vllm
        print(json.dumps(run(board, sockets, directory)))


def main():
    """Run what the command line asks for, or the part of it a child does."""
    if sys.argv[1] == "serve":
        return serve(*sys.argv[2:])
    if sys.argv[1] == "one":
        return one(*sys.argv[2:])
    parser = argparse.ArgumentParser()
    parser.add_argument("which", choices=("small", "vllm"))
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--layouts", nargs="+", default=list(LAYOUTS))
    given = parser.parse_args()
    figures = {}
    for _ in range(given.runs):
        for firmware in ("stand-in", "Zephyr"):
            for name in given.layouts:
                done = subprocess.run(
                    [
                        sys.executable,
                        str(HERE),
                        "one",
                        given.which,
                        name,
                        firmware,
                    ],
                    stdout=subprocess.PIPE,
                    text=True,
                )
                if done.returncode:
                    print(f"{firmware} {name}: FAILED")
                    continue
                run = json.loads(done.stdout.splitlines()[-1])
                load = os.getloadavg()[0]
                print(f"{firmware} {name}: load {load:.0f} {run}", flush=True)
                for figure, seconds in run.items():
                    figures.setdefault((firmware, name), {}).setdefault(
                        figure, []
                    ).append(seconds)
    for (firmware, name), of in figures.items():
        print(
            f"| {firmware} | {name} | "
            + " | ".join(
                f"{statistics.median(all_):.2f} ({min(all_):.2f} to "
                f"{max(all_):.2f})"
                for all_ in of.values()
            )
            + " |"
        )


if __name__ == "__main__":
    main()
