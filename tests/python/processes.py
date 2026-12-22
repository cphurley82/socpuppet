"""Fresh Python processes for the tests that need one.

A test needs one when what it checks belongs to a whole process: what gets
imported, how a signal is taken, what a command prints.
"""

import contextlib
import os
import signal
import subprocess
import sys
import textwrap
import time


def environment(**extra):
    """The environment a fresh interpreter needs to import what we can.

    `extra` is added to it, and what this process has in its own
    environment is passed on.
    """
    return {**os.environ, "PYTHONPATH": os.pathsep.join(sys.path), **extra}


def run_python(code):
    """Run a snippet in a fresh interpreter and return what it printed."""
    result = subprocess.run(
        [sys.executable, "-c", textwrap.dedent(code)],
        env=environment(),
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout.strip()


# What tells a new interpreter that coverage.py is to measure it. The build's
# `coverage` target runs the tests with these set (see .coveragerc).
COVERAGE_SWITCHES = ("COVERAGE_PROCESS_START", "COVERAGE_PROCESS_CONFIG")


def unmeasured(environment):
    """The same environment, for a process coverage.py is to leave alone."""
    return {
        name: value
        for name, value in environment.items()
        if name not in COVERAGE_SWITCHES
    }


def start_python(code, *, measured=True):
    """Start a snippet in a fresh interpreter, with its output piped back.

    A process that is not `measured` is one coverage.py leaves alone, even
    when it is measuring the tests.
    """
    return subprocess.Popen(
        [sys.executable, "-c", textwrap.dedent(code)],
        env=environment() if measured else unmeasured(environment()),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


def run_socpuppet(
    *arguments, check=True, input=None, timeout=None, **extra_environment
):
    """Run the socpuppet command line, and return the finished process.

    `input` is piped to it, if any, and it is stopped after `timeout`
    seconds, if given. Unless `check` is false, a command that fails fails
    the test, with what it wrote to its standard error.
    """
    result = subprocess.run(
        [sys.executable, "-m", "socpuppet", *arguments],
        env=environment(**extra_environment),
        capture_output=True,
        text=True,
        input=input,
        timeout=timeout,
    )
    if check:
        assert result.returncode == 0, result.stderr
    return result


def start_socpuppet(*arguments, **extra_environment):
    """Start the socpuppet command line, with its output piped back."""
    return subprocess.Popen(
        [sys.executable, "-m", "socpuppet", *arguments],
        env=environment(**extra_environment),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


@contextlib.contextmanager
def ended_or_killed(process):
    """Give `process`; kill it when the `with` ends, if it still runs.

    A run that did not end is a test that failed, not one that hangs.
    """
    try:
        yield process
    finally:
        process.kill()
        process.wait()


@contextlib.contextmanager
def killed_at_the_end(process):
    """Kill the process `process`, by its id, when the `with` ends.

    For one a test expects to end, which must not outlive the test if it
    does not.
    """
    try:
        yield
    finally:
        with contextlib.suppress(ProcessLookupError):
            os.kill(process, signal.SIGKILL)


def run_file(path, *, cwd=None, **extra_environment):
    """Run a Python file as a program, and return the finished process.

    `cwd` is the directory the program runs in, so its relative paths
    (`build/firmware`, say) are read against it; this process's, if none.
    """
    return subprocess.run(
        [sys.executable, str(path)],
        cwd=cwd,
        env=environment(**extra_environment),
        capture_output=True,
        text=True,
    )


def children_of_this_process():
    """The ids of the processes this one started that have not ended."""
    return children_of(os.getpid())


def children_of(parent):
    """The ids of the processes `parent` started that have not ended."""
    return sorted(
        process
        for process, started_by, state in _every_process()
        if started_by == parent and not state.startswith("Z")
    )


def ends_within(process, seconds):
    """Whether the process `process` has ended within `seconds` of the wall.

    One that has ended and not yet been waited for, a zombie, has ended.
    """
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if _has_ended(process):
            return True
        time.sleep(0.01)
    return False


def _has_ended(process):
    try:
        os.kill(process, 0)
    except ProcessLookupError:
        return True
    return any(
        found == process and state.startswith("Z")
        for found, _, state in _every_process()
    )


def _every_process():
    """Each process's id, its parent's and its state, as `ps` says them.

    Linux's `ps` and macOS's both take these options. Not `ps` itself.
    """
    ps = subprocess.Popen(
        ["ps", "-axo", "pid=,ppid=,stat="], stdout=subprocess.PIPE, text=True
    )
    listed, _ = ps.communicate()
    for line in listed.splitlines():
        process, parent, state = line.split()
        if int(process) != ps.pid:
            yield int(process), int(parent), state
