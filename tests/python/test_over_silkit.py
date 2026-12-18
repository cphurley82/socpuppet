"""🧵 A placed board's process bridges over SIL Kit, on this machine.

`sp.run_on_cores(..., pipe="silkit")` carries each link between two
processes over SIL Kit, Vector's open-source library for joining
simulators, and not over a local socket (docs/models/process-bridge.md):
the run starts a SIL Kit registry, each process joins it, and the run stops
it at the end. The boards and what they say are those of the tests over a
socket. A build without SIL Kit refuses, saying how to get it.
"""

import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

import socpuppet as sp
from boards_of_several_socs import (
    RELU_OUTPUT,
    WRITTEN,
    a_script_and_a_ram,
    a_scripted_host_and_a_card,
    the_host_and_its_ssds,
)
from cast import DISK_TEST, SSD
from disk_access import LIMIT, assert_it_read_and_wrote
from socpuppet import _core, silkit, ztest

needs_silkit = pytest.mark.skipif(
    not _core.has_silkit,
    reason="this build has no SIL Kit: see docs/setup.md, step 7",
)

#: Each run over SIL Kit is made free-running, and in step.
paces = pytest.mark.parametrize(
    "in_step", [False, True], ids=["running free", "in step"]
)

#: 2 MiB, as in test_host_and_ssd_in_two_processes.py.
BLOCKS = 4096


@pytest.mark.skipif(_core.has_silkit, reason="this build has SIL Kit")
class TestABuildWithoutSilKit:
    def test_refuses_a_run_over_it_saying_how_to_build_it(self, tmp_path):
        with pytest.raises(RuntimeError, match=r"tools/build_silkit\.py"):
            run_the_script_and_the_ram(tmp_path, pipe="silkit")


class TestAPipeOfAnotherName:
    def test_is_refused_naming_the_two_there_are(self, tmp_path):
        with pytest.raises(ValueError, match='"socket" or "silkit"'):
            run_the_script_and_the_ram(tmp_path, pipe="carrier pigeon")


@needs_silkit
@pytest.mark.platform
class TestAScriptWritingToARamOverSilKit:
    @paces
    def test_reads_back_what_it_wrote(self, tmp_path, in_step):
        run = run_the_script_and_the_ram(
            tmp_path, pipe="silkit", in_step=in_step
        )

        assert what("script", run.transcript) == [f"read {WRITTEN:#x}"]

    def test_the_run_leaves_no_registry_nor_far_process_behind(self, tmp_path):
        before = children_of_this_process()

        run_the_script_and_the_ram(tmp_path, pipe="silkit")

        assert children_of_this_process() == before

    def test_given_a_registry_it_starts_none_and_leaves_that_one_running(
        self, tmp_path
    ):
        before = children_of_this_process()
        during = []

        def the_script_has_spoken(transcript):
            during.append(children_of_this_process())
            return bool(what("script", transcript))

        with silkit.Registry() as registry:
            run_the_script_and_the_ram(
                tmp_path,
                pipe="silkit",
                registry=registry.uri,
                until=the_script_has_spoken,
            )

            ram = int((tmp_path / "ram").read_text())
            assert set(during[-1]) == {*before, registry.pid, ram}
            assert children_of_this_process() == sorted([*before, registry.pid])


@needs_silkit
class TestARegistry:
    def test_ends_with_the_process_that_started_it_however_that_ends(self):
        # The process holding the registry is killed, and so has no chance
        # to stop it.
        holder = subprocess.Popen(
            [
                sys.executable,
                "-c",
                "from socpuppet import silkit\n"
                "with silkit.Registry() as registry:\n"
                "    print(registry.pid, flush=True)\n"
                "    input()\n",
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
            env={**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)},
        )
        registry = int(holder.stdout.readline())

        holder.send_signal(signal.SIGKILL)
        holder.wait()

        assert ends_within(registry, seconds=10)


@needs_silkit
@pytest.mark.platform
class TestZephyrsDiskTestOverSilKit:
    @paces
    def test_its_read_and_write_tests_pass(self, firmware, in_step):
        run = sp.run_on_cores(
            the_host_and_its_ssds,
            cores=2,
            until=the_host_has_given_its_verdict,
            timeout=LIMIT,
            pipe="silkit",
            in_step=in_step,
            ssds=1,
            blocks=BLOCKS,
            host_image=str(firmware(DISK_TEST)),
            ssd_image=str(firmware(SSD)),
        )

        assert_it_read_and_wrote(said("host", run.transcript))


@needs_silkit
@pytest.mark.platform
class TestAScriptedHostAndACardOverSilKit:
    @paces
    def test_the_card_runs_its_program_for_it(self, in_step):
        run = sp.run_on_cores(
            a_scripted_host_and_a_card,
            cores=2,
            until=lambda transcript: bool(what("host", transcript, "done")),
            pipe="silkit",
            in_step=in_step,
        )

        assert what("host", run.transcript, "relu") == [RELU_OUTPUT.hex()]


def run_the_script_and_the_ram(tmp_path, **arguments):
    """Runs the script and the RAM on two cores, until the script speaks.

    Or until `until`, if `arguments` has it. The RAM's SoC writes the id of
    its process to `tmp_path / "ram"`.
    """
    arguments.setdefault(
        "until", lambda transcript: bool(what("script", transcript))
    )
    return sp.run_on_cores(
        a_script_and_a_ram,
        cores=2,
        ram_writes_its_process_to=str(tmp_path / "ram"),
        **arguments,
    )


def children_of_this_process():
    """The ids of the processes this one started that have not ended."""
    children = []
    for stat in Path("/proc").glob("[0-9]*/stat"):
        try:
            state, parent = fields_of(stat.read_text())[:2]
        except OSError:
            continue
        if int(parent) == os.getpid() and state != "Z":
            children.append(int(stat.parent.name))
    return sorted(children)


def ends_within(process, seconds):
    """Whether the process `process` has ended within `seconds` of the wall."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            state = fields_of(Path(f"/proc/{process}/stat").read_text())[0]
        except OSError:
            return True
        if state == "Z":
            return True
        time.sleep(0.01)
    return False


def fields_of(stat):
    """A process's /proc stat after its program's name: its state first.

    The name is in brackets, and may hold spaces.
    """
    return stat.rpartition(")")[2].split()


def the_host_has_given_its_verdict(transcript):
    return ztest.verdict_of(said("host", transcript)) is not None


def what(who, transcript, about=""):
    """What `who`'s console said on each line that starts with `about`."""
    return [
        line.text.removeprefix(about).strip()
        for line in transcript.lines
        if line.who == who and line.text.startswith(about)
    ]


def said(who, transcript):
    """What `who`'s console said, as it printed it."""
    return "".join(
        f"{line.text}\n" for line in transcript.lines if line.who == who
    )
