"""A model on the grid: its chips answer a prompt with a small transformer.

The board is `socpuppet.boards.grid`'s, chips in rows and columns and one
head node, and the work is the blade's: the small transformer of
`socpuppet.transformer`, split across every chip, answers `PROMPT` with
`TOKENS` letters, which are one card's. docs/grid.md has the story.

`split` is one of the blade's two:

- **"tensor parallel"**: every chip has a part of every layer. After each
  block the chips add their parts up along each row, and then down each
  column (`sp.Communicator`), so a chip sends to its neighbours alone. With
  `every_to_every`, they do it as a blade's cards do, as if any chip were
  as near as another, to compare what the links carry. Up to 64 chips.
- **"pipeline parallel"**: each chip has some of the four layers, so it is
  for a grid of two or four chips, and hands its activations on to the
  next one. ⚠️ On a 2 by 2 grid the chip after row 0's last is row 1's
  first, which is not its neighbour, so a third chip forwards.

The head node says, on its console, "head", `tokens ...`, the letters the
chips answered with, and then what every grid's says.
"""

import functools
from collections.abc import Sequence

from socpuppet import transformer
from socpuppet.accelerator_host import Card
from socpuppet.boards.grid import grid
from socpuppet.boards.scripted_host import say
from socpuppet.grid_fabric_manager import GridFabricManager
from socpuppet.ops import Steps
from socpuppet.placement import Board
from socpuppet.transformer import PROMPT, TOKENS, Split


def grid_model(
    board: Board,
    *,
    rows: int,
    columns: int,
    split: Split = "tensor parallel",
    every_to_every: bool = False,
    card_image: str | None = None,
    cache: bool = False,
) -> None:
    """Describe a grid of `rows` by `columns` chips that answers a prompt.

    `split` is how the model is shared out among them, and
    `every_to_every` has the chips of the tensor parallel split add their
    parts up with no regard for the grid. Each chip runs `card_image`, as
    `grid` has it. With `cache`, the chips keep a key-value cache
    (`socpuppet.transformer`): a run is one token's.
    """
    grid(
        board,
        rows=rows,
        columns=columns,
        card_image=card_image,
        script=functools.partial(
            _answer, split=split, every_to_every=every_to_every, cache=cache
        ),
    )


def _answer(
    cards: Sequence[Card],
    fabric: GridFabricManager,
    ids: Sequence[int],
    *,
    split: Split,
    every_to_every: bool,
    cache: bool,
) -> Steps[None]:
    """The head node's script: the prompt answered, and the answer said."""
    yield from fabric.bring_up(ids)
    answer = yield from transformer.answer(
        cards,
        transformer.programs(
            split,
            transformer.Transformer(),
            ids,
            columns=None if every_to_every else fabric.columns,
            cache=cache,
        ),
        transformer.encode(PROMPT),
        TOKENS,
        cache=cache,
    )
    yield from say(f"tokens {transformer.decode(answer)}")
