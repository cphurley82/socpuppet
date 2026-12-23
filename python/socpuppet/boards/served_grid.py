"""🧦 A grid's cards, served from a process of their own to a head node.

`socpuppet.boards.guest_accelerator.guest_grid` describes the cards of a
grid, in rows and columns with no switch (docs/grid.md), each served at a
socket of its own. A program of this machine's own Python that is their
head node, a vfio-user client as QEMU is (`socpuppet.vfio_user`), needs
that simulation running beside it. `serve_a_grid_in_a_process` starts it,
or it is run by hand:

    python -m socpuppet.boards.served_grid /tmp/sp --rows 4 --columns 4

It builds the board, serves each card at a socket in the directory, card n
at `card<n>.sock`, row by row, says where, as a JSON list, and is pumped
until its standard input ends (Ctrl-D, or the program that started it
going), or it is sent SIGTERM or SIGINT (Ctrl-C) (`socpuppet.serving`).

⚠️ What it leaves out, which the blade's `serve_in_a_process` has: a card
is not reset by a line on its standard input, and no card boots from a ROM.
"""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Sequence

from socpuppet.boards.accelerator_card import MEMORY_SIZE, scripted_firmware
from socpuppet.boards.cpu_kit import load_firmware
from socpuppet.boards.guest_accelerator import guest_grid, listen
from socpuppet.pump import pump
from socpuppet.serving import ServingProcess, UntilToldToStop, tell_where


def serve_a_grid_in_a_process(
    directory: str | os.PathLike[str],
    *,
    rows: int,
    columns: int,
    card_image: str | os.PathLike[str] | None = None,
    memory_size: int = MEMORY_SIZE,
) -> ServingProcess:
    """Start a grid's simulation in a process of its own, serving its cards.

    It serves `rows` by `columns` cards at sockets in `directory`, row by
    row, with the Zephyr firmware `card_image` on each, or 🎭 with None the
    stand-in for it, each with `memory_size` bytes of memory (`guest_grid`).
    It returns once they are served. ⚠️ A socket's path is at most 107
    bytes, so keep `directory` short.
    """
    return ServingProcess.start(
        __name__,
        [
            os.fspath(directory),
            *("--rows", str(rows)),
            *("--columns", str(columns)),
            *(
                ("--card-image", os.fspath(card_image))
                if card_image is not None
                else ()
            ),
            *("--card-memory", str(memory_size)),
        ],
    )


def main(arguments: Sequence[str]) -> int:
    """Serve the grid until told to stop, as the module's docstring says."""
    parser = argparse.ArgumentParser(
        prog="python -m socpuppet.boards.served_grid",
        description="Serve the accelerator cards of a grid, each at a "
        "socket of its own, to a client of vfio-user that is their head "
        "node.",
    )
    parser.add_argument("directory", help="where the sockets are made")
    parser.add_argument("--rows", type=int, required=True)
    parser.add_argument("--columns", type=int, required=True)
    parser.add_argument(
        "--card-image",
        help="the Zephyr firmware's ELF file for every card; the stand-in "
        "for it if none",
    )
    parser.add_argument(
        "--card-memory",
        type=int,
        default=MEMORY_SIZE,
        help="each card's memory, in bytes",
    )
    parser.add_argument(
        "--tell",
        type=int,
        help="the descriptor to say where the sockets are on; standard "
        "output if none",
    )
    given = parser.parse_args(arguments)
    image = given.card_image
    board = guest_grid(
        rows=given.rows,
        columns=given.columns,
        firmware=(
            None
            if image
            else [
                scripted_firmware().script
                for _ in range(given.rows * given.columns)
            ]
        ),
        memory_size=given.card_memory,
    )
    board.platform.build()
    if image:
        for card in board.cards:
            load_firmware(board.platform, image, via=card.cpu.socket)
    until = UntilToldToStop()
    tell_where(listen(board, given.directory), given.tell)
    pump(
        board.platform,
        far_ends=[*board.far_ends, until],
        until=lambda: until.told,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
