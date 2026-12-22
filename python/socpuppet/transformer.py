"""🧵 A small transformer of ours: the blade's workload, in numpy.

🎓 A transformer is the kind of network a large language model is: it
reads a run of tokens (here, letters) and gives, for each position, how
likely each token is to come next. This one is a decoder of Llama's
shape, made as small as a test can bear: four layers, each an attention
block and a feed-forward block, with a root mean square normalization
before each. Its weights come from a seed, not from training, so what it
says is nonsense; but it says the same nonsense every time, which is
what a test needs.

It is here three ways, and each must answer a prompt with the same
tokens:

- `Transformer.generate`: plain numpy, with no simulator at all.
- `Transformer.one_card`: a program for one accelerator card
  (`sp.Program`), the steps of the card's tensor engine.
- Split across several cards, the two ways deployments split a model:
  `split_layer_by_layer`, where each card holds a share of every layer
  and the cards add up their parts across the scale-up link after every
  block (tensor parallelism, as vLLM does it), and `split_as_a_pipeline`,
  where each card holds some of the layers and hands its activations on to
  the next. The collectives are `sp.Communicator`'s.

`answer` is the host's side: it loads a program on each card, and runs
them a token at a time, each step on the whole context, greedily.

⚠️ numpy is not one of socpuppet's own dependencies:
`pip install "socpuppet[numpy]"`.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Literal, NamedTuple

from socpuppet import tensor_operations
from socpuppet.accelerator_host import Card
from socpuppet.accelerator_program import Program, Tensor
from socpuppet.collectives import Communicator, run_together
from socpuppet.ops import Steps

if TYPE_CHECKING:
    import numpy
    from numpy.typing import NDArray

    #: A matrix, or a row, of 32-bit floats.
    Floats = NDArray[numpy.float32]

#: The tokens it knows: a space, the letters, and a little punctuation.
#: A token is a letter's place in this.
VOCABULARY = " abcdefghijklmnopqrstuvwxyz.,!?'"
#: How many tokens it reads at once: its prompt and its answer together.
CONTEXT = 32
#: How many numbers stand for a token as it goes through the layers.
WIDTH = 32
#: How many heads each attention block has, and how many numbers each.
HEADS = 4
HEAD_SIZE = WIDTH // HEADS
#: How many units the feed-forward block has between its two multiplies.
FEED_FORWARD = 64
LAYERS = 4
#: The seed its weights come from, unless it is given another.
SEED = 1975
#: What a host asks the cards, and how many tokens they answer with.
PROMPT = "the puppet show begins"
TOKENS = 8
#: The two ways the model is split across the cards: layer by layer, or
#: as a pipeline.
type Split = Literal["tensor parallel", "pipeline parallel"]
SPLITS: tuple[Split, ...] = ("tensor parallel", "pipeline parallel")

#: A 32-bit float and a 32-bit integer, little-endian, as the card keeps
#: them, and how many bytes each is.
_FLOAT = "<f4"
_INDEX = "<i4"
_BYTES = 4


class Layer(NamedTuple):
    """One layer's weights: an attention block, then a feed-forward one."""

    attention_norm: Floats
    #: The queries', keys' and values' weights, and the output's: each
    #: head's are a slice of HEAD_SIZE columns (rows, for the output's).
    query: Floats
    key: Floats
    value: Floats
    out: Floats
    feed_forward_norm: Floats
    #: The feed-forward block's two multiplies: up to FEED_FORWARD units,
    #: and back down to WIDTH.
    up: Floats
    down: Floats


def encode(text: str) -> list[int]:
    """`text` as tokens: each letter's place in the vocabulary."""
    return [VOCABULARY.index(letter) for letter in text]


def decode(tokens: Sequence[int]) -> str:
    """The letters `tokens` stand for."""
    return "".join(VOCABULARY[token] for token in tokens)


def context(tokens: Sequence[int]) -> bytes:
    """`tokens` as a program's input: CONTEXT 32-bit integers.

    The positions after the tokens are 0s, which the causal attention keeps
    from reaching the positions before them.
    """
    return b"".join(
        token.to_bytes(_BYTES, "little")
        for token in [*tokens, *[0] * (CONTEXT - len(tokens))]
    )


class Transformer:
    """🧵 The small transformer, its weights made from `seed`."""

    def __init__(self, seed: int = SEED) -> None:
        np = _numpy()
        rng = np.random.default_rng(seed)

        def weights(rows: int, columns: int) -> Floats:
            # Scaled so that a multiply keeps its numbers about the size
            # they were.
            made: Floats = rng.standard_normal(
                (rows, columns), dtype=np.float32
            ) / np.float32(np.sqrt(rows))
            return made

        def norm() -> Floats:
            made: Floats = np.float32(1) + np.float32(
                0.1
            ) * rng.standard_normal(WIDTH, dtype=np.float32)
            return made

        self.embedding = rng.standard_normal(
            (len(VOCABULARY), WIDTH), dtype=np.float32
        )
        self.positions = np.float32(0.1) * rng.standard_normal(
            (CONTEXT, WIDTH), dtype=np.float32
        )
        self.layers = [
            Layer(
                attention_norm=norm(),
                query=weights(WIDTH, WIDTH),
                key=weights(WIDTH, WIDTH),
                value=weights(WIDTH, WIDTH),
                out=weights(WIDTH, WIDTH),
                feed_forward_norm=norm(),
                up=weights(WIDTH, FEED_FORWARD),
                down=weights(FEED_FORWARD, WIDTH),
            )
            for _ in range(LAYERS)
        ]
        self.final_norm = norm()
        self.unembedding = weights(WIDTH, len(VOCABULARY))

    # ---- In numpy, with no simulator.

    def logits(self, tokens: Sequence[int]) -> Floats:
        """How likely each token is to come next, at each position.

        A row for each of the CONTEXT positions, worked out by numpy alone
        from `tokens` and the 0s after them.
        """
        np = _numpy()
        x = self.embedding[np.frombuffer(context(tokens), dtype=_INDEX)]
        x = x + self.positions
        for layer in self.layers:
            h = _rms_norm(x, layer.attention_norm)
            queries, keys, values = (
                (h @ weights).reshape(CONTEXT, HEADS, HEAD_SIZE)
                for weights in (layer.query, layer.key, layer.value)
            )
            scores = np.einsum("phs,qhs->hpq", queries, keys) / np.sqrt(
                np.float32(HEAD_SIZE)
            )
            later = np.triu(np.ones((CONTEXT, CONTEXT), dtype=bool), k=1)
            scores = np.where(later, -np.inf, scores)
            weights = np.exp(scores - scores.max(axis=2, keepdims=True))
            weights = weights / weights.sum(axis=2, keepdims=True)
            mixed = np.einsum("hpq,qhs->phs", weights, values)
            x = x + mixed.reshape(CONTEXT, WIDTH) @ layer.out
            h = _rms_norm(x, layer.feed_forward_norm)
            x = x + np.maximum(h @ layer.up, 0) @ layer.down
        logits: Floats = _rms_norm(x, self.final_norm) @ self.unembedding
        return logits

    def generate(self, prompt: Sequence[int], count: int) -> list[int]:
        """The `count` tokens numpy answers `prompt` with, greedily.

        Each is the likeliest at the position after the tokens before it.
        """
        tokens = list(prompt)
        for _ in range(count):
            tokens.append(_likeliest(self.logits(tokens), len(tokens)))
        return tokens[len(prompt) :]

    # ---- Programs for the cards.

    def one_card(self) -> Program:
        """The model as one card's program: all of it.

        Its input is a `context`, and its output the logits, a row for each
        position.
        """
        program = Program()
        x = _embedded(program, self)
        everything = slice(None)
        for layer in self.layers:
            _attention_block(program, layer, x, everything)
            _feed_forward_block(program, layer, x, everything)
        program.output(_logits(program, self, x))
        return program

    def split_layer_by_layer(
        self, *, rank: int, ids: Sequence[int], columns: int | None = None
    ) -> Program:
        """The program of card `rank` of `ids`, with a share of each layer.

        🎓 Tensor parallelism: each card has HEADS / len(ids) of each
        attention block's heads, up to a card for each, and as big a share
        of each feed-forward block's units, works out its part of each
        block, and the cards add their parts up across the link
        (`Communicator.all_reduce`) before the next block. `ids` are the
        cards' accelerator IDs, by rank, and `columns` how many are in a row
        of their grid, if they are on one. Every card works out the whole of
        the rest, and answers with the logits.

        With more cards than heads, several share one: each works the whole
        head out, and its part has 0s for all but its share of the columns
        of what the head adds to the activations, so that the sum counts
        each once. ⚠️ That saves a card none of the head's work, and it
        sends as much. 🎓 vLLM refuses more cards than heads, and a
        deployment with more splits the model as a pipeline too.
        """
        cards = len(ids)
        if (HEADS % cards and cards % HEADS) or FEED_FORWARD % cards:
            raise ValueError(
                f"The model was asked to be split across {cards} cards, and "
                f"its {HEADS} heads and {FEED_FORWARD} units of each block "
                "are shared out evenly: split it across 2, 4, 8, 16, 32 or "
                "64 cards."
            )
        program = Program()
        communicator = Communicator(
            program, rank=rank, ids=ids, columns=columns
        )
        x = _embedded(program, self)
        sharing = max(1, cards // HEADS)
        heads = _share(HEADS * HEAD_SIZE, rank // sharing, cards // sharing)
        outputs = _share(WIDTH, rank % sharing, sharing)
        units = _share(FEED_FORWARD, rank, cards)
        for layer in self.layers:
            _attention_block(
                program,
                layer,
                x,
                heads,
                outputs=outputs,
                combine=communicator.all_reduce,
            )
            _feed_forward_block(
                program, layer, x, units, combine=communicator.all_reduce
            )
        program.output(_logits(program, self, x))
        return program

    def split_as_a_pipeline(self, *, rank: int, ids: Sequence[int]) -> Program:
        """The program of card `rank` of `ids`, with some of the layers.

        🎓 A pipeline: the layers are shared out among the cards in order,
        and each card takes the activations from the card before it
        (`Communicator.receive`), runs its layers, and sends them on to the
        next. The first card also looks the tokens up, and the last works
        out the logits, which it answers with; the others answer with the
        activations they sent.
        """
        cards = len(ids)
        if LAYERS % cards:
            raise ValueError(
                f"The model was asked to be split across {cards} cards, and "
                f"its {LAYERS} layers are shared out evenly: split it across "
                "2 or 4 cards."
            )
        program = Program()
        communicator = Communicator(program, rank=rank, ids=ids)
        if rank == 0:
            x = _embedded(program, self)
        else:
            # Every card is given the context, as `answer` gives it; this
            # one's activations come from the card before it instead.
            program.input(CONTEXT * _BYTES)
            x = program.scratch(CONTEXT * WIDTH * _BYTES)
            program.step(
                tensor_operations.COPY,
                [communicator.receive(x.length, peer=rank - 1)],
                x,
            )
        everything = slice(None)
        share = LAYERS // cards
        for layer in self.layers[rank * share : (rank + 1) * share]:
            _attention_block(program, layer, x, everything)
            _feed_forward_block(program, layer, x, everything)
        if rank + 1 < cards:
            communicator.send(x, peer=rank + 1)
            program.output(x)
        else:
            program.output(_logits(program, self, x))
        return program


def programs(
    split: Split,
    model: Transformer,
    ids: Sequence[int],
    *,
    columns: int | None = None,
) -> list[Program]:
    """🧵 Each card's program, by rank, for `model` split as `split` says.

    `ids` are the cards' accelerator IDs as the programs have them. On a
    grid, `columns` is how many cards are in a row, which shapes the
    tensor parallel split's all-reduces (`sp.Communicator`). A pipeline
    has none.
    """
    if split not in SPLITS:
        raise ValueError(
            f"The model was asked to be split {split!r}, and is split "
            f"{' or '.join(repr(each) for each in SPLITS)}."
        )
    if split == "tensor parallel":
        return [
            model.split_layer_by_layer(rank=rank, ids=ids, columns=columns)
            for rank in range(len(ids))
        ]
    return [
        model.split_as_a_pipeline(rank=rank, ids=ids)
        for rank in range(len(ids))
    ]


def answer(
    cards: Sequence[Card],
    programs: Sequence[Program],
    prompt: Sequence[int],
    count: int,
) -> Steps[list[int]]:
    """🧵 A host's steps: the `count` tokens the cards answer `prompt` with.

    It loads `programs`, one on each of `cards`, answers with them
    (`answer_with`), and unloads them.
    """
    handles = []
    for card, program in zip(cards, programs, strict=True):
        handles.append((yield from card.load(program.image())))
    tokens = yield from answer_with(
        cards,
        handles,
        [program.output_length for program in programs],
        prompt,
        count,
    )
    for card, handle in zip(cards, handles, strict=True):
        yield from card.unload(handle)
    return tokens


def answer_with(
    cards: Sequence[Card],
    handles: Sequence[int],
    output_lengths: Sequence[int],
    prompt: Sequence[int],
    count: int,
) -> Steps[list[int]]:
    """🧵 `answer`, with the programs loaded already: `handles`, by rank.

    For each token it runs them together on the context so far
    (`run_together`), and takes the likeliest token at the next position
    from the last card's logits. `output_lengths` are the programs'.
    """
    tokens = list(prompt)
    for _ in range(count):
        outputs = yield from run_together(
            cards, handles, [context(tokens)] * len(cards), output_lengths
        )
        np = _numpy()
        logits = np.frombuffer(outputs[-1], dtype=_FLOAT).reshape(
            CONTEXT, len(VOCABULARY)
        )
        tokens.append(_likeliest(logits, len(tokens)))
    return tokens[len(prompt) :]


# ---- The pieces of a program, each a few of the engine's steps.

#: What adds up the cards' parts of a block, or nothing for a card that
#: works the block out whole.
type _Combine = Callable[[Tensor], Tensor] | None


def _share(whole: int, number: int, of: int) -> slice:
    """The share `number` of `whole` things shared out evenly among `of`."""
    each = whole // of
    return slice(number * each, (number + 1) * each)


def _embedded(program: Program, model: Transformer) -> Tensor:
    """Steps that look the input's tokens up: the activations they make."""
    tokens = program.input(CONTEXT * _BYTES)
    x = program.scratch(CONTEXT * WIDTH * _BYTES)
    program.step(
        tensor_operations.GATHER,
        [program.constant(model.embedding), tokens],
        x,
        parameters=(len(VOCABULARY), WIDTH),
    )
    program.step(
        tensor_operations.ADD,
        [x, program.constant(model.positions)],
        x,
        parameters=(CONTEXT, WIDTH),
    )
    return x


def _attention_block(
    program: Program,
    layer: Layer,
    x: Tensor,
    heads: slice,
    outputs: slice = slice(None),
    combine: _Combine = None,
) -> None:
    """Steps that add the attention block's answer to `x`.

    `heads` is which columns of the queries', keys' and values' weights
    this card has, and which rows of the output's: whole heads. `outputs`
    is which columns of the answer its part has; it has 0s in the others,
    which are for the cards it shares its heads with.
    """
    h = _normalized(program, x, layer.attention_norm)
    width = layer.query[:, heads].shape[1]
    projected = []
    for weights in (layer.query, layer.key, layer.value):
        projection = program.scratch(CONTEXT * width * _BYTES)
        program.step(
            tensor_operations.MATMUL,
            [h, program.constant(weights[:, heads].copy())],
            projection,
            parameters=(CONTEXT, WIDTH, width),
        )
        projected.append(projection)
    mixed = program.scratch(CONTEXT * width * _BYTES)
    program.step(
        tensor_operations.ATTENTION,
        projected,
        mixed,
        parameters=(CONTEXT, width // HEAD_SIZE, HEAD_SIZE),
    )
    out = _numpy().zeros_like(layer.out[heads])
    out[:, outputs] = layer.out[heads, outputs]
    part = program.scratch(CONTEXT * WIDTH * _BYTES)
    program.step(
        tensor_operations.MATMUL,
        [mixed, program.constant(out)],
        part,
        parameters=(CONTEXT, width, WIDTH),
    )
    _add_to(program, x, part, combine)


def _feed_forward_block(
    program: Program,
    layer: Layer,
    x: Tensor,
    units: slice,
    combine: _Combine = None,
) -> None:
    """Steps that add the feed-forward block's answer to `x`.

    `units` is which of its units this card has: columns of the first
    multiply's weights, and rows of the second's.
    """
    h = _normalized(program, x, layer.feed_forward_norm)
    width = layer.up[:, units].shape[1]
    hidden = program.scratch(CONTEXT * width * _BYTES)
    program.step(
        tensor_operations.MATMUL,
        [h, program.constant(layer.up[:, units].copy())],
        hidden,
        parameters=(CONTEXT, WIDTH, width),
    )
    program.step(tensor_operations.RELU, [hidden], hidden)
    part = program.scratch(CONTEXT * WIDTH * _BYTES)
    program.step(
        tensor_operations.MATMUL,
        [hidden, program.constant(layer.down[units].copy())],
        part,
        parameters=(CONTEXT, width, WIDTH),
    )
    _add_to(program, x, part, combine)


def _add_to(
    program: Program, x: Tensor, part: Tensor, combine: _Combine
) -> None:
    """A step that adds a block's answer, `part`, to `x`.

    If the block is in parts across the cards, `combine` adds them up
    first.
    """
    program.step(
        tensor_operations.ADD,
        [x, part if combine is None else combine(part)],
        x,
        parameters=(CONTEXT, WIDTH),
    )


def _normalized(program: Program, x: Tensor, scale: Floats) -> Tensor:
    """A step that normalizes `x`, into a tensor of its own."""
    h = program.scratch(x.length)
    program.step(
        tensor_operations.RMS_NORM,
        [x, program.constant(scale)],
        h,
        parameters=(CONTEXT, WIDTH),
    )
    return h


def _logits(program: Program, model: Transformer, x: Tensor) -> Tensor:
    """Steps that work the logits out from the last layer's activations."""
    logits = program.scratch(CONTEXT * len(VOCABULARY) * _BYTES)
    program.step(
        tensor_operations.MATMUL,
        [
            _normalized(program, x, model.final_norm),
            program.constant(model.unembedding),
        ],
        logits,
        parameters=(CONTEXT, WIDTH, len(VOCABULARY)),
    )
    return logits


def _rms_norm(x: Floats, scale: Floats) -> Floats:
    np = _numpy()
    mean_square = (x * x).mean(axis=1, keepdims=True)
    epsilon = np.float32(tensor_operations.RMS_NORM_EPSILON)
    return x / np.sqrt(mean_square + epsilon) * scale  # type: ignore[no-any-return]


def _likeliest(logits: Floats, position: int) -> int:
    """The likeliest token at `position`, from the row before it."""
    return int(logits[position - 1].argmax())


#: numpy, or an error that says how to install it.
_numpy = tensor_operations._numpy
