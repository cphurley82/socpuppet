"""What an engine under the tensor engine's contract says it does not have.

A test that wants it is skipped, and the skip says what (tensor_engines.py).
"""

import pytest

from socpuppet.tensor_operations import COPY, MATMUL, OPERATIONS
from tensor_engines import (
    EVERYTHING,
    REMOTE,
    STAND_IN,
    WAIT,
    EngineUnderContract,
)

AN_ENGINE = EngineUnderContract(
    name="the spam engine",
    add=lambda platform, name: None,
    operations=frozenset({COPY}),
    has=frozenset({WAIT}),
)


@pytest.mark.parametrize("needed", [COPY, WAIT])
def test_what_an_engine_has_is_not_lacking(needed):
    assert AN_ENGINE.lacks(needed) is None


def test_an_operation_an_engine_has_not_is_named():
    assert (
        AN_ENGINE.lacks(MATMUL)
        == "the spam engine does not have the operation MATMUL (1)"
    )


def test_anything_else_an_engine_has_not_is_named():
    assert AN_ENGINE.lacks(REMOTE) == f"the spam engine does not have {REMOTE}"


def test_the_stand_in_has_everything():
    assert STAND_IN.has == EVERYTHING
    assert STAND_IN.operations == set(OPERATIONS)
