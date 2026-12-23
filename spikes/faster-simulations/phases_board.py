"""M45's model on a grid, with the head node saying when each part is done.

`socpuppet.boards.grid_model`'s board and its head node's script, but for a
line after the fabric is up, the programs are loaded, each token is
answered, and the programs are unloaded: `phases.py` reads the wall's time
and the simulated time of each.
"""

from socpuppet import collectives, transformer
from socpuppet.boards.grid import grid
from socpuppet.boards.scripted_host import say
from socpuppet.collectives import run_together


def grid_in_phases(board, *, rows, columns, card_image=None):
    """Describe the grid, with the script below for its head node."""
    grid(
        board,
        rows=rows,
        columns=columns,
        card_image=card_image,
        script=_answer,
    )


def _load(cards, images):
    """Load as this checkout's `transformer.answer` does.

    Side by side where it has `load_together`, and one by one where it has
    not, so the one script measures either.
    """
    if hasattr(collectives, "load_together"):
        return (yield from collectives.load_together(cards, images))
    handles = []
    for card, image in zip(cards, images, strict=True):
        handles.append((yield from card.load(image)))
    return handles


def _answer(cards, fabric, ids):
    yield from say("built")
    yield from fabric.bring_up(ids)
    yield from say("fabric up")
    programs = transformer.programs(
        "tensor parallel",
        transformer.Transformer(),
        ids,
        columns=fabric.columns,
    )
    images = [program.image() for program in programs]
    yield from say("programs made")
    handles = yield from _load(cards, images)
    yield from say(f"loaded {sum(map(len, images))} bytes")
    tokens = list(transformer.encode(transformer.PROMPT))
    for number in range(transformer.TOKENS):
        yield from run_together(
            cards,
            handles,
            [transformer.context(tokens)] * len(cards),
            [program.output_length for program in programs],
        )
        tokens.append(0)
        yield from say(f"token {number}")
    for card, handle in zip(cards, handles, strict=True):
        yield from card.unload(handle)
    yield from say("unloaded")
    yield from say("done")
