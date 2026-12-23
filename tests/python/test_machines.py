"""🧵 Another machine, reached by ssh: `sp.Machine`.

`sp.run_on_cores(..., other_machines=[sp.Machine(...)])` starts each far
process on that machine by ssh, which runs a command there in its shell:
that machine's Python, in its directory (docs/placement.md). These tests
read what the command does without a second machine: the part ssh hands
the far shell is run by a shell here.
"""

import shutil
import subprocess
import sys

import pytest

import socpuppet as sp
from socpuppet.machines import refuse_what_cannot_hold


class TestAMachineReachedBySsh:
    def test_is_started_by_ssh_that_asks_for_no_password(self):
        command = sp.Machine("frankensteam.local", cores=4).command(["-V"])

        assert command[:5] == [
            "ssh",
            "-o",
            "BatchMode=yes",
            "--",
            "frankensteam.local",
        ]

    def test_gives_ssh_its_address_as_an_address_whatever_it_looks_like(self):
        command = sp.Machine("-oProxyCommand=spam", cores=1).command(["-V"])

        assert command[command.index("--") + 1] == "-oProxyCommand=spam"

    def test_runs_its_python_in_its_directory_with_the_arguments_as_given(
        self, tmp_path
    ):
        machine = sp.Machine(
            "frankensteam.local",
            cores=4,
            python=f"{sys.executable} -I",
            directory=str(tmp_path),
        )
        arguments = [
            "-c",
            "import os, sys; print(os.getcwd()); print(sys.argv[1:])",
            '{"eggs": "spam and eggs"}',
            "it's",
        ]

        said = what_the_far_shell_runs(machine.command(arguments))

        assert said.splitlines() == [
            str(tmp_path),
            str(['{"eggs": "spam and eggs"}', "it's"]),
        ]

    @pytest.mark.skipif(
        shutil.which("ssh") is None, reason="this machine lacks ssh"
    )
    def test_reaches_this_one_at_its_address_on_the_way_there(self):
        # 💡 A machine reached at this one's loopback address reaches this
        # one at it too.
        machine = sp.Machine("127.0.0.1", cores=1)

        assert machine.reaches_this_one_at() == "127.0.0.1"

    def test_is_refused_saying_so_where_this_machine_has_no_ssh(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setenv("PATH", str(tmp_path))
        machine = sp.Machine("frankensteam.local", cores=4)

        with pytest.raises(RuntimeError, match="ssh is not installed here"):
            refuse_what_cannot_hold(machine, "spam:eggs", {})


def what_the_far_shell_runs(command):
    """What the command ssh would run on the far machine prints, run here.

    ssh hands its last argument to the far user's shell, as `sh -c` does.
    """
    return subprocess.run(
        ["sh", "-c", command[-1]], capture_output=True, text=True, check=True
    ).stdout
