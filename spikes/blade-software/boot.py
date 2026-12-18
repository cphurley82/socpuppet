"""Boot the simulated host with a big root filesystem, and time its steps.

    PYTHONPATH=python uv run python spikes/blade-software/boot.py \
        --rootfs build/blade-software/rootfs-torch.ext4 \
        --steps python,torch --cpu qbox_cpu --ram-mib 3072

The guest's init (`guest-init`) runs each step between two marks on the
console; this prints, for each, the wall time it took here and the simulated
time it took there, which at a fixed time per instruction (100 ns on
dbt_rise_cpu, 128 ns on qbox_cpu) is the instructions it ran, while the CPU
was busy. A spike: nothing outside spikes/ may use it.
"""

import argparse
import pathlib
import re
import sys
import time

import socpuppet as sp
from socpuppet import devicetree, images, opensbi
from socpuppet.boards.boot import ROM_BASE, from_rom
from socpuppet.boards.host import MODEL, RAM_BASE, host
from socpuppet.boards.virtio import SECTOR, Virtio
from socpuppet.linux import LINUX_BIN

NS_PER_INSTRUCTION = {"dbt_rise_cpu": 100, "qbox_cpu": 128}
MARK = re.compile(r"@@ (\w+) ?(.*)")


def main() -> None:
    """Boot, run the steps, and print what each cost."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--rootfs", type=pathlib.Path, required=True)
    parser.add_argument("--steps", default="python")
    parser.add_argument("--cpu", default="qbox_cpu")
    parser.add_argument("--ram-mib", type=int, default=3072)
    parser.add_argument("--firmware", type=pathlib.Path, default=None)
    parser.add_argument("--hours", type=float, default=12.0)
    parser.add_argument("--echo", action="store_true")
    args = parser.parse_args()

    fw_jump, kernel = (
        images.find(name, args.firmware).read_bytes()
        for name in (opensbi.FW_JUMP_BIN, LINUX_BIN)
    )
    rootfs = args.rootfs.read_bytes()
    board = host(
        cpu=args.cpu,
        boot=from_rom,
        sbi=True,
        ram=args.ram_mib * 1024 * 1024,
        virtio=Virtio(blocks=len(rootfs) // SECTOR),
    )
    bootargs = (
        "console=hvc0 earlycon=sbi root=/dev/vda rw "
        f"init=/sbin/blade-init blade.steps={args.steps}"
    )
    layout = opensbi.lay_out(
        fw_jump,
        kernel,
        devicetree.compile(
            board.platform.devicetree(
                board.cpu.socket,
                dialect="linux",
                model=MODEL,
                bootargs=bootargs,
            )
        ),
        ram=RAM_BASE,
    )
    board.platform.build()
    assert board.virtio is not None
    board.virtio.blk.load(rootfs)
    del rootfs
    opensbi.load(board.platform, layout, rom=ROM_BASE, via=board.cpu.socket)

    console = board.virtio.console
    ns = NS_PER_INSTRUCTION[args.cpu]
    start = time.monotonic()
    seen = 0
    begun: dict[str, tuple[float, float]] = {}
    deadline = start + args.hours * 3600

    def report(line: str) -> None:
        now = time.monotonic() - start
        found = MARK.search(line)
        if not found:
            if args.echo:
                print(f"   | {line}", flush=True)
            return
        what, rest = found.groups()
        fields = rest.split()
        if what == "begin":
            begun[fields[0]] = (now, float(fields[1]))
        elif what == "end" and fields[0] in begun:
            wall0, sim0 = begun[fields[0]]
            sim = float(fields[2]) - sim0
            wall = now - wall0
            print(
                f"⏱️  {fields[0]:<12} exit {fields[1]}  wall {wall:8.1f} s"
                f"  guest {sim:8.1f} s  ≈ {sim / ns:6.2f} G instr"
                f"  {' '.join(fields[3:])}",
                flush=True,
            )
        else:
            print(f"⏱️  {what:<12} {rest}  wall {now:8.1f} s", flush=True)

    while True:
        board.platform.run_until(
            lambda since=seen: "\n" in console.output[since:],
            timeout=sp.ms(5_000),
        )
        text = console.output
        while "\n" in text[seen:]:
            end = text.index("\n", seen)
            report(text[seen:end].rstrip("\r"))
            seen = end + 1
        if "@@ done" in text or time.monotonic() > deadline:
            break
    print(
        f"🧦 whole run {time.monotonic() - start:.1f} s on the wall", flush=True
    )
    sys.stdout.flush()


if __name__ == "__main__":
    main()
