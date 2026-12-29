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
them a token at a time, greedily.

🎓 Each program is written two ways, as a real model is run two ways.
Without a key-value cache, every run reads the whole context and works
every position out afresh, which is simple and wasteful: the tokens
before the new one have not changed. With one (`cache=True`), a run reads
one token and its position; each attention block keeps the keys and
values it worked out for the token, a row of its cache, and attends to
the rows so far. So a card holds something between runs, the cache, and
what crosses the link each run is one position's numbers, not the
context's. Every real inference stack does this.

⚠️ The cache is a card's program's memory: a card that is reset, or whose
program is loaded again, has lost it, and the host puts it back by
running the tokens so far through the cards again (`answer_with`).

⚠️ numpy is not one of socpuppet's own dependencies:
`pip install "socpuppet[numpy]"`.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Literal, NamedTuple

from socpuppet import tensor_operations
from socpuppet.accelerator_host import CardUser
from socpuppet.accelerator_program import Program, Tensor
from socpuppet.collectives import Communicator, load_together, run_together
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


def token_at(token: int, position: int) -> bytes:
    """A token and its position, as the input of a program with a cache.

    Two 32-bit integers. The run works the token out at `position`, keeps
    its keys and values in the cache's row for that position, and attends
    to the rows up to it.
    """
    return token.to_bytes(_BYTES, "little") + position.to_bytes(
        _BYTES, "little"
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
            tokens.append(_likeliest(self.logits(tokens)[len(tokens) - 1]))
        return tokens[len(prompt) :]

    # ---- Programs for the cards.

    def one_card(self, *, cache: bool = False) -> Program:
        """The model as one card's program: all of it.

        Its input is a `context`, and its output the logits, a row for each
        position. With `cache`, its input is a token and its position
        (`token_at`), and its output that position's logits: the keys and
        values of the positions before it are in the program's memory,
        from the runs before.
        """
        program = Program()
        x = _embedded(program, self, cache)
        everything = slice(None)
        for layer in self.layers:
            _attention_block(program, layer, x, everything)
            _feed_forward_block(program, layer, x, everything)
        program.output(_logits(program, self, x))
        return program

    def split_layer_by_layer(
        self,
        *,
        rank: int,
        ids: Sequence[int],
        columns: int | None = None,
        cache: bool = False,
    ) -> Program:
        """The program of card `rank` of `ids`, with a share of each layer.

        🎓 Tensor parallelism: each card has HEADS / len(ids) of each
        attention block's heads, up to a card for each, and as big a share
        of each feed-forward block's units, works out its part of each
        block, and the cards add their parts up across the link
        (`Communicator.all_reduce`) before the next block. `ids` are the
        cards' accelerator IDs, by rank, and `columns` how many are in a row
        of their grid, if they are on one. Every card works out the whole of
        the rest, and answers with the logits. With `cache`, each card
        keeps the keys and values of its own heads, and a run is one
        position's (`one_card`), so the parts the cards add up are one
        position's too.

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
        x = _embedded(program, self, cache)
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

    def split_as_a_pipeline(
        self, *, rank: int, ids: Sequence[int], cache: bool = False
    ) -> Program:
        """The program of card `rank` of `ids`, with some of the layers.

        🎓 A pipeline: the layers are shared out among the cards in order,
        and each card takes the activations from the card before it
        (`Communicator.receive`), runs its layers, and sends them on to the
        next. The first card also looks the tokens up, and the last works
        out the logits, which it answers with; the others answer with the
        activations they sent. With `cache`, each card keeps the keys
        and values of its own layers, and a run is one position's
        (`one_card`): so are the activations handed on.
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
            x = _embedded(program, self, cache)
        else:
            # Every card is given the same input, as `answer` gives it;
            # this one's activations come from the card before it instead.
            _, x = _given(program, cache)
            program.step(
                tensor_operations.COPY,
                [communicator.receive(x.activations.length, peer=rank - 1)],
                x.activations,
            )
        everything = slice(None)
        share = LAYERS // cards
        for layer in self.layers[rank * share : (rank + 1) * share]:
            _attention_block(program, layer, x, everything)
            _feed_forward_block(program, layer, x, everything)
        if rank + 1 < cards:
            communicator.send(x.activations, peer=rank + 1)
            program.output(x.activations)
        else:
            program.output(_logits(program, self, x))
        return program


def programs(
    split: Split,
    model: Transformer,
    ids: Sequence[int],
    *,
    columns: int | None = None,
    cache: bool = False,
) -> list[Program]:
    """🧵 Each card's program, by rank, for `model` split as `split` says.

    `ids` are the cards' accelerator IDs as the programs have them. On a
    grid, `columns` is how many cards are in a row, which shapes the
    tensor parallel split's all-reduces (`sp.Communicator`). A pipeline
    has none. With `cache`, each card keeps a key-value cache, and a run
    is one token's.
    """
    if split not in SPLITS:
        raise ValueError(
            f"The model was asked to be split {split!r}, and is split "
            f"{' or '.join(repr(each) for each in SPLITS)}."
        )
    if split == "tensor parallel":
        return [
            model.split_layer_by_layer(
                rank=rank, ids=ids, columns=columns, cache=cache
            )
            for rank in range(len(ids))
        ]
    return [
        model.split_as_a_pipeline(rank=rank, ids=ids, cache=cache)
        for rank in range(len(ids))
    ]


def answer(
    cards: Sequence[CardUser],
    programs: Sequence[Program],
    prompt: Sequence[int],
    count: int,
    *,
    cache: bool = False,
) -> Steps[list[int]]:
    """🧵 A host's steps: the `count` tokens the cards answer `prompt` with.

    `cards` may be channels of the cards' too (`sp.Card.open_channel`), for
    one of several users of them.
    It loads `programs`, one on each of `cards` and all at the same time
    (`load_together`), answers with them (`answer_with`), and unloads
    them. `cache` says whether the programs
    keep a key-value cache, as they were made.
    """
    handles = yield from load_together(
        cards, [program.image() for program in programs]
    )
    tokens = yield from answer_with(
        cards,
        handles,
        [program.output_length for program in programs],
        prompt,
        count,
        cache=cache,
    )
    for card, handle in zip(cards, handles, strict=True):
        yield from card.unload(handle)
    return tokens


def answer_with(
    cards: Sequence[CardUser],
    handles: Sequence[int],
    output_lengths: Sequence[int],
    prompt: Sequence[int],
    count: int,
    *,
    cache: bool = False,
    cached: int = 0,
) -> Steps[list[int]]:
    """🧵 `answer`, with the programs loaded already: `handles`, by rank.

    For each token it runs them together on the context so far
    (`run_together`), and takes the likeliest token at the next position
    from the last card's logits. `output_lengths` are the programs'.

    With `cache`, a run is one token's: it runs them once for each token
    of `prompt`, in order from position 0, which fills the cards' caches,
    and then once for each token it answers with but the last.

    💡 A request that was stopped part way is taken up again by giving
    the tokens so far as the prompt. `cached` is how many of them the
    cards' caches hold already, which are not run again: all but the last,
    if nothing was lost. With 0, every one is run through the cards
    again, which puts back a cache that a reset, or a program loaded
    again, lost; and with a `count` of 0 that is all it does.
    """
    if len(prompt) + count > CONTEXT:
        raise ValueError(
            f"The prompt's {len(prompt)} tokens and the {count} asked for "
            f"are more than the {CONTEXT} positions the model reads at "
            "once: ask for fewer tokens, or give a shorter prompt."
        )
    if cache:
        return (
            yield from _answer_from_a_cache(
                cards, handles, output_lengths, prompt, count, cached
            )
        )
    tokens = list(prompt)
    for _ in range(count):
        outputs = yield from run_together(
            cards, handles, [context(tokens)] * len(cards), output_lengths
        )
        tokens.append(next_token(outputs[-1], after=tokens))
    return tokens[len(prompt) :]


def _answer_from_a_cache(
    cards: Sequence[CardUser],
    handles: Sequence[int],
    output_lengths: Sequence[int],
    prompt: Sequence[int],
    count: int,
    cached: int,
) -> Steps[list[int]]:
    """`answer_with`, of programs that keep a cache: a run for each token."""
    if not 0 <= cached < max(len(prompt), 1):
        raise ValueError(
            f"The cards' caches were said to hold {cached} of the prompt's "
            f"{len(prompt)} tokens, and the last one at least is still to "
            "be run: its logits say the next token."
        )
    np = _numpy()
    tokens = list(prompt)
    # Every token goes in at its position, but the last the cards answer
    # with; a token that is the last so far says the next.
    for position in range(cached, len(prompt) + count - 1):
        outputs = yield from run_together(
            cards,
            handles,
            [token_at(tokens[position], position)] * len(cards),
            output_lengths,
        )
        if position + 1 == len(tokens):
            tokens.append(_likeliest(np.frombuffer(outputs[-1], dtype=_FLOAT)))
    return tokens[len(prompt) :]


def next_token(output: bytes, *, after: Sequence[int]) -> int:
    """The likeliest token to follow `after`, from a run on its `context`.

    `output` is the run's: the logits of every position.
    """
    logits = (
        _numpy()
        .frombuffer(output, dtype=_FLOAT)
        .reshape(CONTEXT, len(VOCABULARY))
    )
    return _likeliest(logits[len(after) - 1])


def next_input(tokens: Sequence[int], *, cache: bool) -> bytes:
    """What the cards' next run is given, after `tokens`: prompt and answer.

    The whole context so far, or with a cache its last token and that
    token's position, the ones before it being in the cards' caches.
    """
    if cache:
        return token_at(tokens[-1], len(tokens) - 1)
    return context(tokens)


# ---- The pieces of a program, each a few of the engine's steps.

#: What adds up the cards' parts of a block, or nothing for a card that
#: works the block out whole.
type _Combine = Callable[[Tensor], Tensor] | None


def _share(whole: int, number: int, of: int) -> slice:
    """The share `number` of `whole` things shared out evenly among `of`."""
    each = whole // of
    return slice(number * each, (number + 1) * each)


class _Run(NamedTuple):
    """What a run of a program works on.

    `activations` is what goes through the layers: a row of WIDTH numbers
    for each of the run's positions, which are the whole context's, or
    with a cache the one position that `position` names, a 32-bit integer
    of the input.
    """

    activations: Tensor
    position: Tensor | None

    @property
    def rows(self) -> int:
        """How many positions a run works out: CONTEXT, or with a cache 1."""
        return CONTEXT if self.position is None else 1


def _given(program: Program, cache: bool) -> tuple[Tensor, _Run]:
    """The program's input: its tokens, and room for their activations.

    The input is a `context`, or with a cache a token and its position
    (`token_at`).
    """
    if not cache:
        tokens = program.input(CONTEXT * _BYTES)
        return tokens, _Run(program.scratch(CONTEXT * WIDTH * _BYTES), None)
    given = program.input(2 * _BYTES)
    return program.part(given, 0, _BYTES), _Run(
        program.scratch(WIDTH * _BYTES), program.part(given, _BYTES, _BYTES)
    )


def _embedded(program: Program, model: Transformer, cache: bool) -> _Run:
    """Steps that look the input's tokens up: the activations they make.

    With a cache, the one token's, and its position's row of the
    positions' table.
    """
    tokens, x = _given(program, cache)
    program.step(
        tensor_operations.GATHER,
        [program.constant(model.embedding), tokens],
        x.activations,
        parameters=(len(VOCABULARY), WIDTH),
    )
    every_position = program.constant(model.positions)
    if x.position is None:
        at = every_position
    else:
        at = program.scratch(WIDTH * _BYTES)
        program.step(
            tensor_operations.GATHER,
            [every_position, x.position],
            at,
            parameters=(CONTEXT, WIDTH),
        )
    program.step(
        tensor_operations.ADD,
        [x.activations, at],
        x.activations,
        parameters=(x.rows, WIDTH),
    )
    return x


def _attention_block(
    program: Program,
    layer: Layer,
    x: _Run,
    heads: slice,
    outputs: slice = slice(None),
    combine: _Combine = None,
) -> None:
    """Steps that add the attention block's answer to `x`.

    `heads` is which columns of the queries', keys' and values' weights
    this card has, and which rows of the output's: whole heads. `outputs`
    is which columns of the answer its part has; it has 0s in the others,
    which are for the cards it shares its heads with.

    With a cache, the block keeps the position's keys and values for its
    heads in a row of the cache, a tensor of the program's that outlasts
    the run, and the position attends to the rows up to its own.
    """
    h = _normalized(program, x, layer.attention_norm)
    width = layer.query[:, heads].shape[1]
    projected = []
    for weights in (layer.query, layer.key, layer.value):
        projection = program.scratch(x.rows * width * _BYTES)
        program.step(
            tensor_operations.MATMUL,
            [h, program.constant(weights[:, heads].copy())],
            projection,
            parameters=(x.rows, WIDTH, width),
        )
        projected.append(projection)
    mixed = program.scratch(x.rows * width * _BYTES)
    shape = (CONTEXT, width // HEAD_SIZE, HEAD_SIZE)
    if x.position is None:
        program.step(
            tensor_operations.ATTENTION, projected, mixed, parameters=shape
        )
    else:
        queries, keys, values = projected
        # 💡 A step has three operands at most, and this attention needs
        # the queries, the keys, the values and the position: so a row of
        # the cache is a position's keys and then its values.
        row = program.scratch(2 * width * _BYTES)
        program.step(
            tensor_operations.CONCATENATE,
            [keys, values],
            row,
            parameters=(1, width, width),
        )
        cache = program.scratch(CONTEXT * row.length)
        program.step(
            tensor_operations.SCATTER,
            [cache, row, x.position],
            cache,
            parameters=(CONTEXT, 2 * width),
        )
        program.step(
            tensor_operations.CACHED_ATTENTION,
            [queries, cache, x.position],
            mixed,
            parameters=shape,
        )
    out = _numpy().zeros_like(layer.out[heads])
    out[:, outputs] = layer.out[heads, outputs]
    part = program.scratch(x.rows * WIDTH * _BYTES)
    program.step(
        tensor_operations.MATMUL,
        [mixed, program.constant(out)],
        part,
        parameters=(x.rows, width, WIDTH),
    )
    _add_to(program, x, part, combine)


def _feed_forward_block(
    program: Program,
    layer: Layer,
    x: _Run,
    units: slice,
    combine: _Combine = None,
) -> None:
    """Steps that add the feed-forward block's answer to `x`.

    `units` is which of its units this card has: columns of the first
    multiply's weights, and rows of the second's.
    """
    h = _normalized(program, x, layer.feed_forward_norm)
    width = layer.up[:, units].shape[1]
    hidden = program.scratch(x.rows * width * _BYTES)
    program.step(
        tensor_operations.MATMUL,
        [h, program.constant(layer.up[:, units].copy())],
        hidden,
        parameters=(x.rows, WIDTH, width),
    )
    program.step(tensor_operations.RELU, [hidden], hidden)
    part = program.scratch(x.rows * WIDTH * _BYTES)
    program.step(
        tensor_operations.MATMUL,
        [hidden, program.constant(layer.down[units].copy())],
        part,
        parameters=(x.rows, width, WIDTH),
    )
    _add_to(program, x, part, combine)


def _add_to(program: Program, x: _Run, part: Tensor, combine: _Combine) -> None:
    """A step that adds a block's answer, `part`, to `x`.

    If the block is in parts across the cards, `combine` adds them up
    first.
    """
    program.step(
        tensor_operations.ADD,
        [x.activations, part if combine is None else combine(part)],
        x.activations,
        parameters=(x.rows, WIDTH),
    )


def _normalized(program: Program, x: _Run, scale: Floats) -> Tensor:
    """A step that normalizes `x`, into a tensor of its own."""
    h = program.scratch(x.activations.length)
    program.step(
        tensor_operations.RMS_NORM,
        [x.activations, program.constant(scale)],
        h,
        parameters=(x.rows, WIDTH),
    )
    return h


def _logits(program: Program, model: Transformer, x: _Run) -> Tensor:
    """Steps that work the logits out from the last layer's activations."""
    logits = program.scratch(x.rows * len(VOCABULARY) * _BYTES)
    program.step(
        tensor_operations.MATMUL,
        [
            _normalized(program, x, model.final_norm),
            program.constant(model.unembedding),
        ],
        logits,
        parameters=(x.rows, WIDTH, len(VOCABULARY)),
    )
    return logits


def _rms_norm(x: Floats, scale: Floats) -> Floats:
    np = _numpy()
    mean_square = (x * x).mean(axis=1, keepdims=True)
    epsilon = np.float32(tensor_operations.RMS_NORM_EPSILON)
    return x / np.sqrt(mean_square + epsilon) * scale  # type: ignore[no-any-return]


def _likeliest(logits: Floats) -> int:
    """The likeliest token to come next, from a position's logits."""
    return int(logits.argmax())


#: numpy, or an error that says how to install it.
_numpy = tensor_operations._numpy
