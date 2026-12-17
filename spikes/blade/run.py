"""Runs the blade spike's scenes and keeps what they print (milestone M40).

A scene is one or more `blade_spike` processes joined by the process
bridge, or the same SoCs in one kernel. Each process prints one line of
JSON marked [blade]; this collects them, adds the scene's own wall time,
and appends one line a scene to a file under spikes/blade/results/.

    uv run python spikes/blade/run.py \
        --program build/blade/spikes/blade/blade_spike \
        --rounds 10000 --waiting stack --reading spins pair
    uv run python spikes/blade/run.py ... ring --socs 4 --every 1000
    uv run python spikes/blade/run.py ... one --socs 4 --every 1000

A ring's SoCs can share processes: `ring --socs 8 --processes 2` puts four
SoCs in each process's one kernel, joined there, and only the crossings
between processes go over a bridge (`--groups 3,3,2` says how many in
each). `--budget K` holds every process of a scene to the first K cores.

`--wire silkit` needs a program built with SIL Kit and `--silkit DIR`, the
install whose registry it starts; `--pace silkit` keeps the processes in
step by SIL Kit's own time synchronization, and `--silkit-tcp` turns off
its local domain sockets, as between machines.

Two machines: `--remote HOST --remote-from N` starts processes N and
after on HOST over ssh, inside `--remote-shell` (a command with `{}` where
the program's command goes, run from `--remote-dir`), with the SIL Kit
registry here, listening on this machine's address on the network. Only
SIL Kit crosses machines.

A combination that cannot run is refused before anything starts, with
what to change.
"""

import argparse
import json
import os
import shlex
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent


def blade_lines(output: str) -> list[dict]:
    """The [blade] lines a process printed, parsed."""
    return [
        json.loads(line.removeprefix("[blade] "))
        for line in output.splitlines()
        if line.startswith("[blade] ")
    ]


#: SIL Kit's participant configuration with only TCP, as between machines.
SILKIT_TCP_ONLY = "{Middleware: {EnableDomainSockets: false}}"


def common(arguments: argparse.Namespace) -> list[str]:
    """The options every process of a scene is given."""
    options = [
        f"rounds={arguments.rounds}",
        f"every={arguments.every}",
        f"pace={arguments.pace}",
        f"step_us={arguments.step_us}",
        f"waiting={arguments.waiting}",
        f"reading={arguments.reading}",
        f"quantum_us={arguments.quantum_us}",
        f"spin_us={arguments.spin_us}",
        f"pin_threads={int(arguments.pin_threads)}",
    ]
    if arguments.look_us:
        options.append(f"look_us={arguments.look_us}")
    if arguments.silkit_tcp:
        options.append(f"silkit_config={SILKIT_TCP_ONLY}")
    return options + arguments.extra


def cores_of(arguments: argparse.Namespace, index: int) -> list[int]:
    """The cores process `index` is held to, or none for any.

    With `--pin W`, W cores a process in order; with
    `--helper-cores-from N` as well, the process's kernel on core `index`
    and its other threads on cores from N, so that every kernel can have a
    performance core and the helpers the efficient ones. With `--budget
    K`, every process on the first K cores, sharing them.
    """
    if arguments.budget:
        return list(range(arguments.budget))
    if not arguments.pin:
        return []
    width = arguments.pin
    if arguments.helper_cores_from:
        first = arguments.helper_cores_from + index * (width - 1)
        return [index, *range(first, first + width - 1)]
    return list(range(index * width, index * width + width))


def pinned(arguments: argparse.Namespace, index: int) -> list[str]:
    """`taskset` onto the cores of `cores_of`, if any."""
    cores = cores_of(arguments, index)
    if not cores:
        return []
    return ["taskset", "-c", ",".join(str(core) for core in cores)]


def remote_cores_of(arguments: argparse.Namespace, index: int) -> list[int]:
    """The cores the `index`th process on the remote machine is held to.

    `--remote-cores "0,6;1,7"`: a list a process, the kernel's core first.
    """
    if not arguments.remote_cores:
        return []
    lists = arguments.remote_cores.split(";")
    return [int(core) for core in lists[index % len(lists)].split(",")]


def address_towards(host: str) -> str:
    """This machine's address on the network that reaches `host`."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        probe.connect((socket.gethostbyname(host), 9))
        return probe.getsockname()[0]


def on_the_remote(
    arguments: argparse.Namespace, index: int, command: list[str]
) -> list[str]:
    """`command` as ssh runs it on the remote machine, in its shell.

    The remote `timeout` ends it if this side is killed, so nothing it
    started outlives the scene.
    """
    cores = remote_cores_of(arguments, index)
    pinned = ["taskset", "-c", ",".join(map(str, cores))] if cores else []
    inner = shlex.join(
        [
            "timeout",
            str(int(arguments.timeout) + 5),
            "env",
            f"SOCPUPPET_CPU={arguments.cpu}",
            *pinned,
            *command,
        ]
    )
    if arguments.remote_dir:
        inner = f"cd {shlex.quote(arguments.remote_dir)} && {inner}"
    return [
        "ssh",
        "-o",
        "BatchMode=yes",
        arguments.remote,
        arguments.remote_shell.replace("{}", shlex.quote(inner)),
    ]


def groups_of(arguments: argparse.Namespace, socs: int) -> list[int]:
    """How many SoCs each process of a ring holds."""
    if arguments.groups:
        return [int(each) for each in arguments.groups.split(",")]
    processes = arguments.processes or socs
    return [
        socs // processes + (1 if i < socs % processes else 0)
        for i in range(processes)
    ]


def refusal(arguments: argparse.Namespace) -> str | None:
    """Why this scene cannot run, and how to fix it; or None if it can."""
    stack = arguments.waiting == "stack"
    in_step = arguments.pace in ("step", "silkit")
    one_thread = arguments.reading == "none"
    if arguments.scene == "one":
        if arguments.wire != "socket" or arguments.pace != "free":
            return "one kernel has no wire and no pace: drop --wire, --pace"
        if arguments.processes or arguments.groups:
            return "one kernel is one process: use ring for --processes"
    if one_thread and not stack and arguments.pace == "free":
        return (
            "--reading none with --waiting kernel, free-running: a CPU "
            "waiting in the kernel leaves it asleep, and with one thread "
            "nothing reads the wire to wake it. Add --waiting stack, or "
            "give the wire a thread (--reading sleeps or spins)"
        )
    if in_step and stack:
        return (
            f"--pace {arguments.pace} with --waiting stack: in step a "
            "request is answered at the far end's step's end, and a CPU "
            "spinning on the stack never lets its own step end, so both "
            "wait for ever. Use --waiting kernel"
        )
    if arguments.wire == "silkit":
        if not arguments.silkit:
            return "--wire silkit needs --silkit DIR, a SIL Kit install"
        if one_thread:
            return (
                "--reading none is for --wire socket: SIL Kit reads its "
                "wire on a thread of its own"
            )
    if arguments.pace == "silkit" and arguments.wire != "silkit":
        return "--pace silkit needs --wire silkit: SIL Kit keeps the time"
    if arguments.silkit_tcp and arguments.wire != "silkit":
        return "--silkit-tcp needs --wire silkit"
    if arguments.scene == "pair" and (arguments.processes or arguments.groups):
        return "a pair is two processes of one SoC: use ring for --processes"
    if arguments.scene == "ring":
        groups = groups_of(arguments, arguments.socs)
        if sum(groups) != arguments.socs or min(groups) < 1:
            return (
                f"--groups {arguments.groups} does not split "
                f"{arguments.socs} SoCs: the counts must add up to --socs"
            )
        if len(groups) < 2:
            return "a ring of one process is one kernel: use the scene one"
    if arguments.budget and (arguments.pin or arguments.cores):
        return (
            "--budget holds every process to the first K cores; "
            "--pin and --cores say otherwise: give one of them"
        )
    if arguments.remote:
        if arguments.wire != "silkit":
            return (
                "--remote needs --wire silkit: a local socket does not "
                "leave this machine"
            )
        if arguments.scene == "one":
            return "one kernel is one process on one machine: drop --remote"
        if arguments.budget:
            return "--budget is for one machine: use --pin and --remote-pin"
        if "{}" not in arguments.remote_shell:
            return "--remote-shell needs {} where the command goes"
    if arguments.remote_from and not arguments.remote:
        return "--remote-from needs --remote HOST"
    if arguments.budget and arguments.pin_threads:
        return (
            "--pin-threads with --budget would hold every process's kernel "
            "to the budget's first core: drop --pin-threads"
        )
    if arguments.helper_cores_from and not arguments.pin:
        return "--helper-cores-from places a process's cores: add --pin W"
    machine = os.cpu_count() or 1
    processes = 2 if arguments.scene == "pair" else arguments.socs
    if arguments.scene == "ring":
        processes = len(groups_of(arguments, arguments.socs))
    if arguments.remote:
        if not 1 <= arguments.remote_from < processes:
            return (
                f"--remote-from {arguments.remote_from}: of {processes} "
                "processes, some must run here and some there "
                f"(1 to {processes - 1})"
            )
        processes = arguments.remote_from
    if arguments.scene != "one":
        wanted = max(
            (max(cores_of(arguments, i), default=0) for i in range(processes)),
            default=0,
        )
        if wanted >= machine:
            return (
                f"the scene wants core {wanted} and this machine has "
                f"{machine}: fewer --pin, fewer processes, or a --budget"
            )
    return None


def launch(
    arguments: argparse.Namespace,
    scratch: Path,
    masters: list[str],
    groups: list[int],
) -> tuple[list[dict], float, bool]:
    """Starts a process for each group of SoCs, joined in a ring.

    Two processes share one wire; more have one to each neighbour.
    """
    count = len(groups)
    processes = []
    helpers = []
    uri = "silkit://localhost:8513"
    listen = uri
    if arguments.remote:
        # Every participant, here and there, finds the registry by this
        # machine's address on the network.
        uri = f"silkit://{address_towards(arguments.remote)}:8513"
        listen = "silkit://0.0.0.0:8513"
    if arguments.wire == "silkit":
        helpers.append(
            subprocess.Popen(
                [
                    Path(arguments.silkit) / "bin/sil-kit-registry",
                    "--listen-uri",
                    listen,
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        )
        time.sleep(0.3)
    if arguments.pace == "silkit":
        # SIL Kit's coordinated start waits for every participant named.
        helpers.append(
            subprocess.Popen(
                [
                    Path(arguments.silkit) / "bin/sil-kit-system-controller",
                    "--connect-uri",
                    uri,
                    *[f"S{i}" for i in range(count)],
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        )
    start = time.monotonic()
    first = 0
    for i, size in enumerate(groups):
        mine = masters[first : first + size]
        first += size
        after = (i + 1) % count
        before = (i - 1) % count
        if arguments.wire == "silkit":
            links = [f"silkit:S{after}"]
            if count > 2:
                links.append(f"silkit:S{before}")
            wire = [f"self=S{i}", f"uri={uri}", f"participants={count}"]
        else:
            # A pair shares one wire; a ring has one to each neighbour.
            if count == 2:
                links = [f"{'listen' if i == 0 else 'connect'}:{scratch}/0-1"]
            else:
                links = [
                    f"connect:{scratch}/{i}-{after}",
                    f"listen:{scratch}/{before}-{i}",
                ]
            wire = []
        remote = bool(arguments.remote) and i >= arguments.remote_from
        command = [
            *([] if remote else pinned(arguments, i)),
            arguments.remote_program if remote else arguments.program,
            f"name=S{i}",
            *(
                [f"master={mine[0]}"]
                if size == 1
                else [f"socs={size}", "masters=" + ",".join(mine)]
            ),
            "links=" + ",".join(links),
            *wire,
            *common(arguments),
        ]
        if remote:
            command = on_the_remote(
                arguments, i - arguments.remote_from, command
            )
        processes.append(
            subprocess.Popen(
                command,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
            )
        )
    lines = []
    ok = True
    for each in processes:
        try:
            output, _ = each.communicate(timeout=arguments.timeout)
        except subprocess.TimeoutExpired:
            for other in processes:
                other.kill()
            output, _ = each.communicate()
            ok = False
        found = blade_lines(output)
        if not found:
            sys.stderr.write(output[-2000:])
            ok = False
        lines += found
    wall = time.monotonic() - start
    for helper in reversed(helpers):
        helper.kill()
        helper.wait()
    return lines, wall, ok


def main() -> int:
    """Runs one scene and appends its record."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--program", required=True)
    parser.add_argument(
        "--results", default=str(HERE / "results" / "scenes.jsonl")
    )
    parser.add_argument("--label", default="")
    parser.add_argument("--timeout", type=float, default=600)
    parser.add_argument("--rounds", type=int, default=1000)
    parser.add_argument("--every", type=int, default=0)
    parser.add_argument(
        "--pace", default="free", choices=["free", "step", "silkit"]
    )
    parser.add_argument("--step-us", type=int, default=100)
    parser.add_argument(
        "--waiting", default="kernel", choices=["kernel", "stack"]
    )
    parser.add_argument(
        "--reading",
        default="sleeps",
        choices=["sleeps", "spins", "both", "none"],
        help="how a socket wire is read; none: by the thread that waits",
    )
    parser.add_argument("--quantum-us", type=int, default=100)
    parser.add_argument(
        "--spin-us",
        type=int,
        default=0,
        help="how long a wait spins before it sleeps",
    )
    parser.add_argument(
        "--pin-threads",
        action="store_true",
        help="and each thread of a process to a core of those",
    )
    parser.add_argument(
        "--cores", default="", help="taskset's list, for a scene in one kernel"
    )
    parser.add_argument(
        "--wire", default="socket", choices=["socket", "silkit"]
    )
    parser.add_argument("--silkit", default="")
    parser.add_argument(
        "--silkit-tcp",
        action="store_true",
        help="SIL Kit over TCP only, as between machines",
    )
    parser.add_argument(
        "--look-us",
        type=int,
        default=0,
        help="simulated time between looks at the wires, free-running",
    )
    parser.add_argument(
        "--budget", type=int, default=0, help="every process on cores 0..K-1"
    )
    parser.add_argument(
        "--helper-cores-from",
        type=int,
        default=0,
        help="with --pin: kernels on cores 0.., other threads from here",
    )
    parser.add_argument(
        "--pin", type=int, default=0, help="cores a process, pinned in order"
    )
    parser.add_argument("--cpu", default="dbt_rise_cpu")
    parser.add_argument("scene", choices=["pair", "ring", "one"])
    parser.add_argument("--remote", default="", help="a second machine")
    parser.add_argument(
        "--remote-from",
        type=int,
        default=0,
        help="processes from this one on run on --remote",
    )
    parser.add_argument(
        "--remote-shell",
        default="bash -c {}",
        help="how ssh runs a command there, {} for the command",
    )
    parser.add_argument("--remote-dir", default="")
    parser.add_argument(
        "--remote-program",
        default="build/blade/spikes/blade/blade_spike",
        help="blade_spike on the remote machine, from --remote-dir",
    )
    parser.add_argument(
        "--remote-cores",
        default="",
        help='each remote process\'s cores, kernel first: "0,6;1,7"',
    )
    parser.add_argument("--socs", type=int, default=2)
    parser.add_argument(
        "--processes", type=int, default=0, help="a ring's SoCs in P processes"
    )
    parser.add_argument(
        "--groups", default="", help="how many SoCs each process holds: 3,3,2"
    )
    parser.add_argument("--masters", default="")
    parser.add_argument("extra", nargs="*", help="more key=value options")
    arguments = parser.parse_args()
    os.environ["SOCPUPPET_CPU"] = arguments.cpu
    refused = refusal(arguments)
    if refused:
        parser.error(refused)

    if arguments.scene == "pair":
        masters = (arguments.masters or "cpu,hammer").split(",")
    else:
        masters = (arguments.masters or "cpu").split(",") * arguments.socs
        masters = masters[: arguments.socs]

    with tempfile.TemporaryDirectory(prefix="blade-") as scratch:
        if arguments.scene == "one":
            start = time.monotonic()
            done = subprocess.run(
                [
                    *(
                        ["taskset", "-c", arguments.cores]
                        if arguments.cores
                        else []
                    ),
                    arguments.program,
                    f"one_kernel={len(masters)}",
                    "masters=" + ",".join(masters),
                    *common(arguments),
                ],
                capture_output=True,
                text=True,
                timeout=arguments.timeout,
                check=False,
            )
            lines, wall = blade_lines(done.stdout), time.monotonic() - start
            ok = done.returncode == 0
        else:
            groups = (
                [1, 1]
                if arguments.scene == "pair"
                else groups_of(arguments, len(masters))
            )
            lines, wall, ok = launch(arguments, Path(scratch), masters, groups)
    record = {
        "label": arguments.label,
        "scene": arguments.scene,
        "socs": len(masters),
        "cpu": arguments.cpu,
        "wire": arguments.wire if arguments.scene != "one" else "none",
        "pace": arguments.pace,
        "step_us": arguments.step_us if arguments.pace == "step" else 0,
        "waiting": arguments.waiting,
        "reading": arguments.reading,
        "spin_us": arguments.spin_us,
        "pin": arguments.pin,
        "pin_threads": arguments.pin_threads,
        "cores": arguments.cores,
        "process_count": 1 if arguments.scene == "one" else len(lines),
        "groups": [each.get("socs", 1) for each in lines],
        "budget": arguments.budget,
        "helper_cores_from": arguments.helper_cores_from,
        "silkit_tcp": arguments.silkit_tcp,
        "look_us": arguments.look_us,
        "remote": arguments.remote,
        "remote_from": arguments.remote_from,
        "remote_cores": arguments.remote_cores,
        "rounds": arguments.rounds,
        "every": arguments.every,
        "wall_s": round(wall, 4),
        "work_s": max((each.get("work_s", 0) for each in lines), default=None),
        "crossings": sum(each.get("sent", 0) for each in lines),
        "ok": ok and all(each.get("ok") for each in lines),
        "processes": lines,
    }
    with open(arguments.results, "a") as results:
        results.write(json.dumps(record) + "\n")
    summary = {k: v for k, v in record.items() if k != "processes"}
    print(json.dumps(summary), flush=True)
    return 0 if record["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
