# What CI runs, and when 🌙

This page says what socpuppet's CI runs, when it runs it, how to read what it says, and how to start the nightly run by hand. CI (continuous integration) is GitHub building and testing every change on its own machines. A **run** is one go of a workflow, the list of jobs in a file under `.github/workflows/`, and a **job** is one part of it, on one machine.

[![Nightly](https://github.com/cphurley82/socpuppet/actions/workflows/nightly.yml/badge.svg?branch=main)](https://github.com/cphurley82/socpuppet/actions/workflows/nightly.yml) [![CI](https://github.com/cphurley82/socpuppet/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/cphurley82/socpuppet/actions/workflows/ci.yml)

The two badges, here and at the top of the README, say how main's latest run of each tier went: **Nightly** the nightly tier's, **CI** the quick tier's. Click a badge for its runs, and a run for each machine's jobs. ⚠️ **Nightly** is red when any machine's jobs did not pass, a Mac that GitHub never started among them: the run's [three verdicts](#three-chains-in-the-nightly) say which.

## Three tiers

| Tier | Workflow | When | What |
|---|---|---|---|
| Quick | `.github/workflows/ci.yml` | every push to main and every pull request, in about half an hour | lint, the firmware, `test-quick` (the `quick` test preset), QBox's build and `qbox-quick` (the `qbox-quick` preset), clang-tidy, `coverage-quick` (the quick preset's tests, measured, in a build with libvfio-user, SIL Kit and PyTorch, so that the accelerator blade's tests run) and the sanitizers, all on Linux; and on main `images`, which publishes the firmware images a wheel fetches, the first time main passes with new sources ([development.md](development.md#firmware)) |
| 🌙 Nightly | `.github/workflows/nightly.yml` | every night, and by hand | every test: the quick tier's jobs again but its three quick ones, which `test`, `qbox` and `coverage` take the place of with every boot, the whole suite on QBox and the whole suite's coverage; and twister, QBox in one command, a real host's tests in a QEMU guest, the wheels (the installable Python packages) and the devcontainer on both Ubuntus. On every machine CI has, Ubuntu and macOS, Intel and Arm |
| Release | `.github/workflows/release.yml` | on the tag of a version | checks the release and builds it ([The release](development.md#the-release)) |

💡 The quick tier runs on Linux alone because GitHub runs only five Macs at a time for an account, and a pull request's Mac waited behind the nightly tier's; what breaks on a Mac alone is found that night. ⚠️ On an Intel Mac, `tools/ci.py --quick` runs the `quick-without-boots` preset in place of `quick`, since a boot of Linux takes minutes there. Its tests wait three times as long for a boot too (`patience_factor` in `socpuppet.pytest_plugin`), so a limit that would catch a script looping for ever does not catch four boots at once. And on any Mac `tools/ci.py` skips the coverage jobs, saying why: they measure in a build with libvfio-user, which is Linux's alone ([Coverage](development.md#coverage)).

✅ The quick tier's last job, **CI passed**, waits for every other job of the tier and fails if one of them failed or was cancelled; it is the one check main's ruleset requires, and it stands for Linux alone, as the tier does, so no pull request waits for a Mac. A job added to the tier blocks a merge with no change to the ruleset. A pull request lands by `gh pr merge N --auto --rebase`, which merges it once CI passed is green and the branch is up to date with main; to bring it up to date, rebase it onto main and push (or press GitHub's **Update branch** and choose rebase), and CI runs again. ⚠️ GitHub's rebase and merge writes each commit again, so the commits on main have new hashes, not the branch's.

## Three chains in the nightly

GitHub has plenty of Linux runners and few Macs, and some nights it never starts one. So the nightly's jobs are in three chains, Linux, the Arm Mac (Apple silicon) and the Intel Mac, and each ends in a **verdict**, a job that is green when every job of its chain passed:

```mermaid
flowchart LR
    subgraph linux["🐧 Linux"]
        lfree["checks, coverage, wheels,<br/>QBox's build, tidy,<br/>QBox in one command"] --> lv["✅ Linux passed"]
        firmware["firmware"] --> lboots["tests, tests on QBox, twister,<br/>a real host, the devcontainers"] --> lv
    end
    subgraph arm["The Arm Mac"]
        aboots["tests, tests on QBox,<br/>twister"] --> av["✅ Arm Mac passed"]
        afree["wheels, Zephyr,<br/>QBox's build, tidy,<br/>QBox in one command"] --> av
    end
    subgraph intel["The Intel Mac"]
        iboots["tests, tests on QBox"] --> iv["✅ Intel Mac passed"]
        ifree["wheels, QBox's build,<br/>QBox in one command"] --> iv
    end
    firmware --> aboots
    firmware --> iboots
```

The tests on QBox wait for QBox's build of their own chain too, as tidy does; on the Arm Mac, twister and the tests on QBox wait for its Zephyr as well, which twister builds its images from; and every chain waits for the gate, **Anything to do tonight?** ([below](#why-by-hand-and-the-run-that-skips)).

- **No job on Linux waits for a Mac**, nor either Mac for the other. A Mac without a runner fails its own verdict, and **Linux passed** says how the code did.
- **Both Macs wait for the firmware**, which is built once, on Linux: an image for a RISC-V board is the same file whatever machine simulates it, and GitHub's Macs have no Docker to build Linux's in. If the firmware fails, the Macs' tests are skipped, and a verdict fails on a skipped job too: a machine that tested nothing has not passed.
- **A Mac's red verdict can wait, until a release.** Open it: "The job was not acquired by Runner" means that GitHub had no Mac to give, and says nothing about the code. The release tier is the exception to all this: its wheels are one job for every machine, and nothing goes to PyPI until each has passed.
- **A job with QBox in it has five hours**, where GitHub's own limit is six: QBox's build, the tests on QBox, QBox in one command and tidy, in both tiers. They take under an hour on Linux and an Arm Mac. An Intel Mac has no ready-built Homebrew packages any more and compiles its own first, CMake and Python among them, which took 1 h 41 min of one night's run ([upstream.md](upstream.md#an-intel-mac-gets-no-new-bottles-so-a-package-is-hours-of-compiling)).
- 💡 **Why each chain calls the shared workflows itself.** A job that needs another waits for all of its machines, so one job with every machine in its matrix ties them together. One Arm Mac that never started once skipped the tests on Linux that way.

## Starting the nightly by hand

On GitHub's site: the **Actions** tab, then **Nightly** in the list on the left, then the **Run workflow** button on the right. Leave the branch at `main` (or pick a branch to run its whole suite before it merges) and press the green **Run workflow**.

From the command line, with [GitHub's `gh`](https://cli.github.com):

```sh
gh workflow run nightly.yml                    # tonight's run, on main
gh workflow run nightly.yml --ref BRANCH       # a branch's whole suite, before it merges
gh run list --workflow nightly.yml --limit 5   # the latest runs, and how each went
gh run watch                                   # follow a run as it goes
```

## Why by hand, and the run that skips

GitHub's schedule is best effort: it has started the nightly run four to eight hours after the time it was given, and later as the weeks went on, so the results arrived around lunch rather than breakfast. So the night's run is started by hand in the evening, and the scheduled run is the backup. When the scheduled run comes along, its first job, **Anything to do tonight?** (`tools/nightly_gate.py`), asks GitHub whether a run by hand took the same commit in the last day. If one did and it passed, or is still going, the scheduled run skips everything else: it shows one green job and the rest skipped. If the run by hand failed, the scheduled run goes ahead and tries the commit again, so a failure that was the night's rather than the code's (a runner that went away or never came, a fetch that timed out) gets a second go, on every machine, and the **Nightly** badge stays red until a run passes.

The gate stays out of the way otherwise:

- A run by hand always runs.
- A run by hand that failed, timed out, was cancelled or never started does not count: only a pass, or a run still going, does.
- A quiet night with no run by hand runs as before, even on a commit an earlier night ran, because what changes outside the repository (a new `macos-latest`, a new release of something fetched) is what the nightly is also there to catch.
- A scheduled run that skipped does not count for the next night, so a quiet main is still tested every night.
- If the gate cannot ask GitHub, it says so as a warning and runs. A gate that is broken should cost a night's minutes, not a night's tests.

😄 So the scheduled run turns up in the morning, finds the stage swept and the audience gone home, and takes a bow anyway.

## Running CI's jobs here

Every job but **CI passed**, the nightly's verdicts and the gate is a thin wrapper around `tools/ci.py`, so the same command runs it on your machine: [Running CI's jobs here](development.md#running-cis-jobs-here).
