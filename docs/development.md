# Building and testing socpuppet

How to work on socpuppet day to day: build it, run its tests in their three tiers, measure coverage, run the sanitizers, run CI's jobs here, build the firmware and the package. [setup.md](setup.md) takes a bare machine to one that builds it; this is the page for every day after.

## What you need

A C++20 compiler, [uv](https://docs.astral.sh/uv/), git, and a few system packages. [Setting up a machine for development](setup.md) lists them for Ubuntu and macOS and goes from a bare install to every test passing, QBox (QEMU's CPU inside the simulation, the optional second CPU) included; or open the repo in the devcontainer (`.devcontainer/`, a Docker image of a ready-made development machine), which is Ubuntu 26.04, as CI is by default. Ubuntu 26.04, Ubuntu 24.04 and macOS are all supported, and all three run in CI.

## The loop

```sh
uv sync                                  # tools: Python, cmake, ninja, pytest, the linters
uv run cmake --preset dev                # configure (fetches the dependencies the first time)
uv run cmake --build --preset dev        # format, then build
uv run ctest --preset fast               # the inner loop: C++ and the Python tests that are not long, about 25 s
uv run ctest --preset quick              # before a push: what CI runs on every push, about 2 minutes
uv run ctest --preset dev                # everything, every boot: about 5 minutes
```

⚠️ The first build takes several minutes: SystemC, SCC and the parts of Boost that SCC needs are compiled from source. After that, builds are incremental.

💡 The tests come in three tiers, a test preset each (a preset is a named set of CMake or ctest settings in `CMakePresets.json`), chosen by the label each `ctest` entry carries:

| Tier | Test preset | What it runs | When |
|---|---|---|---|
| The inner loop | `fast` | the C++ tests (`cpp`), and the Python tests that are not marked `long` (`python`, the `pytest` entry) | every few minutes, and at each step of `/tdd` ([How changes are made](#how-changes-are-made)) |
| Every push | `quick` | `fast`, and lint and the tooling tests (`tooling`), the examples that take seconds (`example`), and one boot of real firmware for each area (`boots`, the `pytest_boots` entry: the tests marked `@pytest.mark.representative(area)`) | before a push, and in CI's quick tier, with `qbox-quick` beside it |
| Every night | `dev` | everything: `quick`, and every other boot and the stress tests (`nightly`, the `pytest_long` entry) | in CI's nightly tier, and when a change touches a boot |

`qbox-quick` and `qbox` are their counterparts on QBox's hart (RISC-V's word for one hardware thread: a CPU core, as software sees it; [below](#qbox-the-second-hart)). 💡 An area's one boot stands for the rest of its tests on a push: Linux the quick way and with its root on the drive, UEFI, OpenSBI, the IOMMU, Zephyr on the virtio devices, and ssh over the cable. The list is the marker's, in `tests/python/conftest.py`. 💡 A stress test goes through one scene again and again, each time in a process of its own, for a race that no test can make happen every time: it is marked `long`, so it runs every night, as many times as `SOCPUPPET_STRESS_RUNS` says, or as its test file says when that is not set. For a longer stress here, set it higher and give each run less time than its usual half hour: `SOCPUPPET_STRESS_RUNS=2000 SOCPUPPET_CPU=qbox_cpu uv run pytest -n auto -o socpuppet_platform_timeout=60 -k AgainAndAgain tests/python/test_gdb.py`, with the qbox tree built. A run that hangs fails with every thread's native stack in its report, taken by lldb or gdb before it was stopped; on a Mac, `sudo DevToolsSecurity -enable` lets lldb attach.

💡 Building formats the C++ and Python for you and treats compiler warnings in our code as errors, and `ctest` includes a lint check over the whole tree. [Style, and the tools that hold us to it](style.md) says what the rules are and why.

The build puts the Python extension next to the Python sources, so the package runs straight from the tree:

```sh
uv run pytest                            # just the Python tests
uv run pytest -n auto --dist loadgroup --no-loadscope-reorder   # the same, on every core
PYTHONPATH=python uv run python examples/passthrough_hello.py
```

💡 `ctest` runs the Python tests on every core with [pytest-xdist](https://pytest-xdist.readthedocs.io), which takes about a minute where one core takes six. `--dist loadgroup` hands the tests out one at a time, but for a class marked `@pytest.mark.platform(scope="class")`, whose tests share one process and so one board booted once: socpuppet's plugin makes a group of it, which goes to one worker. The boots of OpenSBI and UEFI take most of a minute each, so they are marked `@pytest.mark.long` and handed out first: started last, one would keep the whole run waiting while every other core sat idle. `--no-loadscope-reorder` stops xdist from putting the classes with the most tests first instead.

⚠️ No two of the three entries, nor the tooling tests' entry (`tooling`), run at once, since each has a worker on every core: two at once put two on each, and a test with a budget on the wall then measures the machine's load, not the work ([lessons.md](history/lessons.md#testing-method)). On a machine with many cores that costs some overlap; on CI's four-core Mac it is what lets the budgets hold.

## The tests

| Where | What | Runs |
|---|---|---|
| `tests/cpp/unit/` | plain C++ logic, no simulator | all in one process |
| `tests/cpp/contracts/` | contract suites every implementation of a slot (a place in the platform that a stand-in, a simplified model, fills first and the full model fills later) must pass | one process per test |
| `tests/cpp/platform/` | composed platforms | one process per test |
| `tests/python/` | the Python API | `@pytest.mark.platform` tests get a process each |
| `tests/tooling/` | the lint runner and the build-time checks | each makes a throwaway repository or CMake project |
| `examples/` | documentation that runs: the examples (the shows) the README and the 🧪 [labs](labs/README.md) point at | each as a ctest of its own, `example_<name>`, counted as skipped where its firmware is not built; the ones that boot Linux at the console carry the label `qbox` and run on QBox's hart alone, where a boot takes seconds: the `dev` and `quick` test presets leave them out, and the `qbox` test preset runs them, in the nightly `qbox` job; the one with a cable carries `nightly`, and runs every night on both harts, in the `test` and `qbox` jobs |
| `python/socpuppet/zephyr_module/tests/`, `firmware/**/testcase.yaml` | suites written for ztest, Zephyr's test framework, and applications that run inside Zephyr, on a board | by twister, Zephyr's test runner, with `firmware/twister.py`. Not part of `ctest` |
| Zephyr's own `tests/` and `samples/` | the board-compliance run: Zephyr's suites on every board | by twister, with `uv run firmware/twister.py --suites`, and in CI's `twister` job |

💡 "One process per test" is because the SystemC kernel cannot be restarted. Run the C++ kernel tests through `ctest`, not by launching the test binary by hand: launched directly, the second test in the binary would find the kernel already used.

## Coverage

How much of our own code do the tests run?

```sh
uv run tools/build_vfio_user.py          # 🐧 libvfio-user, into build/vfio-user: seconds
uv run tools/build_silkit.py             # SIL Kit, into build/silkit: about 2 minutes
uv sync --inexact --group pytorch        # PyTorch, added to .venv: about 900 MB, installed
uv run cmake --preset coverage
uv run cmake --build --preset coverage --target coverage
```

The last two build our code with counters in it, run the tests, and print two tables: one for the C++ under `src/` and one for the Python under `python/`. The line-by-line reports are web pages in `build/dev/coverage/`. The target fails if either figure drops below its floor, which is set in `CMakePresets.json`. CI runs all five and keeps the reports as an artifact of the run, and so does `uv run python tools/ci.py coverage-quick` here.

🎓 The first three are there because a test that is skipped runs nothing, and what it would have run counts as never run. The tests of the accelerator blade's Python skip in a build without libvfio-user (`socpuppet.vfio_user`, the served blade and the guest's board) or without SIL Kit (`socpuppet.silkit`, a board placed across machines), and those of the PyTorch backend skip without PyTorch (`socpuppet.lowering`, `torch_backend`, `llama` and `stories`): over a thousand statements between them, which took the Python figure from 98% to 87% while every test passed. So the coverage presets build with both libraries ([setup.md](setup.md#7-sil-kit-optional) has what each is), where `dev` has neither, and configuring for `dev` again takes them out. 💡 `uv sync --inexact` adds PyTorch and removes nothing, and `uv run` leaves it there; a plain `uv sync` takes it out again.

⚠️ So coverage is measured on Linux: libvfio-user is Linux's alone. On a Mac `tools/ci.py` skips `coverage` and `coverage-quick`, saying so, and a coverage preset stops at the missing library. To see the figures there anyway, configure with `-DSOCPUPPET_VFIO_USER_DIR=` after the preset's name: the tests that need libvfio-user skip, and the Python figure falls short of its floor by what they would have run.

🌙 That measures every test, every boot included, which takes an hour and more with counters in the code, so it is the nightly tier's. A push measures the quick preset's tests, one boot of each area, with `--preset coverage-quick` in place of `--preset coverage` in both commands: the same target and the same floors, with the `nightly` and `qbox` labels left out. `--preset coverage-quick-without-boots` leaves the boots out too, for an Intel Mac, where a boot of Linux takes minutes. Neither counts the QBox adapter, which only the qbox tree builds, nor the real host's pciem paths, which run only as root in a QEMU guest, nor the scripts in `tools/` and `firmware/`, whose tests are the tooling's.

⚠️ Some of the Python under `python/` is counted and run by no job of CI's, so it shows in the table as missed: `socpuppet.vfio`, which is a program's side of VFIO inside a QEMU guest, and most of `socpuppet.accel`, which is the card's Linux driver seen from a program. Their tests boot a guest under KVM with vLLM's or the driver's files in it (`test_qemu_guest.py`, `test_vllm_in_the_guest.py`), which takes a machine set up for it ([setup.md](setup.md#8-vfio-user-optional)) and is run by hand. The floor is met without them, by a little: the quick tests measured 95% of the Python with no firmware to boot and 96% with it.

💡 Coverage counts lines of code the compiler produced. An inline or template function that nothing calls produces no code, so it is missing from the C++ report, where you might expect to see it at 0%. A file that is absent from the table has not been tested at all. A template's code is produced once for each type it is used with, and a line of it is still counted once: it has run if it ran for any of them.

## Sanitizers

The C++ tests can be built so that a mistake which usually goes unnoticed stops the program instead: reading past the end of an allocation, using memory after freeing it, overflowing a signed integer, indexing past the end of a vector.

```sh
uv run cmake --preset asan
uv run cmake --build --preset asan
uv run ctest --preset asan
```

🎓 The tools are AddressSanitizer and UndefinedBehaviorSanitizer, which the compiler builds into the test programs. On Linux they also report memory that was never freed. Only our two C++ test programs are built this way. The Python extension is not, because Python itself is not, and a sanitized module cannot be loaded into a program that is not sanitized.

## Before you push

⚠️ CI checks three things that the loop above does not, and each has turned a push red that passed every test here. `uv run python tools/ci.py --quick` runs everything a push's CI run does, these included:

```sh
uv run cmake --build --preset dev --target tidy            # clang-tidy, a few minutes
uv run cmake --build --preset dev --target check_headers   # each header compiles alone
```

- **clang-tidy**, with its warnings as errors. It reads the same code the compiler did and finds what a compiler lets through: arithmetic that mixes `*` and `+` with no brackets, a multiplication done in 32 bits and then widened, a constant at namespace scope whose constructor could throw. ⚠️ When clang-tidy cannot compile a source, it half-parses it and finds what is not there, so the target lists only the error and says to fix it or configure the tree again; over the qbox tree, the usual cause is a QBox whose install is gone, which it says.
- **The header check**, which compiles each of our headers on its own, so that one that leans on what another file happened to include is found. 💡 CI runs both over the qbox tree, the dev tree and QBox's adapter, which the dev tree leaves out. With QBox built here ([QBox, the second hart](#qbox-the-second-hart)), `--preset qbox` in place of `--preset dev` does the same, and `uv run python tools/ci.py tidy` picks the qbox tree whenever QBox is built.
- **GCC, on Linux.** On a Mac the compiler is Apple's clang, and GCC has warnings it lacks. To have them here, keep a second build tree in the devcontainer's image, which is what CI builds in. The first build is long and later ones are incremental:

```sh
tools/devcontainer.py uv run cmake --preset linux        # the linux preset, the dev preset's configuration
tools/devcontainer.py uv run cmake --build --preset linux
tools/devcontainer.py uv run ctest --preset linux
tools/devcontainer.py --ubuntu 24.04 uv run ctest --preset linux   # the same on the oldest Ubuntu, with GCC 13
```

💡 `tools/devcontainer.py` runs any command in the devcontainer's image, with the repository at `/workspace` (`tools/devcontainer.py bash` is a shell there). The image is Ubuntu 26.04, the default of the Dockerfile's `ARG UBUNTU`, unless `--ubuntu VERSION` comes before the command: `--ubuntu 24.04` is the oldest Ubuntu socpuppet supports. It names each image after its Ubuntu and a hash of `.devcontainer/Dockerfile`, such as `socpuppet-dev:ubuntu-24.04-<hash>`, so it builds an Ubuntu's image the first time it is asked for and again whenever the Dockerfile changes. `uv run python tools/ci.py --docker devcontainer-26-04 devcontainer-24-04` builds and tests in both, as the nightly run does. uv's Linux venv, its cache and its Python are kept in `build/`, so they outlive each container, and your `SOCPUPPET_*` variables go in with the command. 🎓 The container is a Linux machine of its own, with its own compiler, so what it builds for itself is kept apart from the host's own, even on a Linux host: the linux preset's tree, QBox's two trees, its firmware tools in `build/firmware/linux-<processor>`, and twister's folder. Each is named for the image's Ubuntu, because another Ubuntu's GCC should not build on top of what this one's built against its own libraries. On a Mac each is a Docker volume (`socpuppet-qbox-ubuntu-26.04`, `socpuppet-qbox-dev-ubuntu-26.04`, `socpuppet-firmware-linux-ubuntu-26.04`, `socpuppet-twister-ubuntu-26.04`), which a compiler reads ten times faster than the Mac's own files, and on Linux a folder of `build/container/ubuntu-26.04`. The linux preset's tree is a folder of `build/container/<the image's Ubuntu>/linux` on a Mac too, so that `tools/ci.py` on the host can look after its dependencies. Each sits where the container looks, in front of the host's own: the linux preset's at `build/linux`. ⚠️ An older layout's are left behind, and can be deleted: the volumes with no Ubuntu in their names, or `build/container/qbox` and its siblings, are 24.04's from before it had a name, and `build/linux` on the host is the linux preset's tree from before each Ubuntu had its own (`rm -rf build/linux`, once, while no container runs). VS Code's devcontainer, `.devcontainer/devcontainer.json`, has the repository at `/workspace` too, the same folder for the linux preset's tree, and the same Docker volumes for QBox's trees and the firmware tools on any host, so on a Linux host it keeps copies of those of its own, apart from the script's in `build/container/ubuntu-26.04`. It cannot ask which processor it is on, so Linux's firmware folder is mounted at both `linux-aarch64` and `linux-x86_64`. ⚠️ A second build tree has its own copy of every dependency, patched when it was fetched. After a change to a file in `cmake/patches/`, that tree's copy is stale too: `tools/ci.py` drops it from the linux preset's trees, and `firmware/twister.py` on an Intel Mac does too; elsewhere, delete it and configure again, as [Dependencies](#dependencies) says.

## Running CI's jobs here

`tools/ci.py` holds the steps of every job CI runs, and CI's workflows are thin wrappers around it: each of their jobs, all but the quick tier's **CI passed** check and the nightly tier's gate ([ci.md](ci.md#why-by-hand-and-the-run-that-skips)) and three verdicts ([ci.md](ci.md#three-chains-in-the-nightly)), checks out the code, takes its packages, caches and artifacts from one composite action, `.github/actions/setup`, and then runs `uv run python tools/ci.py run JOB`. A job of two tiers, or of two of the nightly's chains (Linux, the Arm Mac and the Intel Mac), is written once, in a workflow each calls: `firmware.yml` (the firmware) and `checks.yml` (lint, the sanitizers), whose jobs run on Linux alone; and, each handed the machines it is to run on, `zephyr.yml` (Zephyr and its SDK, fetched), `test.yml`, `twister.yml`, `qbox-build.yml` (QBox's build), `tidy.yml` (clang-tidy over the tree that links QBox, called after `qbox-build.yml`), `qbox.yml` (the tests on QBox's CPU), `qbox-one-command.yml`, and `wheel.yml`, which a release calls too. ⚠️ In the nightly, a call names machines of one chain: a job that needs a call waits for all of its machines, and Linux must not wait for a Mac. 💡 What a build keeps for the next run is saved by main's runs alone, and a branch's run reads main's: GitHub keeps 10 GB of caches for a repository. That is the fetched dependencies, without what was built of them, and for the quick tier's builds a compiler cache (ccache) of each set of flags, renewed weekly, which spares them most of the dependencies' compiling. uv's cache is kept too, for each runner's image and job, pruned by the runner to what uv built from source, and a new `uv.lock` starts from the machine's last one, so a bump never builds a linter that fetches from GitHub ([upstream.md](upstream.md)). So the same command runs every job on this machine, and a push is not the first time they run.

🌙 CI's jobs are in three tiers, quick, nightly and release: [ci.md](ci.md) says what each runs and when, what the badges and the **CI passed** check say, how a pull request lands, and how to start the nightly by hand. What follows is how to run them on this machine.

```sh
uv run python tools/ci.py                 # the nightly tier's jobs that can run here, three at a time
uv run python tools/ci.py --quick         # the quick tier's, what a push runs, before you push
uv run python tools/ci.py --docker        # the jobs in Docker too: the wheels, the devcontainer on both Ubuntus
uv run python tools/ci.py lint tidy test  # just those, whatever their tier
uv run python tools/ci.py -j 1 --clean    # one at a time, the patched dependencies dropped first
uv run python tools/ci.py --list          # the jobs, their tiers, what each needs, and why one is skipped here
```

🩺 A run starts by asking `tools/doctor.py` whether this machine has what the jobs need: socpuppet's build tools, the firmware's, QBox's packages, the network, Docker. A job that needs something missing fails straight away, before any job starts, and the problem and the command that fixes it are printed at the top. A job that needs only something optional is skipped instead, saying what is missing: QBox's packages, Docker, the cable's libslirp, a QEMU guest for a real host's tests, python.org's Python for a Mac's wheel, or what libvfio-user's build and SIL Kit's need for the coverage jobs. `uv run python tools/doctor.py` runs the same check on its own.

🧦 A run says where it has got to on every line: each job's start, pass, failure or skip ends with a tally of how many have passed, failed, been skipped, are running and are waiting. A job starts once the jobs it needs have passed, and the quick ones go first, so `lint` has answered within a minute. A step that fails ends its job, and the jobs that need it are skipped and say why; the rest carry on. The step's output is in `build/ci/<job>-<step>.log`, and its last fifteen lines are printed where it failed. Ctrl-C stops every step that is running. The summary at the end says how long the whole run took.

- **A red job in CI says how to run it here.** Its log opens with the command, such as `uv run python tools/ci.py qbox-build tidy`, which names the jobs it needs before it.
- **A job named without the jobs it needs** takes what they make as made already: `tools/ci.py test` uses the firmware already in `build/firmware`.
- **Some jobs are skipped, with the reason.** `wheel` (on Linux, where cibuildwheel builds in a container) and `devcontainer-26-04` and `devcontainer-24-04` run in Docker, so they need `--docker` or their own name, Docker installed, and `docker info` answering, which means being in the `docker` group. The doctor says which of those is missing.
- 💡 **Jobs that build into the same tree take turns.** Every job that builds socpuppet writes the extension into `python/socpuppet/`, whichever tree it builds: `test`, `test-quick`, `twister`, `coverage`, `coverage-quick`, `sanitizers`, the three with QBox's CPU (`qbox-quick`, `qbox`, `qbox-one-command`), `pciem-guest` and the devcontainers. So at most one of them runs at once, and `-j` cannot change that. Nor do two jobs run their tests on every core at once, the wheel's among them, since a boot in a test has a limit on the wall. After `coverage`, `coverage-quick` or `sanitizers`, the run configures `build/dev` for `dev` again.
- 🎓 This is your machine and not CI's runner, so it runs your compiler and your libraries. A difference between the two, such as a newer GCC with a warning CI's lacks, shows up here as a failure, which is the point. The QBox jobs need the packages [setup.md](setup.md#1-system-packages) lists for QBox, and `qbox-build` takes the better part of ten minutes the first time.

⚠️ A build tree whose dependencies were patched by an older set of patches fails to configure with `patch does not apply`, because `git apply` does not apply a patch twice ([Dependencies](#dependencies)). The runner keeps a hash of `cmake/patches/`, `cmake/Dependencies.cmake` and `tools/build_qbox.py` in each tree, `_deps/.socpuppet-patches` in `build/dev`, `build/qbox-dev`, `build/pciem-dev`, `build/silkit-dev`, `build/vfio-user-dev`, each Ubuntu's linux preset tree in `build/container`, and QBox's own tree. When a tree's is not the patches' hash, or it has none, the runner deletes that tree's patched dependencies, QBox's rpclib in its tree, so that they are fetched and patched again. Everything not patched is kept, libqemu included. 💡 Each tree has a record of its own because the container keeps its own trees where QBox's are, apart from the host's: a run there sees only its own. A tree deleted and configured afresh between two runs has no record, so the next run fetches its patched dependencies once more. ⚠️ QBox's own checkouts, its source in `build/qbox/src` and QEMU's, are patched by `tools/build_qbox.py` and not dropped: `tools/cleanup.py repair` puts them back ([Cleaning up](#cleaning-up)).

## One build tree, three kinds of build

⚠️ The `dev`, `asan` and coverage presets (`coverage`, `coverage-quick` and `coverage-quick-without-boots`) share `build/dev`, so that SystemC and the other dependencies are compiled only once. The tree holds whichever kind was configured last, and `cmake --build` does not change that. After a coverage or sanitizer run, go back with:

```sh
uv run cmake --preset dev
```

Configuring prints a note when the tree is in one of the two special modes.

## Cleaning up

🧹 `tools/cleanup.py` says what is in `build/` and who made it, and clears away as much as you ask: for when a job fails on something a build left behind, or the disk is full. With no argument it only reports, so run that first: the report is the preview, and nothing goes until you name a level.

```sh
uv run python tools/cleanup.py              # the report: changes nothing
uv run python tools/cleanup.py repair       # fix what is stale inside a tree
uv run python tools/cleanup.py unused       # and remove what no tool of today makes
uv run python tools/cleanup.py trees        # and the trees made again in minutes
uv run python tools/cleanup.py everything   # and QBox and the firmware, hours to make again
```

The report has a line for each thing it found: whether it is current, stale or unused, its size, what made it, how long making it again takes, and the level that clears it away. It ends with what each level would free. Each level does what the ones before it do.

| Level | What it does | Making it again |
|---|---|---|
| `repair` | Deletes the coverage counters (`*.gcda`) an interrupted run left in a preset's tree; puts QBox's checkout, or QEMU's, back at its commit when a patch of today neither applies to it nor is in it | Minutes: the next `tools/build_qbox.py` applies the patches and builds what changed |
| `unused` | Removes what no tool of today makes: under `build/`, an old spike's trees or a loose log; outside it, what git ignores and a run leaves over (`.coverage`, `dist/`, `wheelhouse/`, an `*.egg-info`, a `*.pcap` capture) | Nothing needs it |
| `trees` | Removes the presets' trees, the devcontainer's, CI's, the wheel's, twister's, and the extensions in `python/socpuppet/` | Minutes each |
| `everything` | Removes `build/qbox` and `build/firmware` too, and warns first | About an hour for QBox, hours for the firmware |

When to use which:

- **Back after weeks, or a job fails on something in `build/`**: the report, then `repair`. A counter truncated by an interrupted run crashes the coverage build's tests as it discovers them, before the coverage target deletes the counters; a QBox patch changed since the last build stops `tools/build_qbox.py`. Both are stale state inside a tree that is otherwise fine, and `repair` mends them without making the tree again.
- **The disk is full**: `unused`, then `trees`.
- **Starting over**: `everything`.

⚠️ `repair` runs `git reset --hard` and `git clean -fd` in a stale QBox or QEMU checkout, which discards any edits of yours there. The report warns of each before you run it.

💡 `git clean -xfd` is the sledgehammer: it also removes `.venv`, `build/firmware`, `build/qbox` and `.claude/settings.local.json`, and still mends nothing inside a tree it keeps. `tools/cleanup.py` never touches `.venv`, `.claude/`, Python's small caches, or anything git does not ignore. Nor does it touch Docker's volumes, where the devcontainer keeps QBox's trees on a Mac (`docker volume ls`), or a tree's patched dependencies after a change to `cmake/patches/`, which `tools/ci.py` drops at its next run ([Running CI's jobs here](#running-cis-jobs-here)).

## QBox, the second hart

🎓 The `qbox_cpu` is QEMU's RISC-V CPU inside SystemC, by way of Qualcomm's QBox, beside the DBT-RISE CPU ([models/qbox-cpu.md](models/qbox-cpu.md)). QEMU is GPL-2.0, so it is built from source by whoever wants it, and it has a tree of its own. `uv run tools/qbox.py` builds both and boots Linux on the hart at this terminal, in one command ([setup.md](setup.md#5-qbox-optional)); the pieces are:

```sh
uv run tools/build_qbox.py               # QBox at its pin, with cmake/patches/qbox-* and libqemu-*, into build/qbox/install
uv run cmake --preset qbox               # build/qbox-dev, with SOCPUPPET_QBOX_DIR=build/qbox/install
uv run cmake --build --preset qbox
uv run ctest --preset qbox-quick         # fast's tests and one boot for each area, with SOCPUPPET_CPU=qbox_cpu
uv run ctest --preset qbox               # the whole suite, with SOCPUPPET_CPU=qbox_cpu
```

- **`SOCPUPPET_QBOX_DIR`** names a QBox install. With it, socpuppet links QBox's shared SystemC and CCI, since a program holds one SystemC kernel, and builds the adapter. Without it, SystemC is fetched at the commit QBox builds and linked statically, as always.
- **`SOCPUPPET_CPU`**, `dbt_rise_cpu` or `qbox_cpu`, is the CPU the hart's C++ tests run on (`tests/cpp/support/the_cpu.h`), and the host's CPU wherever a Python program does not name one (`host(cpu=)`), which is how the `qbox` test preset runs the host boots and how twister's runs follow it.
- **The fates.** What QBox's CPU does differently is skipped on QBox with the reason: the hart's C++ cases are in one table (`tests/cpp/support/qbox_fates.h`), and a Python test has `@pytest.mark.not_on_qbox(reason)`. A failure that is in neither is new.
- **The DSP core** ([models/dsp-core.md](models/dsp-core.md)) is QBox's too, in a QBox built with `tools/build_qbox.py --dsp`, and the `qbox` tree has it when its QBox does. Its tests run small programs that CMake compiles with the compiler `tools/dsp_toolchain.py` fetches (`cmake/DspFirmware.cmake`, `firmware/dsp`, `tests/cpp/dsp`), and are skipped, saying which is missing, without either. The [DSP engine](models/dsp-engine.md) stands on both: its firmware is `firmware/dsp/engine`, and its tests are `tests/python/test_dsp_engine.py` and its share of the tensor engine's contract. CI's QBox has no DSP, so run them here after a change to them.
- 💡 CI does all of this every night, in its nightly tier, on Linux and natively on an Apple silicon Mac and an Intel one, with twister on the host board on the first two: the `qbox-build` and `qbox` jobs, which `uv run python tools/ci.py qbox-build qbox` runs here, and `tidy` over the qbox tree on Linux and an Apple silicon Mac. And `qbox-one-command` runs `tools/qbox.py` from a bare checkout on Linux and both Macs, with nothing taken from another job or a cache, and types `uname -a` and `poweroff` at Linux: on this machine, `uv run python tools/ci.py qbox-one-command` reuses what is built. ⚠️ On an Intel Mac, where twister runs in a Linux container with a socpuppet that has no QBox in it, `qbox` stops after its tests, here and in CI, whose Intel Macs have no Docker. QBox itself is built only when its pin or its patches change, and cached.
- 💡 The extension in `python/socpuppet/` is a copy the last tree built left there, dev's or qbox's, refreshed by every build of either, even one with nothing to relink. `pytest` with `SOCPUPPET_CPU=qbox_cpu` on dev's copy stops at once and says to build the qbox tree.
- ⚠️ A change to a QBox patch is not applied to a QBox that is already built: `tools/build_qbox.py` applies a patch once, and stops when one in its checkout is neither today's nor gone. `uv run python tools/cleanup.py repair` puts QBox's checkout and QEMU's back at their commits, and the next `tools/build_qbox.py` applies today's patches and builds what changed, in minutes ([Cleaning up](#cleaning-up)).
- **On a Mac** the four commands work natively, with Homebrew's packages and four patches of ours to QBox and QEMU, or in the devcontainer's image with `tools/devcontainer.py` in front of each, which builds for Linux with GCC as CI does. [setup.md](setup.md#5-qbox-optional) has both, and why the container keeps QBox's trees on Docker volumes.

## pciem, a real host

🐧 `sp.PciemHost` puts a drive on this machine's own PCIe bus, through pciem, a Linux kernel module ([models/pciem-host.md](models/pciem-host.md)). pciem is GPL-2.0-only, so, like QBox, it is built from source and has a tree of its own:

```sh
uv run tools/build_pciem.py              # pciem at its pin, only its module, into build/pciem
uv run cmake --preset pciem              # build/pciem-dev, with SOCPUPPET_PCIEM_DIR=build/pciem
uv run cmake --build --preset pciem
uv run ctest --preset pciem              # everything, with the ring's test, which includes pciem's header
```

- **`SOCPUPPET_PCIEM_DIR`** names a pciem checkout, on Linux. With it, socpuppet builds `socpuppet_pciem_device`, the one library that includes pciem's header (GPL-2.0-only, and C++23, which SystemC will not link with), and `pciem_host` in the registry opens `/dev/pciem`. Without it the name is still there and says how to build one, and `socpuppet._core.has_pciem` is false.
- **What needs pciem loaded** is marked `needs_pciem` (`tests/python/pciem_area.py`), which skips unless 🩺 the doctor's `pciem` area is well and the build has pciem: the contract suite, the `socpuppet drive` tests, and `test_this_machines_linux_mounts_the_ssd.py`, which is also `long`. The rest, the component's own C++ tests among them, run with a fake device and no root.
- ⚠️ **Root.** The host's commands in those tests run with `sudo -n`, so they run as root or where sudo asks no password, and the doctor says which ([setup.md](setup.md#6-pciem-optional) has both). pciem itself needs root to load, and memory set aside at boot.
- ⚠️ The extension in `python/socpuppet/` is the last tree's to be built, as for any second tree: build `pciem` again after `dev`, before the tests that need it.
- 💡 **No reboot: a guest.** `tools/pciem_guest.py` boots this machine's own kernel in QEMU, with this machine's `/` as the guest's root over 9p, loads pciem there in memory the guest's kernel is told it does not have, and runs a command as root in the checkout, ending with its exit status. CI's nightly `pciem-guest` job runs the tests that need pciem that way on GitHub's runner, and `uv run python tools/ci.py pciem-guest` runs it here. 🩺 The doctor's `guest` area says what it needs: QEMU, a static busybox, zstd, the kernel readable by you (`sudo chmod a+r /boot/vmlinuz-$(uname -r)`), its headers, and `/dev/kvm` open to you, since on QEMU's own translation the guest is too slow for Linux's patience.

```sh
uv run tools/pciem_guest.py -- env SOCPUPPET_REQUIRE_PCIEM=1 .venv/bin/python -m pytest tests/python/test_pciem_contract.py
```

## Spikes

Sometimes the honest way to answer a design question is to try it. Code written for that lives under `spikes/`, and it is deliberately held to different rules from the rest of the tree: it is not written test-first, nothing in `src/`, `python/` or `tests/` may depend on it, and it is deleted once the question is answered. It is still linted.

One spike is in the build today, behind an option that is off by default. The NPU spike ([spikes/npu](../spikes/npu/README.md), report in [npu-spike.md](history/npu-spike.md)) asks what should sit in the accelerator slot. `SOCPUPPET_BUILD_SPIKES` turns it on, and the `spike` preset is the `dev` preset with that set, so that the everyday build, coverage and the wheel never see it:

```sh
uv sync --group spike                  # what the spike needs beyond the dev tools (numpy)
uv run cmake --preset spike
uv run cmake --build --preset spike
uv run ctest --preset spike            # only the tests labelled `spike`
```

The speed spike ([spikes/speed](../spikes/speed/README.md), report in [speed-spike.md](history/speed-spike.md)) is behind the same option and stays, unlike the others, so that every later change to the core can be timed against its results. `uv run ctest --preset speed` runs its three loops one at a time, verbosely, and `spikes/speed/run.sh` does one machine's whole column into `spikes/speed/results/`.

The earlier spikes have gone, each when the milestone it served had rebuilt what it found test-first, and each report names the last commit that held its code. [history/README.md](history/README.md) lists them, with the question each answered.

## Firmware

Some tests boot real firmware: Zephyr samples and applications of ours, built with the Zephyr SDK; the boot ROM in `firmware/rom`, which is bare-metal C built with the SDK's compiler and no Zephyr; the ROM and the loader in `firmware/accelerator_boot`, for an accelerator card with no flash, built the same way; OpenSBI v1.9, for the host, with its `test_payload`; `firmware/sbi_payload`, a payload of ours for OpenSBI, built as the ROM is; EDK2 `edk2-stable202608`, which is UEFI, built from its port for QEMU's RISC-V `virt` as `uefi.fd`, to run where OpenSBI jumps; and 🐧 Linux 6.18, a stock `defconfig` kernel for the host, as `linux.bin`, with its symbols in `linux.elf`, and its root filesystem, Alpine's mini root with an inittab of ours in it (`firmware/rootfs`, a tree shaped as the guest's), as `rootfs.ext4`.

```sh
uv run firmware/build.py              # everything, into build/firmware
uv run firmware/build.py rom zephyr   # just those parts, and what they need
```

The parts are `sdk`, `llvm` and `zephyr-tree`, which fetch what the rest is built with, and `rom`, `opensbi`, `zephyr`, `edk2` and `linux`, which build the images. Each fetches what it needs first, so naming one is enough, and `-j N` builds that many of Zephyr's images at once. CI builds the five kinds of image in five jobs side by side, each cached on what it is built from (`uv run python tools/ci.py --list` shows them).

- The script downloads the SDK's RISC-V toolchain (about 225 MB), the SDK's LLVM (about 260 MB, two gigabytes unpacked), OpenSBI, EDK2 with its submodules, Zephyr 4.4.2, the kernel's release tarball (about 150 MB) and Alpine's mini root filesystem (3 MB), each checked against the SHA-256 pinned in `firmware/versions.toml`, and a Python for Zephyr's and EDK2's build scripts into `build/firmware` the first time, which takes a few minutes. After that it takes a minute or two, most of it EDK2's. The kernel's build takes a few minutes on its own, on every core the machine has. OpenSBI, EDK2 and Zephyr are cloned at the tag pinned there, one commit deep, and a tree at another tag, after its pin changes, is removed and cloned afresh.
- ⚠️ **The kernel builds in Docker on a Mac**, whatever the chip, as every part does on an Intel Mac: the kernel's tree has files whose names differ only in their case, which a Mac's file system keeps as one, and its build wants a newer GNU make than a Mac has. `firmware/build.py linux` does this by itself; the other parts build natively on an Apple-silicon Mac as before.
- 💡 **What runs on the machine, and what its tools build, is kept in a folder named for it**, `build/firmware/<machine>` (`linux-x86_64`, `macos-aarch64`): the SDK, its LLVM, Zephyr's Python and venv, the kernel's tree, which a Mac's file system cannot hold, and EDK2's, whose build compiles this machine's tools inside it, and the build folder of each part, `build_opensbi`, `build_edk2`, `build_linux` and one `build_<image>` for each of Zephyr's images. The images, the build logs, Zephyr's and OpenSBI's trees and the rest are in `build/firmware` itself. Docker's container, where the kernel builds on a Mac, is a machine of its own, and its folder is kept apart from the host's: on a Mac it is the Docker volume `socpuppet-firmware-linux-ubuntu-26.04`, named for the image's Ubuntu, which a Mac's file system does not get to fold the case of the kernel's file names in, and which `docker volume rm socpuppet-firmware-linux-ubuntu-26.04` throws away; on Linux it is `build/container/ubuntu-26.04/firmware-linux`. The SDK, LLVM, `venv` and `python` folders an older build left in `build/firmware` itself, and its `linux`, `edk2` and `build_*` folders, can be deleted.
- 🎓 **OpenSBI is built with the SDK's LLVM and not its GCC.** OpenSBI runs wherever it is put, by being linked as a position-independent executable, and the SDK's GNU linker is built for bare-metal programs and cannot make one. LLVM's can, for any target. It is kept beside the SDK and not in it, so that what copies or caches the SDK for Zephyr does not carry it.
- 🎓 **So is EDK2**, whose build links every module with `-z notext`, which the SDK's GNU linker refuses. Its `BaseTools` are built with the machine's own compiler, which is why it needs libuuid's headers, and a driver or two have ACPI tables that `iasl` compiles. The script says so and stops when there is no `iasl`.
- 📮 **OpenSBI's and EDK2's patches** are `cmake/patches/opensbi-*.patch` and `cmake/patches/edk2-*.patch`, each with its entry in [upstream.md](upstream.md), and the script applies them to a clean tree every time, so that a patch that changes is the one built.
- 💡 On an Apple silicon Mac the script runs on macOS itself: the SDK has a toolchain for one, and nothing else has to be installed but `iasl`. Every image builds in a minute there. ⚠️ EDK2's part of it has been run on Linux only so far: CI builds it there, and nothing builds it on a Mac yet.
- 💡 On an Intel Mac the same command works, and it needs Docker. The Zephyr SDK ships no macOS x86-64 toolchain, so there the script runs itself in the devcontainer's image, which is Linux and has one, by way of `tools/devcontainer.py`, which builds the image the first time and again when `.devcontainer/Dockerfile` changes. `--in-docker` does the same on any machine. The images it leaves in `build/firmware` are plain RISC-V ELF files, so the tests on the Mac boot them as they are. Each run takes a few minutes there, not seconds: the files are the Mac's, and a container reaches them slowly.
- ⚠️ The toolchain an Intel Mac ends up with is Linux's, GDB included, in the `socpuppet-firmware-linux-ubuntu-26.04` volume. To debug from there, run GDB in the same image ([boot-your-firmware.md](boot-your-firmware.md#debugging-with-gdb) has the command).
- A test that needs an image is given the one in `build/firmware` at the top of the repository, or, with no such directory, [one fetched into your cache](boot-your-firmware.md#1-get-the-firmware). An image it cannot have is a skip, which says so. Set `SOCPUPPET_REQUIRE_FIRMWARE=1` to make it fail instead, which is what CI does.
- `SOCPUPPET_FIRMWARE_DIR` points the tests at images kept somewhere else, `SOCPUPPET_CACHE_DIR` moves the cache, and `SOCPUPPET_IMAGES_URL` names a mirror of the release.
- 🧦 **The release of the images.** A wheel carries no firmware, and fetches it from a GitHub release named for what the images are built from: `images-<twelve hex digits>`, a hash of the files the firmware jobs' cache keys in `.github/workflows/firmware.yml` hash, so those keys are the one list of the firmware's sources. `python/socpuppet/images_release.py` pins it, and `uv run python tools/lint.py --fix` writes it again when a source changes. The quick tier's `images` job (`tools/released_images.py publish`) creates the release on the first run of main to pass with new sources, each image gzipped on its own, with `SHA256SUMS` over the images unpacked and each upstream's version and source in `firmware/versions.toml`'s words. 💡 The first build stays, because images are not built the same twice, and a wheel may already have fetched those. Anywhere else, `uv run python tools/ci.py images` says what it would publish and publishes nothing. ⚠️ The nightly `wheel` job boots what a user would fetch, with no firmware from the jobs that build it, and so does `test_fetched_images.py`, so both are red on a branch with new firmware sources, and on main until its run has passed and published their release.

`firmware/twister.py` is the other thing to run there. It has twister, Zephyr's test runner, build Zephyr's own test suites and ours for each board and run every one on socpuppet, which is how a change to a model, a driver or a board is held to several thousand tests nobody here wrote. It takes six and a half minutes for the whole list on an Apple silicon Mac and about eight on an Intel one, where it runs in Docker, so it is for before a push and for CI, and not for the inner loop. [twister.md](twister.md) is its page.

```sh
uv run firmware/twister.py --suites                                   # everything, on every board
uv run firmware/twister.py -T python/socpuppet/zephyr_module/tests    # the drivers' own tests
```

## The package

```sh
uv build --wheel
uv run python tools/check_wheel.py dist/*.whl     # contents are what they should be
tools/test_wheel.py uv dist/*.whl                 # install in a clean env, run the tests there
tools/test_wheel.py pip dist/*.whl
```

The wheel is self-contained: SystemC, SCC and their dependencies are linked statically into the one extension module.

That wheel is for your own machine. The ones a user will install are built in CI by [cibuildwheel](https://cibuildwheel.pypa.io), as configured under `[tool.cibuildwheel]` in `pyproject.toml`: one per Python version, for Linux on Intel and Arm and for macOS on Apple silicon and on Intel. 🎓 A Linux wheel has to run on many distributions, so it is built inside a deliberately old one (a "manylinux" container) and then checked to depend on nothing a distribution might lack. To try the build locally, which on Linux needs Docker:

```sh
uv run python tools/ci.py wheel     # this machine's wheel, for the pinned Python, into build/wheelhouse
```

- 💡 It builds from a source distribution and not from the checkout, because cibuildwheel copies the whole directory it is given into its container, and `build/` is far too big to copy.
- On Linux the container's compiler cache is kept in `build/ccache`, so the second build takes the dependencies from the first. The container runs as root, so the cache is left for anyone on the machine to write to and remove.
- cibuildwheel's own test of the wheel is skipped here, since the job then installs the same wheel with uv and with pip and tests it with the firmware. In CI it tests every wheel.
- The macOS wheels need macOS 13.3 or newer. The code uses C++20's `std::format` for floating-point numbers, which the system's C++ library has had since that release.
- A night's wheels are artifacts of its run and go no further. Only a release publishes, to PyPI ([The release](#the-release)).

## The release

🧦 A release of socpuppet is made by pushing a tag: `v` and the version in `pyproject.toml`, annotated with the release's notes, on a commit of main. The release tier, `.github/workflows/release.yml`, runs on it. Its first job checks the release before anything is built, and builds its source distribution:

```sh
uv run python tools/ci.py release-check     # the same check here: a dry run
```

It refuses a tag that is not the version's, has no message, or is not on main; a version that is not X.Y.Z or a release candidate X.Y.ZrcN, or that PyPI already has; and firmware images whose release is not published, since an installed wheel fetches them from there. Run here, it says how to tag the release if it is not tagged yet. Then, each job waiting for the one before:

1. **The wheels**, by the same job and on the same machines as every night (`wheel.yml`), each tested as the nightly tier tests them. ⚠️ All of them: a Mac GitHub has no runner for stops the release here, with nothing published, and re-running the run's failed jobs carries it on.
2. **PyPI**: the wheels and the source, by PyPI's trusted publishing, which trusts a token GitHub gives this one job, in the repository's `pypi` environment. Nothing is uploaded twice, so a run made again skips what PyPI has.
3. **Installed**: on each machine a wheel is built for, a clean venv installs the release as PyPI serves it, with uv and with pip (`tools/test_wheel.py pip socpuppet==X`), and the Python tests run on it, the README's first show among them. This is the release gate's test ([vision.md](vision.md#the-release-gate)).
4. **The GitHub release** of the tag, its notes the tag's message and its files the same wheels and source: the project's latest, or a pre-release for a release candidate.
5. **Homebrew's formula** (`tools/tap.py`, from `tools/socpuppet.rb.in`), installed from a tap of its own and tested on a Mac of each processor: the release's macOS wheel for that processor, from the GitHub release, into Homebrew's Python, with libslirp beside it.
6. **The tap**: the formula, pushed to `homebrew-socpuppet` under the same account. A release candidate leaves the tap alone.
7. **Installed from the tap**: `brew update`, then `brew install cphurley82/socpuppet/socpuppet` on a Mac of each processor, then the front door on the Python it went into. With the installs from PyPI, this is the gate's test.

`uv run python tools/ci.py pypi github-release tap-push` says what each would publish and publishes nothing: only CI's run of a tag of this repository publishes. `uv run python tools/tap.py rehearse` installs the formula from a tap of its own here, tests it and removes it, with a macOS wheel of each processor in `build/wheelhouse` (a nightly run's `wheels-macos-latest` and `wheels-macos-26-intel`). ⚠️ It brings Homebrew's list of formulae up to date, but upgrades nothing and autoremoves nothing: a plain `brew uninstall` takes every dependency no formula needs any more, and a QBox built against Homebrew's gnutls stops loading when gnutls goes.

### Making one

💡 A release candidate rehearses all of it: a version of `X.Y.ZrcN` is published to PyPI as a pre-release, which `pip install socpuppet` passes over, and to GitHub as one, and the tap is left alone.

1. In a pull request, set the version in `pyproject.toml`; merge it.
2. On main, with the nightly tier green, all three of its verdicts, **Linux passed**, **Arm Mac passed** and **Intel Mac passed**: `git tag -a vX.Y.Z -m "<the notes>" && git push origin vX.Y.Z`.
3. Approve the `pypi` environment when the run waits for it.

If a job fails, run the failed jobs again: what was published is kept, and nothing is published twice. Before PyPI has the version, the tag can be deleted and pushed again; after, the version is spent, and the next one is a new pull request.

### Before the first release

What GitHub and PyPI need of the maintainer, once:

1. **PyPI**: an account with two-factor authentication, and under its **Publishing**, a pending trusted publisher for the project `socpuppet`: this repository, the workflow `release.yml`, the environment `pypi`. The project is made by the first publish.
2. **The `pypi` environment**, in this repository's settings: the maintainer as its required reviewer, and its deployments limited to tags `v*`.
3. **The tap**: a public repository `homebrew-socpuppet` under the same account, with a README on its `main`.
4. **`TAP_TOKEN`**: a fine-grained token with read and write of the tap's contents and nothing else, as this repository's Actions secret of that name. It expires, and the tap's push fails at its clone until it is renewed.

## How changes are made

Test-first, following `.claude/skills/tdd`: state the behavior as "in scenario X, Y happens", write one test for it, watch it fail, then write just enough code. Tests are named for the scenario and the outcome, and drive real blocks through their public interfaces.

## Dependencies

Pinned in `cmake/Dependencies.cmake` and fetched at configure time. Third-party licenses are listed in `THIRD_PARTY_NOTICES.md`.

The register maps in `regs/` are written in SystemRDL, the industry's language for register maps, and compiled by [systemrdl-compiler](https://github.com/SystemRDL/systemrdl-compiler) (MIT), which `uv sync` installs with the linters. It is a developer's tool and not a dependency of the package: what `tools/regs.py` generates with it is checked in, so a build needs only a compiler and an installed socpuppet has no use for it. ⚠️ After changing a `.rdl`, run `uv run python tools/lint.py --fix`, and then `firmware/build.py`, because the firmware images are built from the generated headers too.

SCC needed a few accommodations to build inside this tree, each commented where it is made: two small patches (`cmake/patches/`), one to a configure-time probe and one so that clang-tidy can read the headers of CCI (SystemC's configuration library) it bundles, its install rules switched off, our SystemC declared as already found, and Boost.Filesystem linked explicitly.

QBox, the second CPU, is not fetched at all: `tools/build_qbox.py` builds it at its pin, applying `cmake/patches/qbox-*.patch` to it and `libqemu-*.patch` to the QEMU it fetches ([QBox, the second hart](#qbox-the-second-hart)).

DBT-RISE-RISCV, the CPU model, is built by its own CMake as a static library, with the patches named `dbt-rise-*` in `cmake/patches/`, to it and to the core library under it, and a few accommodations of the same kind. ⚠️ `git apply` does not apply a patch twice. When a patch file changes, or a build tree still holds a dependency patched the old way, delete `build/<tree>/_deps/<dependency>-*` and configure again.

🎓 **Making a patch when others are stacked on the same file.** The patches of one project are applied in the order `cmake/Dependencies.cmake` lists them, each to what the ones before it left, so a new one is a diff against exactly that. Work in a build tree's copy (`build/dev/_deps/<dependency>-src`), which is a git checkout with every patch applied and nothing committed. To get the diff of yours alone, put the earlier patches in that checkout's index and compare the working tree with it: `git reset -q`, then `git apply --cached` each earlier patch in order, then `git diff > cmake/patches/<project>-<what>.patch`. ⚠️ Three things go wrong otherwise. A diff against the checkout's `HEAD` has every earlier patch in it. An index that still holds a draft of your own patch gives you only what changed since the draft. And to change a patch that has later ones stacked on it, take those out of the working tree first (`git apply -R`, last one first) and put them back afterwards. Then delete the dependency from the build tree and configure again, so that the whole list is applied from scratch, which is the test that it can be.

📮 A change to someone else's code is a `git apply` file in `cmake/patches/`, and the same commit adds an entry to [upstream.md](upstream.md) saying what is wrong, how to see it and what to propose. That page is the list to work from when the fixes are sent upstream.

## Keeping the tools current

Dependabot is GitHub's bot for stale pins. Once a week it looks at the versions this repository has pinned, and where a newer one is out it opens a pull request that moves the pin, with the release notes in its description. Its orders are in `.github/dependabot.yml`. It watches two things here, and bundles each into one pull request a week, so that there is one to read and not twelve:

- **`actions`**: the GitHub Actions that the workflows and `.github/actions/setup` use.
- **`tools`**: the developer tools in `uv.lock`, which are the linters, cmake, pytest, gcovr and cibuildwheel, and the exact `==` pins in `pyproject.toml`, such as clang-format's and clang-tidy's.

It does not touch `cmake/Dependencies.cmake`, `firmware/versions.toml`, or the pins in `tools/build_qbox.py` and `tools/build_pciem.py`. Those are the models and the firmware, and moving one is a decision with tests behind it, made by hand.

A bot's pull request is handled like anyone's. CI's quick tier runs on it, and if it is green, merge it; `uv sync` then picks the new versions up. If it is red, a tool's new version has changed its mind about something, most often clang-tidy with a new check, or a renamed one that a wildcard in `.clang-tidy` now reaches. New checks are adopted, not switched off ([style.md](style.md#the-c-tools)), so:

1. Cut a branch of our own from `main`.
2. Cherry-pick the bot's one commit onto it and `uv sync`, so the new versions are what you work with.
3. Fix the code, in commits of their own.
4. Before pushing, put the bot's commit last, so that every commit before it passes with the old versions too.
5. Land the branch the usual way. Dependabot sees that `main` has the versions and closes its own pull request.

⚠️ Do not leave a red one open and wait. Next week the bot closes it and opens a fresh one with the same failure and more besides: one `tools` pull request sat red for eleven days until clang-tidy 23 was adopted ([history/lessons.md](history/lessons.md#building-and-machines)).

💡 A version the bot must not take has an `ignore` entry in `.github/dependabot.yml`, with its reason beside it, like the cap on setuptools ([upstream.md](upstream.md#pyfatfs)). The `wheel` job, which is cibuildwheel's, runs only in the nightly tier, so a cibuildwheel bump is proven the night after it lands, or before, with `gh workflow run nightly.yml --ref BRANCH`.
