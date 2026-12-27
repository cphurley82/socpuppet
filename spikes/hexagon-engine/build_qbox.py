#!/usr/bin/env python3
"""Build QBox with its Hexagon beside its RISC-V CPU, for this spike.

Usage:
  uv run spikes/hexagon-engine/build_qbox.py --jobs 4

The same QBox, at the same pin and with the same patches, as
tools/build_qbox.py builds for the qbox_cpu, with one more QEMU target.
It goes in a tree of its own, build/qbox-hexagon, so the everyday one is
left alone.
"""

import argparse
import sys
from pathlib import Path

REPOSITORY = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPOSITORY / "tools"))

import build_qbox  # noqa: E402

ROOT = REPOSITORY / "build" / "qbox-hexagon"


def main() -> int:
    """Build and install QBox. Returns the exit status."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--jobs", type=int, default=4)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument(
        "--targets",
        default="riscv64;hexagon",
        help="the CPUs QEMU is built with, separated by semicolons",
    )
    args = parser.parse_args()
    run = build_qbox.command

    def with_targets(*argv: str, **options: object) -> None:
        run(
            *(
                f"-DLIBQEMU_TARGETS={args.targets}"
                if each.startswith("-DLIBQEMU_TARGETS=")
                else each
                for each in argv
            ),
            **options,  # type: ignore[arg-type]
        )

    build_qbox.command = with_targets
    build_qbox.build(args.root.resolve(), args.jobs)
    return 0


if __name__ == "__main__":
    sys.exit(main())
