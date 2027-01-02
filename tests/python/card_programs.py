"""Small programs for the accelerator card's tests, by what each is for."""

import struct

import socpuppet as sp
from socpuppet import tensor_operations

FLOAT = 4


def adding(number):
    """The image of a program that answers a float with `number` more."""
    program = sp.Program()
    x = program.input(FLOAT)
    more = program.constant(struct.pack("<f", number))
    y = program.scratch(FLOAT)
    program.step(tensor_operations.ADD, [x, more], y, parameters=(1, 1))
    program.output(y)
    return program.image()


def take_an_engine_of(card):
    """Steps in which `card` sets an engine aside for a program of its user's,
    who keeps it."""
    handle = yield from card.load(adding(1))
    yield from card.activate(handle)


def adding_up():
    """The image of a program that answers with the sum of every float that
    its runs were given since it was loaded, which it keeps in its memory."""
    program = sp.Program()
    x = program.input(FLOAT)
    total = program.constant(bytes(FLOAT))
    program.step(tensor_operations.ADD, [total, x], total, parameters=(1, 1))
    program.output(total)
    return program.image()


def taking(memory):
    """The image of a program that takes `memory` bytes of the card's, and a
    little for itself."""
    program = sp.Program()
    x = program.input(FLOAT)
    program.step(tensor_operations.RELU, [x], x)
    program.output(x)
    program.scratch(memory)
    return program.image()


def exporting(length=16):
    """A program that exports `length` bytes of its memory, 16 unless
    told."""
    program = sp.Program()
    x = program.input(16)
    program.export(length)
    program.step(tensor_operations.RELU, [x], x)
    program.output(x)
    return program


def of_steps(count, *, exports=0):
    """The image of a program of `count` steps, which `exports` so many bytes
    of its memory."""
    program = sp.Program()
    if exports:
        program.export(exports)
    x = program.input(16)
    for _ in range(count):
        program.step(tensor_operations.RELU, [x], x)
    program.output(x)
    return program.image()


def waiting_for_nobody(*, at_step=0):
    """The image of a program that waits for a word of its export that no
    card adds to, at its first step unless told: a run of it ends only if it
    is stopped. Its input and its output are 16 bytes each."""
    program = sp.Program()
    x = program.input(16)
    for _ in range(at_step):
        program.step(tensor_operations.RELU, [x], x)
    exported = program.export(16)
    program.wait_for(
        program.part(exported, 0, 4), at_least=1, seen=program.scratch(4)
    )
    program.output(x)
    return program.image()


def waiting_for_a_word(number):
    """The image of a program that answers a float with `number` more, once a
    word of its own is 1, which its first step waits for. It exports nothing,
    so a card can hold several, and no other card can write the word: a test
    does, as a debugger."""
    program = sp.Program()
    x = program.input(FLOAT)
    word = program.constant(bytes(4))
    more = program.constant(struct.pack("<f", number))
    y = program.scratch(FLOAT)
    program.wait_for(word, at_least=1, seen=program.scratch(4))
    program.step(tensor_operations.ADD, [x, more], y, parameters=(1, 1))
    program.output(y)
    return program.image()
