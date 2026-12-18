"""🧵 A board placed and run in a process of its own, for a test to compare.

A process has one SystemC kernel, so a test that compares two runs has each
made by a process of its own: this module, run as a program, prints what a
run's transcript said, one JSON object to a line.
"""

import json
import subprocess
import sys

import socpuppet as sp
from processes import environment
from socpuppet.far_process import import_path_of, imported
from socpuppet.transcript import Line

#: Past the time a stuck far end is given (`sp.FAR_END_TIMEOUT`), so that
#: a run that hangs ends with its own error, naming the bridge, before this.
ENDS_WITHIN = 2 * sp.FAR_END_TIMEOUT


def a_run_of_its_own(describe, *, until, **arguments):
    """Runs `sp.run_on_cores(describe, until=until, **arguments)` elsewhere.

    `describe` and `until` are functions at the top of a module, and
    `arguments` what JSON can carry. Returns the transcript's lines.
    """
    ran = subprocess.run(
        [
            sys.executable,
            __file__,
            import_path_of(describe),
            import_path_of(until),
            json.dumps(arguments),
        ],
        capture_output=True,
        text=True,
        timeout=ENDS_WITHIN,
        check=False,
        env=environment(),
    )
    assert ran.returncode == 0, ran.stderr
    return [Line(*json.loads(line)) for line in ran.stdout.splitlines()]


if __name__ == "__main__":
    where, until, arguments = sys.argv[1:]
    run = sp.run_on_cores(
        imported(where), until=imported(until), **json.loads(arguments)
    )
    for line in run.transcript.lines:
        print(json.dumps(list(line)))
