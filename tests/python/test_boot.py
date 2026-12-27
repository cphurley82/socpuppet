"""What a board says of a way to boot that its CPU does not have."""

import functools

import pytest

from socpuppet.boards.boot import from_host
from socpuppet.boards.host import host
from socpuppet.boards.io_manager import io_manager
from socpuppet.boards.scripted_host import idle_host
from socpuppet.boards.ssd import ssd


class TestABoardThatIsNoAcceleratorCardDescribedToBootFromAHost:
    @pytest.mark.parametrize(
        "describe",
        [
            pytest.param(host, id="the host"),
            pytest.param(functools.partial(ssd, host=idle_host), id="the SSD"),
            pytest.param(
                functools.partial(io_manager, compute=idle_host),
                id="the IO die's manager",
            ),
        ],
    )
    def test_is_refused_and_told_what_to_use(self, describe):
        with pytest.raises(ValueError, match="accelerator card") as refused:
            describe(boot=from_host)

        assert "use `boot=from_rom`" in str(refused.value)
