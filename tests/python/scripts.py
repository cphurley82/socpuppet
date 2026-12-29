"""Small scripts for scripted bus masters, shared by the tests."""

import socpuppet as sp


def writing(writes):
    """A script that writes each (address, value) pair in order."""

    def script():
        for address, value in writes:
            yield sp.write32(address, value)

    return script


def with_a_say(script, say):
    """`script`, with `say` having a say in the answer to each operation.

    `say(operation, answer)` is steps, done after the operation: they return
    what the script is told in place of `answer`."""

    def said():
        steps, answer = script(), None
        while True:
            try:
                operation = steps.send(answer)
            except StopIteration:
                return
            answer = yield operation
            answer = yield from say(operation, answer)

    return said


def play(steps, bus):
    """Plays a driver's steps against `bus`, with no simulator.

    `bus` is a function that is handed each operation and returns what the
    operation gives back. Returns what the steps return.
    """
    try:
        operation = next(steps)
        while True:
            operation = steps.send(bus(operation))
    except StopIteration as done:
        return done.value


def nothing_on_the_bus(operation):
    """A bus for `play` whose steps are to reach nothing: it says what
    did."""
    raise AssertionError(f"Nothing should reach the bus: {operation}.")
