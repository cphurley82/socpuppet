""".github/workflows, held to the jobs tools/ci.py runs.

Each workflow is written by hand, and each of its jobs but the gate and the
verdicts is a thin wrapper: GitHub's plumbing (a checkout, then
.github/actions/setup's packages, caches and artifacts) around a step that
runs `uv run python tools/ci.py run JOB`. A tier's workflow has its own jobs
and calls the workflows that several tiers, or several of its chains, share.
These tests keep the two to the same jobs, so that what a developer runs
here is what CI runs.

A chain is a tier's jobs on one kind of machine: Linux, the Arm Mac or the
Intel Mac. These tests keep a job on Linux from waiting for a Mac.
"""

import collections
import fnmatch
import importlib.util
import itertools
import json
import os
import platform
import re
import subprocess
import sys
import tomllib
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[2]
WORKFLOWS = REPO / ".github" / "workflows"
# How a job of the workflow runs a job of the runner.
RUN = "uv run python tools/ci.py run "
# A GitHub runner of Ubuntu, as a label names it.
UBUNTU = re.compile(r"ubuntu-\d+\.\d+(?:-arm)?")
# The job that publishes what the tests booted. It tests nothing, so the
# nightly tier has no need of it, and waits for QBox's verdict without running
# QBox.
PUBLISHES_THE_IMAGES = "images"
# The job that checks a release (tools/release.py check).
CHECKS_THE_RELEASE = "release-check"
# The dependency group of the linters, as docs/upstream.md names it.
LINT_GROUP = "lint"
# Where the setup action keeps uv's cache, and how its keys name the uv
# that setup-uv installed.
UV_CACHE = "build/uv-cache"
UV_VERSION = "${{ steps.uv.outputs.uv-version }}"
# The key of a cache kept under the key its restore step looked for.
KEPT = re.compile(r"\$\{\{ steps\.\w+\.outputs\.cache-primary-key \}\}")


def load_runner():
    spec = importlib.util.spec_from_file_location(
        "ci", REPO / "tools" / "ci.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


RUNNER = load_runner()
JOBS = {job.name: job for job in RUNNER.JOBS}
TIER = RUNNER.Tier
TIER_FILES = {tier.value for tier in TIER}
# The jobs that publish a GitHub release, the images' and socpuppet's own,
# and the job that publishes socpuppet to PyPI.
PUBLISH_GITHUB_RELEASES = {
    (TIER.QUICK.value, PUBLISHES_THE_IMAGES),
    (TIER.RELEASE.value, "github-release"),
}
PUBLISHES_TO_PYPI = (TIER.RELEASE.value, "pypi")
# The tiers that build the firmware and boot it. The release tier builds
# no firmware of its own.
BUILD_THE_FIRMWARE = (TIER.QUICK, TIER.NIGHTLY)
# Each workflow, and its jobs, by its file's name.
WORKFLOW_DEFINITIONS = {
    path.name: yaml.safe_load(path.read_text())
    for path in sorted(WORKFLOWS.glob("*.yml"))
}
WORKFLOW_FILES = {
    file: definition["jobs"]
    for file, definition in WORKFLOW_DEFINITIONS.items()
}
# How a job calls a workflow others call too, and what it hands it: the
# machines, which the called workflow's matrices are made of.
CALLED = "./.github/workflows/"
MACHINES = "${{ fromJSON(inputs.os) }}"
# The action every job takes its setup from, and what it does with what it
# is given.
SETUP = "./.github/actions/setup"
SETUP_ACTION = yaml.safe_load(
    (REPO / ".github" / "actions" / "setup" / "action.yml").read_text()
)
# The action a coverage job shows its figures and keeps its reports with.
COVERAGE_REPORT = "./.github/actions/coverage-report"
COVERAGE_REPORT_ACTION = yaml.safe_load(
    (
        REPO / ".github" / "actions" / "coverage-report" / "action.yml"
    ).read_text()
)
# How big the setup action lets a build's compiler cache grow.
(SETUP_CCACHE_MAXSIZE,) = re.findall(
    r"CCACHE_MAXSIZE=(\w+)",
    (REPO / ".github" / "actions" / "setup" / "action.yml").read_text(),
)
# The setup action's step that installs the system's packages.
(INSTALLS_THE_PACKAGES,) = [
    step
    for step in SETUP_ACTION["runs"]["steps"]
    if "PACKAGES" in step.get("env", {})
]
# The sets of packages it installs, by name: the patterns of its script's
# case.
PACKAGE_SETS = set(
    re.findall(r"^ +(\w+)\)$", INSTALLS_THE_PACKAGES["run"], re.MULTILINE)
)
# What every runner of GitHub's has already, of what a build tool of ours
# says it needs, by its Ubuntu package.
ON_EVERY_RUNNER = {"git", "build-essential"}
# The quick tier's CI passed check, which runs nothing of the runner's:
# GitHub reports a job as a check by the job's name.
CI_PASSED = "CI passed"
# The nightly tier's gate, which runs nothing of the runner's either: it
# says whether a scheduled run has anything to do, and the rest wait for it.
GATE = "Anything to do tonight?"
# The nightly tier's verdicts, by the kind of machine each is on: a check
# that waits for that chain's jobs and says whether they passed.
VERDICTS = {
    "Linux": "Linux passed",
    "Arm Mac": "Arm Mac passed",
    "Intel Mac": "Intel Mac passed",
}
# The jobs that run nothing of the runner's, by their names.
PLUMBING = {CI_PASSED, GATE, *VERDICTS.values()}
# Each workflow's jobs, by its file's name, less the plumbing: those that
# run the runner's, and those that call a workflow.
WRAPPING_JOBS = {
    file: {
        name: job
        for name, job in jobs.items()
        if job.get("name") not in PLUMBING
    }
    for file, jobs in WORKFLOW_FILES.items()
}
# Each job as it is written, in the workflow it is written in, by its name,
# less the jobs that call a workflow; and every one of them, with where it
# is, as file: job.
DEFINED = {
    file: {name: job for name, job in jobs.items() if "uses" not in job}
    for file, jobs in WRAPPING_JOBS.items()
}
DEFINED_JOBS = [
    (f"{file}: {name}", file, name, job)
    for file, jobs in DEFINED.items()
    for name, job in jobs.items()
]
# Every step of every job, and of the setup action, with where it is.
EVERY_STEP = [
    *(
        (where, step)
        for where, _, _, job in DEFINED_JOBS
        for step in job["steps"]
    ),
    *((SETUP, step) for step in SETUP_ACTION["runs"]["steps"]),
    *(
        (COVERAGE_REPORT, step)
        for step in COVERAGE_REPORT_ACTION["runs"]["steps"]
    ),
]

# A job that builds QBox, or runs on what that built, is given five hours, an
# hour less than GitHub's own limit. Most take under one. ⚠️ An Intel Mac's
# are what need it: Homebrew has no bottles for one any more, so its packages
# are compiled first (docs/upstream.md), which took 1 h 41 min of the three
# hours these jobs had, and the tests were still running when those were up.
QBOX_TIME_LIMIT = 300

# The Ubuntu a job runs on unless it says otherwise, on Intel or on Arm.
DEFAULT_UBUNTU = "ubuntu-26.04"
DEFAULT_UBUNTUS = {DEFAULT_UBUNTU, f"{DEFAULT_UBUNTU}-arm"}
# The oldest Ubuntu socpuppet supports, with an older GCC and older system
# libraries. These jobs run on it too: the build and the tests, and QBox,
# which links the most of the system's libraries. QBox's job restores the
# same Zephyr and SDK there as on the default (PORTABLE_CACHES).
OLDEST_UBUNTU = "ubuntu-24.04"
ON_THE_OLDEST_UBUNTU_TOO = {
    "test",
    "qbox-build",
    "qbox",
}
# The Apple silicon Macs a job may run on: the oldest socpuppet supports,
# which keeps the older Xcode and SDK honest, and whichever is the newest.
# An Intel Mac, as a label names it.
APPLE_SILICON = {"macos-15", "macos-latest"}
INTEL_MAC = re.compile(r"macos-\d+-intel")
# The workflow that builds QBox, which the jobs on QBox's CPU take.
QBOX_BUILD = "qbox-build.yml"
# The jobs that run Homebrew's formula, which is for a Mac alone.
ON_A_MAC_ALONE = {"tap", "tap-installed"}
# The caches whose contents run on any Linux of the same processor, as on
# any Mac: the Zephyr SDK's prebuilt tools, its LLVM, and Zephyr with a venv
# on uv's own Python. One copy serves every Ubuntu.
PORTABLE_CACHES = {"sdk", "zephyr", "llvm"}
# What in a key names the runner a job runs on: its matrix's entry, or the
# runner's image and its architecture, which the setup action writes down.
NAMES_THE_RUNNER = ("${{ matrix.os }}", "${{ env.UV_CACHE_MACHINE }}")


# A job of the quick tier that runs some of what one of the nightly tier
# runs, by the name of the nightly's: the quick tests are the dev tests
# but most of the long ones, on either hart, and measured for coverage.
NIGHTLY_COUNTERPART = {
    "test-quick": "test",
    "qbox-quick": "qbox",
    "coverage-quick": "coverage",
}


def test_each_workflow_is_a_tiers_or_one_called_more_than_once_by_its_jobs_tiers():
    assert sorted(path.name for path in WORKFLOWS.iterdir()) == sorted(
        WORKFLOW_DEFINITIONS
    )
    assert set(WORKFLOW_DEFINITIONS) >= TIER_FILES
    for file in set(WORKFLOW_DEFINITIONS) - TIER_FILES:
        assert set(triggers_in(file)) == {"workflow_call"}, file
        callers = {tier for tier in TIER if file in called_by(tier)}
        assert len(calls_of(file)) >= 2, file
        for name in DEFINED[file]:
            assert set(JOBS[name].tiers) == callers, f"{file}: {name}"


def test_each_workflow_has_a_job_for_each_job_of_its_tier_and_no_other():
    for tier in TIER:
        assert set(jobs_of(tier)) == {
            name for name, job in JOBS.items() if tier in job.tiers
        }, tier.value


def test_each_job_is_written_once():
    # So that the copies of a job of several tiers, or of several chains,
    # cannot drift apart: there is one, in a workflow each of them calls.
    for name in JOBS:
        assert (
            len([file for file, jobs in DEFINED.items() if name in jobs]) == 1
        ), name


def test_each_machine_the_quick_tier_runs_a_job_on_the_nightly_runs_it_on_too():
    quick = jobs_of(TIER.QUICK)
    nightly = jobs_of(TIER.NIGHTLY)
    for name, job in quick.items():
        if name == PUBLISHES_THE_IMAGES:
            continue
        counterpart = nightly[NIGHTLY_COUNTERPART.get(name, name)]
        assert set(runners(job)) <= set(runners(counterpart)), name


def test_the_quick_tier_runs_on_ubuntu_alone():
    # GitHub runs five Macs at a time for an account, and the nightly
    # tier's are ahead of a pull request's in the queue: what breaks on a
    # Mac alone is found at night.
    for name, job in jobs_of(TIER.QUICK).items():
        for machine in runners(job):
            assert UBUNTU.fullmatch(machine), f"{name}: {machine}"


def test_an_apple_silicon_mac_is_the_oldest_by_name_or_the_newest_as_macos_latest():
    # So a new macOS reaches the nightly tier the day GitHub makes it the
    # latest, with no workflow to edit. An Intel Mac keeps its version:
    # GitHub has no macos-latest-intel.
    for where, _, job in WORKFLOW_JOBS:
        for machine in runners(job):
            if machine.startswith("macos-") and not INTEL_MAC.fullmatch(
                machine
            ):
                assert machine in APPLE_SILICON, f"{where}: {machine}"


def test_a_push_to_main_and_a_pull_request_start_the_quick_tier():
    triggers = triggers_of(TIER.QUICK)
    assert "main" in triggers["push"]["branches"]
    assert "pull_request" in triggers


def test_only_a_schedule_or_a_person_starts_the_nightly_tier():
    triggers = triggers_of(TIER.NIGHTLY)
    assert set(triggers) == {"schedule", "workflow_dispatch"}


def test_only_a_tag_of_a_version_starts_the_release_tier():
    # Pushed by hand, on a commit of main (docs/development.md).
    assert triggers_of(TIER.RELEASE) == {"push": {"tags": ["v*"]}}


def test_no_tier_queues_behind_another():
    # Runs of one concurrency group wait for each other, and a newer one
    # waiting takes the place of an older one. A group's fixed part, before
    # anything GitHub fills in, keeps one tier's apart from another's.
    for one, other in itertools.permutations(TIER, 2):
        assert not fixed_part_of_group(one).startswith(
            fixed_part_of_group(other)
        ), (one.value, other.value)


def test_the_quick_tier_has_a_ci_passed_check_that_needs_every_other_job():
    # So that a job added to the tier blocks a merge until it passes, with
    # no change to the ruleset.
    jobs = WORKFLOW_FILES[TIER.QUICK.value]
    passed = ci_passed()
    assert set(needs_of(jobs[passed])) == set(jobs) - {passed}


def test_the_ci_passed_check_runs_whatever_the_jobs_it_needs_did():
    # A required check that was skipped counts as passed (ci.yml says why
    # not !cancelled()).
    check = WORKFLOW_FILES[TIER.QUICK.value][ci_passed()]
    assert condition_of(check) == "always()"


def test_the_ci_passed_check_fails_when_a_job_it_needs_failed_or_was_cancelled():
    # A job skipped by its own condition passes, as GitHub counts it.
    assert not ci_passed_fails(["success", "skipped"])
    assert ci_passed_fails(["success", "failure"])
    assert ci_passed_fails(["success", "cancelled"])


def test_no_job_waits_for_a_job_on_another_kind_of_machine_but_the_firmware():
    # GitHub has few Macs, and some nights starts none: one Mac without a
    # runner once skipped most of the nightly's jobs on Linux. The firmware
    # is built on Linux alone, for every machine. A release is the
    # exception: it waits for every machine, on purpose.
    for tier in (TIER.QUICK, TIER.NIGHTLY):
        jobs = WRAPPING_JOBS[tier.value]
        for name in jobs:
            for other in waits_for(name, jobs) - {"firmware"}:
                assert chain_of(tier, other) == chain_of(tier, name), (
                    f"{tier.value}: {name} waits for {other}"
                )


def test_the_firmware_every_kind_of_machine_waits_for_is_built_on_linux():
    for tier in BUILD_THE_FIRMWARE:
        assert chain_of(tier, "firmware") == "Linux"


def test_the_nightly_tier_has_a_verdict_for_each_kind_of_machine_on_all_its_jobs():
    jobs = WORKFLOW_FILES[TIER.NIGHTLY.value]
    for chain in VERDICTS:
        in_the_chain = {
            name
            for name in WRAPPING_JOBS[TIER.NIGHTLY.value]
            if chain_of(TIER.NIGHTLY, name) == chain
        }
        assert in_the_chain, chain
        assert set(needs_of(verdict_on(chain))) == {
            *in_the_chain,
            gate_of(TIER.NIGHTLY),
        }, chain
    for name, job in jobs.items():
        waited = {jobs[need].get("name") for need in needs_of(job)}
        assert not waited & set(VERDICTS.values()), name


def test_a_verdict_is_given_whatever_its_jobs_did_and_from_linux():
    for chain in VERDICTS:
        verdict = verdict_on(chain)
        assert runs(verdict, gate_says="true", results=["success", "failure"])
        assert not runs(verdict, gate_says="false"), chain
        assert verdict["runs-on"] == DEFAULT_UBUNTU, chain


def test_a_verdict_passes_only_when_every_job_of_its_chain_passed():
    # A job skipped is one whose needs did not pass, the firmware among
    # them, which is Linux's: a Mac that tested nothing has not passed.
    for chain in VERDICTS:
        verdict = verdict_on(chain)
        assert not check_fails(verdict, ["success", "success"]), chain
        for result in ("failure", "cancelled", "skipped"):
            assert check_fails(verdict, ["success", result]), chain


def test_a_release_publishes_nothing_until_every_kind_of_machine_has_passed():
    # A Mac without a runner stops a release: a job whose needs did not all
    # pass is skipped, unless a condition of its own says otherwise.
    release = WRAPPING_JOBS[TIER.RELEASE.value]
    (wheel,) = callers_of("wheel", release)
    built_on = {
        kind_of(machine) for machine in runners(jobs_of(TIER.RELEASE)["wheel"])
    }

    assert built_on == set(VERDICTS)
    for name, job in release.items():
        assert not condition_of(job), name
    for name in {"pypi", "github-release", "tap-push"}:
        assert wheel in waits_for(name, release), name


def test_the_nightly_tier_has_a_gate_that_waits_for_nothing():
    # A scheduled run comes hours late, often to a commit a run by hand has
    # taken already (tools/nightly_gate.py).
    jobs = WORKFLOW_FILES[TIER.NIGHTLY.value]
    gate = jobs[gate_of(TIER.NIGHTLY)]
    assert needs_of(gate) == []
    assert condition_of(gate) == ""


def test_the_nightly_tiers_gate_answers_with_what_its_tool_says():
    gate = WORKFLOW_FILES[TIER.NIGHTLY.value][gate_of(TIER.NIGHTLY)]
    (answer,) = [step for step in gate["steps"] if "run" in step]
    assert "tools/nightly_gate.py" in answer["run"]
    assert '>> "$GITHUB_OUTPUT"' in answer["run"]
    assert (
        gate["outputs"]["run"] == f"${{{{ steps.{answer['id']}.outputs.run }}}}"
    )
    assert "GH_TOKEN" in answer["env"]


def test_every_job_of_the_nightly_tier_waits_for_the_gate():
    jobs = WORKFLOW_FILES[TIER.NIGHTLY.value]
    gate = gate_of(TIER.NIGHTLY)
    for name in set(jobs) - {gate}:
        assert gate in waits_for(name, jobs), name


def test_a_job_of_the_nightly_tier_that_needs_the_gate_runs_only_when_it_says_to():
    jobs = WORKFLOW_FILES[TIER.NIGHTLY.value]
    gate = gate_of(TIER.NIGHTLY)
    for name, job in jobs.items():
        if gate in needs_of(job):
            assert runs(job, gate_says="true"), name
            assert not runs(job, gate_says="false"), name


def test_a_job_of_the_nightly_tier_with_a_condition_of_its_own_needs_the_gate():
    # !cancelled() and always() run a job whatever its needs did, so one
    # that waits for the gate only through another job would run past it.
    jobs = WORKFLOW_FILES[TIER.NIGHTLY.value]
    gate = gate_of(TIER.NIGHTLY)
    for name, job in jobs.items():
        if condition_of(job):
            assert gate in needs_of(job), name


def test_no_other_tier_has_a_gate():
    for tier in set(TIER) - {TIER.NIGHTLY}:
        assert all(
            job.get("name") != GATE
            for job in WORKFLOW_FILES[tier.value].values()
        ), tier.value


def test_each_job_of_a_workflow_waits_for_the_jobs_it_needs_and_no_more():
    # A job that needs any job of a called workflow waits for the whole of
    # it, and for nothing it does not need. What a job of a called workflow
    # needs of its caller's, the call waits for (below).
    for where, file, name, job in DEFINED_JOBS:
        waits = {
            need: called_jobs(WORKFLOW_FILES[file][need])
            if "uses" in WORKFLOW_FILES[file][need]
            else {need}
            for need in needs_of(job)
            if need in WRAPPING_JOBS[file]
        }
        missing = set(JOBS[name].needs) - set().union(*waits.values())
        if file in TIER_FILES:
            assert not missing, where
        else:
            assert not missing & workflows_jobs(file), where
        for need, jobs in waits.items():
            assert jobs & RUNNER.needed_by(JOBS[name]), f"{where}: {need}"


def test_each_call_of_a_workflow_waits_for_what_its_jobs_need_of_the_tiers():
    # A job of a called workflow cannot wait for a job of the caller's, so
    # the call waits for it: tidy.yml's for QBox's build.
    for tier in TIER:
        jobs = WORKFLOW_FILES[tier.value]
        in_the_tier = set(jobs_of(tier))
        for name, call in jobs.items():
            if "uses" not in call:
                continue
            called = called_jobs(call)
            wanted = {
                other
                for each in called
                for other in (*JOBS[each].needs, *JOBS[each].after)
                if other in in_the_tier and other not in called
            }
            waits = {
                need: called_jobs(jobs[need])
                if "uses" in jobs[need]
                else {need}
                for need in needs_of(call)
                if need in WRAPPING_JOBS[tier.value]
            }
            assert wanted <= set().union(*waits.values()), (
                f"{tier.value}: {name}"
            )
            # And for no more: a release's wheels alone wait for a verdict.
            useful = set().union(
                {CHECKS_THE_RELEASE},
                *(
                    RUNNER.needed_by(JOBS[each]) | set(JOBS[each].after)
                    for each in called
                ),
            )
            for need, made in waits.items():
                assert made & useful, f"{tier.value}: {name}: {need}"


def test_each_job_of_a_workflow_ends_by_running_itself_with_the_runner():
    for where, _, name, job in DEFINED_JOBS:
        named = jobs_run(job)
        assert named, where
        assert named[-1] == name, where


def test_each_job_of_a_workflow_runs_no_other_job_but_one_it_needs():
    for where, _, name, job in DEFINED_JOBS:
        assert set(jobs_run(job)[:-1]) <= RUNNER.needed_by(JOBS[name]), where


def test_no_other_step_runs_what_a_job_of_the_runner_runs():
    for where, step in EVERY_STEP:
        command = step.get("run", "")
        if command.startswith(RUN):
            continue
        for program in PROGRAMS:
            assert program not in command, f"{where}: {command}"


def test_only_the_jobs_that_publish_a_github_release_may_write_to_the_repository():
    writers = {
        (file, name)
        for file, jobs in WORKFLOW_FILES.items()
        for name, job in jobs.items()
        if job.get("permissions", {}).get("contents") == "write"
    }

    assert writers == PUBLISH_GITHUB_RELEASES


def test_only_the_job_that_publishes_to_pypi_may_ask_github_for_a_token_of_its_own():
    # PyPI's trusted publishing trusts a token GitHub gives this job alone.
    minting = {
        (file, name)
        for file, jobs in WORKFLOW_FILES.items()
        for name, job in jobs.items()
        if job.get("permissions", {}).get("id-token") == "write"
    }

    assert minting == {PUBLISHES_TO_PYPI}


def test_only_the_job_that_publishes_to_pypi_runs_in_pypis_environment():
    # Whose rules may ask a person to approve it before it runs.
    in_pypis_environment = {
        (file, name)
        for file, jobs in WORKFLOW_FILES.items()
        for name, job in jobs.items()
        if environment_of(job) == "pypi"
    }

    assert in_pypis_environment == {PUBLISHES_TO_PYPI}


def test_each_job_that_publishes_keeps_its_token_out_of_the_checkout():
    for file, name in PUBLISH_GITHUB_RELEASES | {PUBLISHES_TO_PYPI}:
        assert (
            checkout_of(WORKFLOW_FILES[file][name]).get("persist-credentials")
            is False
        ), name


def test_each_job_that_reads_a_tags_message_has_the_tags_as_they_were_pushed():
    # A checkout one commit deep fetches the tag as a lightweight one, with
    # no message: the check would refuse it, and the GitHub release would
    # take its notes from the commit's message instead.
    reading = [
        (where, job)
        for where, file, name, job in DEFINED_JOBS
        if file == TIER.RELEASE.value
        and ({"release-check", "github-release"} & {name})
    ]
    assert len(reading) == 2
    for where, job in reading:
        assert checkout_of(job).get("fetch-depth") == 0, where


def test_a_release_publishes_the_wheels_and_the_source_the_release_built():
    jobs = WORKFLOW_FILES[TIER.RELEASE.value]
    for file, name in PUBLISH_GITHUB_RELEASES | {PUBLISHES_TO_PYPI}:
        if file == TIER.RELEASE.value:
            assert "wheel" in waits_for(name, jobs), name
            assert any(
                setup.get("distributions", "").lower() == "true"
                for setup in setups_in(jobs[name])
            ), name


def test_what_the_setup_action_takes_of_a_release_is_what_its_jobs_upload():
    # A pattern that matches nothing downloads nothing, and says nothing:
    # a release would be published without its wheels.
    uploaded = {
        step["with"]["name"].replace("${{ matrix.os }}", machine)
        for job in jobs_of(TIER.RELEASE).values()
        for step in job["steps"]
        if step.get("uses", "").startswith("actions/upload-artifact@")
        for machine in runners(job)
    }
    taken = [
        step["with"].get("pattern") or step["with"]["name"]
        for step in SETUP_ACTION["runs"]["steps"]
        if "inputs.distributions" in step.get("if", "")
    ]

    assert taken
    for wanted in taken:
        assert fnmatch.filter(uploaded, wanted), wanted
    for name in uploaded:
        assert any(fnmatch.fnmatchcase(name, wanted) for wanted in taken), name


def test_a_release_is_installed_from_pypi_and_not_from_what_the_run_built():
    installed = WORKFLOW_FILES[TIER.RELEASE.value]["installed"]

    for setup in setups_in(installed):
        assert "distributions" not in setup
        assert "firmware" not in setup


def test_a_release_is_installed_once_pypi_has_it_and_waits_for_nothing_else():
    installed = WORKFLOW_FILES[TIER.RELEASE.value]["installed"]

    assert needs_of(installed) == ["pypi"]


def test_a_release_is_installed_on_every_machine_a_wheel_is_built_on():
    installed = WORKFLOW_FILES[TIER.RELEASE.value]["installed"]

    assert set(runners(installed)) == set(
        runners(jobs_of(TIER.RELEASE)["wheel"])
    )


def test_a_release_is_announced_on_github_once_it_installs_from_pypi():
    # The GitHub release is the project's latest: it says a version is out,
    # and pip must be able to install it everywhere first.
    jobs = WORKFLOW_FILES[TIER.RELEASE.value]

    assert "installed" in waits_for("github-release", jobs)


def test_the_job_that_publishes_the_images_runs_on_main_alone():
    # A pull request's token never gets to write, and its packages, which
    # nobody may have read yet, never run beside that token.
    job = WORKFLOW_FILES[TIER.QUICK.value][PUBLISHES_THE_IMAGES]

    assert job["if"] == "github.ref == 'refs/heads/main'"


def test_the_job_that_publishes_the_images_waits_for_the_tests_that_boot_them():
    job = WORKFLOW_FILES[TIER.QUICK.value][PUBLISHES_THE_IMAGES]

    assert {"test-quick", "qbox-quick"} <= set(needs_of(job))


def test_the_wheel_job_takes_no_firmware_from_the_jobs_that_build_it():
    # The images must come from the release: the checkout's own would prove
    # nothing about a wheel alone.
    for tier in (TIER.NIGHTLY, TIER.RELEASE):
        jobs = WRAPPING_JOBS[tier.value]
        # A release's check builds nothing; no other job comes first.
        for caller in callers_of("wheel", jobs):
            assert waits_for(caller, jobs) <= {CHECKS_THE_RELEASE}, caller
        assert all(
            "firmware" not in setup
            for setup in setups_in(jobs_of(tier)["wheel"])
        ), tier.value


def test_a_release_builds_every_wheel_the_nightly_tier_builds():
    # On the same machines, so that each wheel a user may install was
    # built and tested every night before it was published.
    assert set(runners(jobs_of(TIER.RELEASE)["wheel"])) == set(
        runners(jobs_of(TIER.NIGHTLY)["wheel"])
    )


def test_every_job_of_the_release_tier_but_the_check_waits_for_it():
    # Nothing is built for a tag that is not a release's.
    release = WRAPPING_JOBS[TIER.RELEASE.value]
    for name in jobs_of(TIER.RELEASE):
        if name != CHECKS_THE_RELEASE:
            for caller in callers_of(name, release):
                assert CHECKS_THE_RELEASE in waits_for(caller, release), name


def test_when_the_dependencies_key_changes_the_wheels_compiler_cache_starts_from_its_machines_last_one():
    # pyproject.toml is in its key, and a release's new version would build
    # every dependency again: ccache takes what still matches from the last.
    caches = wheels_compiler_caches()
    assert caches
    for cache in caches:
        key = cache["with"]["key"]
        [fallback] = cache["with"]["restore-keys"].splitlines()

        assert key.startswith(fallback)
        assert "hashFiles(" not in fallback
        assert "${{ matrix.os }}" in fallback


def test_the_wheels_compiler_cache_is_saved_by_mains_runs_alone():
    # As every build's is (the setup action): GitHub keeps 10 GB of caches
    # for a repository, and a tag's or a branch's copy is read by no other.
    saving = [
        cache
        for cache in wheels_compiler_caches()
        if cache["uses"].startswith("actions/cache@")
    ]
    assert saving
    for cache in saving:
        assert cache["if"] == "github.ref == 'refs/heads/main'"


def test_the_wheels_compiler_cache_is_kept_to_the_size_of_one_set_of_builds():
    # Started from the last, it would otherwise grow to ccache's 5 GB.
    wheel = jobs_of(TIER.NIGHTLY)["wheel"]
    with (REPO / "pyproject.toml").open("rb") as pyproject:
        passed = tomllib.load(pyproject)["tool"]["cibuildwheel"]["linux"][
            "environment-pass"
        ]

    assert wheel["env"]["CCACHE_MAXSIZE"] == SETUP_CCACHE_MAXSIZE
    # And told to the Linux wheels' container, where ccache runs.
    assert "CCACHE_MAXSIZE" in passed


def test_the_wheel_job_goes_without_the_linters():
    # It never lints, and two of them are builds that fetch from GitHub at
    # install time (docs/upstream.md). In the job's environment, uv leaves
    # the group out of every `uv run`, the runner's own and those it runs.
    with (REPO / "pyproject.toml").open("rb") as pyproject:
        groups = tomllib.load(pyproject)["dependency-groups"]
    wheel = jobs_of(TIER.NIGHTLY)["wheel"]

    assert wheel["env"]["UV_NO_GROUP"] == LINT_GROUP
    assert LINT_GROUP in groups


def test_qbox_in_one_command_starts_from_a_bare_checkout():
    # Its packages, and nothing another job built or a cache kept: what a
    # newcomer's machine has.
    nightly = WRAPPING_JOBS[TIER.NIGHTLY.value]
    job = jobs_of(TIER.NIGHTLY)["qbox-one-command"]

    for caller in callers_of("qbox-one-command", nightly):
        assert not waits_for(caller, nightly), caller
    assert all(
        set(setup) <= {"packages", "machine"} for setup in setups_in(job)
    )
    assert not [
        step
        for step in job["steps"]
        if "cache" in step.get("uses", "") or "download" in step.get("uses", "")
    ]


def test_each_job_sets_up_with_the_setup_action_alone():
    # So that uv and the system's packages are set up in one place.
    for where, step in EVERY_STEP:
        if where != SETUP:
            assert not step.get("uses", "").startswith("astral-sh/"), where
            for installer in ("apt-get", "brew"):
                assert installer not in step.get("run", ""), where


def test_setup_uv_is_pinned_to_a_release_dependabot_can_bump():
    # setup-uv publishes no major tag since v8, so a pin to one never moves.
    (step,) = [
        step
        for step in SETUP_ACTION["runs"]["steps"]
        if step.get("uses", "").startswith("astral-sh/setup-uv@")
    ]
    assert re.fullmatch(r"astral-sh/setup-uv@v\d+\.\d+\.\d+", step["uses"])


def test_each_set_of_packages_a_job_asks_for_is_one_the_setup_action_has():
    for where, _, _, job in DEFINED_JOBS:
        for given in setups_in(job):
            for name in given.get("packages", "").split():
                assert name in PACKAGE_SETS, f"{where}: {name}"


def test_on_a_mac_python_orgs_links_are_out_of_homebrews_way_as_it_installs(
    tmp_path,
):
    # The runner's image links python.org's Pythons into Homebrew's bin/,
    # where Homebrew will not link its own over them and fails
    # (docs/upstream.md).
    homebrews_bin = tmp_path / "prefix" / "bin"
    homebrews_bin.mkdir(parents=True)
    python_org = "/Library/Frameworks/Python.framework/Versions/3.15/bin"
    for name, target in {
        "python3.15": f"{python_org}/python3.15",
        "idle3.15": f"../../..{python_org}/idle3.15",
        "python3": "../Cellar/python@3.14/3.14.7/bin/python3",
    }.items():
        (homebrews_bin / name).symlink_to(target)

    found = what_brew_install_finds_in(homebrews_bin, tmp_path)

    assert found == ["python3"]


def what_brew_install_finds_in(homebrews_bin, scratch):
    """Install a Mac's packages with a stand-in for brew, which looks there."""
    found = scratch / "found"
    brew = scratch / "brew"
    brew.write_text(
        "#!/bin/sh\n"
        'case "$1" in\n'
        f"  --prefix) echo {homebrews_bin.parent} ;;\n"
        f"  install) ls {homebrews_bin} > {found} ;;\n"
        "esac\n"
    )
    brew.chmod(0o755)
    subprocess.run(
        ["bash", "-e", "-c", INSTALLS_THE_PACKAGES["run"]],
        env={
            "PATH": f"{scratch}{os.pathsep}{os.environ['PATH']}",
            "RUNNER_OS": "macOS",
            "PACKAGES": "cable",
            "COMPILER_CACHE": "",
        },
        check=True,
    )
    return found.read_text().split()


def test_the_setup_action_keeps_what_it_builds_for_the_machine_the_job_runs_on():
    # A tree's dependencies, its compiled files and QBox's build are the
    # runner's own, and a job on another runner would take them for its
    # own.
    for where, _, _, job in DEFINED_JOBS:
        for given in setups_in(job):
            if any(
                given.get(each) for each in ("tree", "qbox", "compiler-cache")
            ):
                assert given.get("machine") == job["runs-on"], where


def test_what_a_build_keeps_for_the_next_run_is_saved_by_mains_runs_alone():
    # GitHub keeps 10 GB of caches for a repository, and each pull request
    # saving its own copies of a build's took half of it.
    saving = [
        step
        for step in SETUP_ACTION["runs"]["steps"]
        if step.get("uses", "").startswith("actions/cache@")
    ]
    assert saving
    for step in saving:
        assert "github.ref == 'refs/heads/main'" in step["if"], step["name"]
    # uv's cache among them, and setup-uv keeping none of its own.
    assert any(step["with"]["path"] == UV_CACHE for step in saving)
    (uv,) = [
        step
        for step in SETUP_ACTION["runs"]["steps"]
        if step.get("uses", "").startswith("astral-sh/setup-uv@")
    ]
    assert uv["with"]["enable-cache"] is False


def test_when_uv_lock_changes_uvs_cache_starts_from_the_machines_last_one():
    # Cold, uv builds actionlint-py from source, and its build fetches from
    # GitHub, which failed a nightly (docs/upstream.md). uv's cache is
    # content-addressed, so the last one has what still matches.
    caches = uv_caches()
    assert caches
    for cache in caches:
        key = cache["with"]["key"]
        fallbacks = cache["with"]["restore-keys"].splitlines()

        assert "hashFiles('uv.lock')" in key
        # And from the last one of this uv's: setup-uv installs the latest,
        # and a uv that lays the cache out anew would find nothing in the
        # last one's, and an exact hit on the key would never save its own.
        assert UV_VERSION in key
        assert key.index(UV_VERSION) < key.index("hashFiles(")
        assert fallbacks
        for fallback in fallbacks:
            assert key.startswith(fallback)
            assert "hashFiles(" not in fallback
            assert any(runner in fallback for runner in NAMES_THE_RUNNER)


def test_every_job_that_keeps_uvs_cache_has_it_pruned_or_fills_it_with_nothing():
    # The runner prunes it after a job's last step (tools/ci.py); anything
    # else a job runs with uv, the nightly tier's gate among them, syncs no
    # environment, or GitHub would keep every wheel it downloaded.
    for where, command in uv_commands_besides_the_runner():
        assert command.startswith("uv run --no-project "), where


def test_the_setup_action_keeps_uvs_cache_under_build():
    # Under build/ beside the devcontainer's (tools/devcontainer.py), and
    # the same on every runner.
    told = re.findall(
        r"UV_CACHE_DIR=([^\s\"]+)",
        "\n".join(
            step.get("run", "") for step in SETUP_ACTION["runs"]["steps"]
        ),
    )
    assert told == [f"$GITHUB_WORKSPACE/{UV_CACHE}"]


def test_the_jobs_with_qbox_and_only_those_have_a_time_limit():
    with_qbox = {
        name
        for name, job in JOBS.items()
        if name != PUBLISHES_THE_IMAGES
        # QBox's packages are what a job that builds it needs.
        and ("qbox" in job.areas or "qbox-build" in RUNNER.needed_by(job))
    }
    for tier in TIER:
        jobs = jobs_of(tier)
        limits = {
            name: job["timeout-minutes"]
            for name, job in jobs.items()
            if "timeout-minutes" in job
        }
        assert limits == dict.fromkeys(
            with_qbox & set(jobs), QBOX_TIME_LIMIT
        ), tier.value


def test_a_job_that_takes_qbox_waits_for_its_build_on_each_machine_it_runs_on():
    # It takes the artifact of its own machine's build.
    for tier in (tier for tier in TIER if QBOX_BUILD in called_by(tier)):
        takers = takers_of("qbox", tier)
        assert takers, tier.value
        for caller, machine in takers:
            assert machine in made_before(caller, "qbox-build", tier), (
                f"{tier.value}: {caller}: {machine}"
            )


def test_a_job_that_takes_zephyr_waits_for_it_to_be_fetched_for_its_system():
    # From a cache of its own system and processor, which every Ubuntu
    # shares, and every Mac of a kind.
    takers = takers_of("zephyr", TIER.NIGHTLY)
    assert {kind_of(machine) for _, machine in takers} == {"Linux", "Arm Mac"}
    for caller, machine in takers:
        for fetch in ("fetch-sdk", "fetch-zephyr"):
            fetched = made_before(caller, fetch, TIER.NIGHTLY)
            assert kind_of(machine) in map(kind_of, fetched), (
                f"{caller}: {machine}"
            )


def test_clang_tidy_runs_at_night_whatever_qboxs_build_did_on_another_machine():
    # A chain builds QBox on more machines than clang-tidy runs on, and a
    # call waits for every machine of the workflow it needs: one failed
    # build would skip clang-tidy on them all. A machine whose own QBox
    # failed fails taking it, at the setup action's download.
    jobs = WORKFLOW_FILES[TIER.NIGHTLY.value]
    for caller in callers_of("tidy", jobs):
        assert runs(
            jobs[caller], gate_says="true", results=["success", "failure"]
        ), caller


def test_qboxs_cache_is_keyed_on_the_systems_version_beside_the_runners_name(
    tmp_path,
):
    # macos-latest moves to a new macOS under the same name, and QBox links
    # the system's libraries: a QBox built on the last macOS is not one for
    # this one.
    (job,) = WORKFLOW_FILES[QBOX_BUILD].values()
    ids = [step.get("id") for step in job["steps"]]
    restore = job["steps"][ids.index("qbox")]
    (naming,) = re.findall(
        r"steps\.([\w-]+)\.outputs\.version", restore["with"]["key"]
    )
    assert ids.index(naming) < ids.index("qbox")
    output = tmp_path / "output"
    subprocess.run(
        ["bash", "-c", job["steps"][ids.index(naming)]["run"]],
        env={
            **os.environ,
            "RUNNER_OS": {"Linux": "Linux", "Darwin": "macOS"}[
                platform.system()
            ],
            "GITHUB_OUTPUT": str(output),
        },
        check=True,
    )
    assert output.read_text() == f"version={this_systems_version()}\n"


def test_each_coverage_job_shows_and_keeps_its_report_whatever_its_floors_did():
    # A job below a floor fails at its last step: the figures are what say
    # by how much, and the line-by-line reports which lines.
    coverage = {name for name in JOBS if name.startswith("coverage")}
    for file, jobs in DEFINED.items():
        for name in coverage & set(jobs):
            (report,) = [
                step
                for step in jobs[name]["steps"]
                if step.get("uses") == COVERAGE_REPORT
            ]
            assert condition_of(report) == "always()", f"{file}: {name}"
            assert report["with"]["name"] == f"{name}-report", f"{file}: {name}"
    for step in COVERAGE_REPORT_ACTION["runs"]["steps"]:
        assert condition_of(step) == "always()", step["name"]


def test_a_job_on_several_machines_runs_on_each_whatever_the_others_do():
    for where, _, _, job in DEFINED_JOBS:
        if "matrix" in job.get("strategy", {}):
            assert job["strategy"]["fail-fast"] is False, where


def test_each_job_runs_on_the_default_ubuntu_and_only_the_named_few_on_the_oldest_too():
    for where, name, job in WORKFLOW_JOBS:
        if name in ON_A_MAC_ALONE:
            continue
        allowed = DEFAULT_UBUNTUS | (
            {OLDEST_UBUNTU} if name in ON_THE_OLDEST_UBUNTU_TOO else set()
        )
        ubuntus = ubuntus_of(job)
        assert ubuntus & DEFAULT_UBUNTUS, where
        assert ubuntus <= allowed, where


def test_the_tap_is_rehearsed_and_installed_on_each_mac_a_wheel_is_built_on():
    # Homebrew's formula installs the wheel of the Mac's own processor.
    jobs = jobs_of(TIER.RELEASE)
    macs = {
        machine
        for machine in runners(jobs["wheel"])
        if machine.startswith("macos-")
    }
    for name in ON_A_MAC_ALONE:
        assert set(runners(jobs[name])) == macs, name


def test_the_tap_is_rehearsed_once_the_github_release_has_its_wheels():
    # On a tag the formula installs the wheels from the GitHub release.
    jobs = WORKFLOW_FILES[TIER.RELEASE.value]

    assert "github-release" in waits_for("tap", jobs)


def test_the_tap_is_pushed_once_its_formula_installed_on_each_mac():
    jobs = WORKFLOW_FILES[TIER.RELEASE.value]

    assert "tap" in waits_for("tap-push", jobs)


def test_the_tap_is_installed_from_once_it_is_pushed():
    jobs = WORKFLOW_FILES[TIER.RELEASE.value]

    assert "tap-push" in waits_for("tap-installed", jobs)


def test_the_jobs_that_render_the_formula_take_the_wheels_it_names():
    jobs = WORKFLOW_FILES[TIER.RELEASE.value]
    for name in ("tap", "tap-push"):
        assert any(
            setup.get("distributions", "").lower() == "true"
            for setup in setups_in(jobs[name])
        ), name


def test_only_the_job_that_pushes_the_tap_is_given_its_token():
    given = {
        (file, name)
        for file, jobs in WORKFLOW_FILES.items()
        for name, job in jobs.items()
        if "secrets.TAP_TOKEN" in json.dumps(job)
    }

    assert given == {(TIER.RELEASE.value, "tap-push")}


def test_the_named_few_run_on_the_oldest_ubuntu_beside_the_default_every_night():
    nightly = jobs_of(TIER.NIGHTLY)
    for name in ON_THE_OLDEST_UBUNTU_TOO:
        assert {DEFAULT_UBUNTU, OLDEST_UBUNTU} <= set(runners(nightly[name])), (
            name
        )


def test_a_cache_key_names_an_ubuntu_only_in_a_job_that_runs_on_it_alone():
    # What a cache holds was built for the runner that made it, and a job
    # on another Ubuntu would take it for its own. A job on several
    # runners names its own in a key with matrix.os.
    for where, _, job in WORKFLOW_JOBS:
        for key, ubuntus in ubuntus_in_cache_keys(job):
            assert not ubuntus or ubuntus == set(runners(job)), (
                f"{where}: {key}"
            )


def test_the_tiers_that_build_the_firmware_are_the_quick_and_the_nightly():
    # A release takes its images from the images' release, as an installed
    # wheel does, and builds no firmware of its own.
    assert {tier for tier in TIER if "firmware-linux" in jobs_of(tier)} == set(
        BUILD_THE_FIRMWARE
    )


def test_a_portable_cache_is_keyed_on_system_and_processor_not_on_an_ubuntu():
    for tier in BUILD_THE_FIRMWARE:
        file = tier.value
        seen = set()
        for name, job in jobs_of(tier).items():
            for key in cache_keys(job):
                cache = cache_named_by(key)
                if cache in PORTABLE_CACHES:
                    seen.add(cache)
                    named = {
                        word
                        for word in ("runner.os", "runner.arch", "matrix.os")
                        if word in key
                    }
                    assert named == {"runner.os", "runner.arch"}, (
                        f"{file}: {name}: {key}"
                    )
                    assert not UBUNTU.search(key), f"{file}: {name}: {key}"
        assert seen == PORTABLE_CACHES, file


def test_what_is_kept_of_zephyrs_tree_is_keyed_on_zephyrs_patches():
    # A tree restored from a cache keeps the patches it was saved with, so a
    # new patch has to make a new cache, and the images built from the tree
    # with it.
    seen = set()
    for where, _, job in WORKFLOW_JOBS:
        for key in cache_keys(job):
            if key.startswith(("zephyr-", "firmware-zephyr-")):
                seen.add(key.split("-${{")[0])
                assert "cmake/patches/zephyr-*.patch" in hashed_by(key), (
                    f"{where}: {key}"
                )
    assert seen == {"zephyr", "firmware-zephyr"}


def test_a_job_on_several_ubuntu_runners_keys_what_it_builds_on_the_one_it_runs_on():
    # A key that names only the system, or ubuntu-latest, is the same on
    # each Ubuntu runner, 24.04 and 26.04, Intel and Arm, and each leg would
    # take another's build for its own.
    checked = set()
    for where, name, job in WORKFLOW_JOBS:
        if len(ubuntus_of(job)) < 2:
            continue
        checked.add(name)
        for key in keys_of_what_it_builds(job):
            assert any(runner in key for runner in NAMES_THE_RUNNER), (
                f"{where}: {key}"
            )
    assert checked >= ON_THE_OLDEST_UBUNTU_TOO


def test_the_linux_firmware_is_cached_and_handed_on_with_its_initramfs():
    for tier in BUILD_THE_FIRMWARE:
        file, jobs = tier.value, jobs_of(tier)
        kept = paths_kept_by(jobs["firmware-linux"])
        assert set(kept) == {"actions/cache", "actions/upload-artifact"}, file
        for paths in kept.values():
            assert "build/firmware/initramfs.cpio" in paths, file


def test_the_uefi_firmware_is_cached_and_handed_on_with_its_shell():
    for tier in BUILD_THE_FIRMWARE:
        file, jobs = tier.value, jobs_of(tier)
        kept = paths_kept_by(jobs["firmware-edk2"])
        assert set(kept) == {"actions/cache", "actions/upload-artifact"}, file
        for paths in kept.values():
            assert "build/firmware/uefi_shell.efi" in paths, file


def test_a_change_to_what_the_initramfs_is_made_of_is_a_new_linux_cache():
    for tier in BUILD_THE_FIRMWARE:
        file, jobs = tier.value, jobs_of(tier)
        (key,) = [
            key
            for key in keys_of_what_it_builds(jobs["firmware-linux"])
            if cache_named_by(key) == "firmware"
        ]
        assert "firmware/initramfs/**" in hashed_by(key), file


def test_the_runner_builds_in_the_devcontainers_image_on_the_default_ubuntu_and_the_oldest():
    assert set(RUNNER.UBUNTUS) == {
        name.removeprefix("ubuntu-") for name in (DEFAULT_UBUNTU, OLDEST_UBUNTU)
    }


def test_the_devcontainers_image_is_the_default_ubuntu():
    dockerfile = REPO / ".devcontainer" / "Dockerfile"
    version = DEFAULT_UBUNTU.removeprefix("ubuntu-")
    assert set(base_images(dockerfile)) == {f"ubuntu:{version}"}


def gate_of(tier):
    """The name of a tier's gate among its jobs."""
    (name,) = [
        name
        for name, job in WORKFLOW_FILES[tier.value].items()
        if job.get("name") == GATE
    ]
    return name


def ci_passed():
    """The name of the quick tier's CI passed check among its jobs."""
    (name,) = [
        name
        for name, job in WORKFLOW_FILES[TIER.QUICK.value].items()
        if job.get("name") == CI_PASSED
    ]
    return name


def ci_passed_fails(results):
    """Whether the CI passed check fails when the jobs it needs end so."""
    return check_fails(WORKFLOW_FILES[TIER.QUICK.value][ci_passed()], results)


def verdict_on(chain):
    """The nightly tier's verdict on its jobs on one kind of machine."""
    (verdict,) = [
        job
        for job in WORKFLOW_FILES[TIER.NIGHTLY.value].values()
        if job.get("name") == VERDICTS[chain]
    ]
    return verdict


def check_fails(check, results):
    """Whether a check fails when the jobs it needs end with these results:
    a step of it whose condition holds exits non-zero. GitHub runs no step
    after one that fails, nor does any()."""
    return any(
        holds(condition_of(step), results)
        and subprocess.run(["bash", "-c", step["run"]]).returncode != 0
        for step in check["steps"]
    )


def kind_of(machine):
    """The kind of machine a runner is, by its label: a chain's name."""
    if UBUNTU.fullmatch(machine):
        return "Linux"
    return "Intel Mac" if INTEL_MAC.fullmatch(machine) else "Arm Mac"


def chain_of(tier, name):
    """The chain a job of a tier's workflow is in, a call's by the machines
    of every job it makes. A job on two kinds is in none: what waits for it
    would wait for both."""
    (kind,) = {
        kind_of(machine)
        for job in made_by(WRAPPING_JOBS[tier.value][name], name).values()
        for machine in runners(job)
    }
    return kind


def holds(condition, results):
    """Whether a condition on the results of a job's needs holds: the two
    of GitHub's expressions the checks are written in, contains() and ||,
    made Python. Anything else raises."""
    python = re.sub(
        r"contains\(needs\.\*\.result, '(\w+)'\)",
        r"('\1' in results)",
        condition,
    ).replace("||", " or ")
    return eval(python, {"__builtins__": {}}, {"results": results})


def runs(job, gate_says, results=("success",)):
    """Whether GitHub runs a job of the nightly's when its needs end with
    these results and its gate says this: the few of GitHub's expressions
    the nightly's conditions are written in, made Python. A condition with
    no status check of its own is ANDed with success(), as GitHub does."""
    condition = condition_of(job) or "success()"
    if not re.search(r"\b(always|cancelled|failure|success)\(\)", condition):
        condition = f"success() && ({condition})"
    python = re.sub(r"needs\.\w+\.outputs\.run", "gate_says", condition)
    python = (
        python.replace("!cancelled()", "(not cancelled)")
        .replace("always()", "True")
        .replace("success()", "succeeded")
        .replace("&&", " and ")
    )
    return eval(
        python,
        {"__builtins__": {}},
        {
            "cancelled": False,
            "succeeded": all(result == "success" for result in results),
            "gate_says": gate_says,
        },
    )


def condition_of(job):
    """A job's or a step's if, less the ${{ }} GitHub lets it be wrapped in."""
    condition = job.get("if", "")
    return condition.removeprefix("${{").removesuffix("}}").strip()


def uv_commands_besides_the_runner():
    """Each command a job that sets up uv runs with it, other than the
    runner, with where it is: every job written in a workflow, the
    plumbing too, and every line of a step's script."""
    for file, jobs in WORKFLOW_FILES.items():
        for name, job in jobs.items():
            if "uses" in job or not list(setups_in(job)):
                continue
            for step in job["steps"]:
                for line in step.get("run", "").splitlines():
                    command = line.strip()
                    if command.startswith(
                        ("uv ", "uvx ")
                    ) and not command.startswith(RUN):
                        yield f"{file}: {name}", command


def uv_caches():
    """The steps of the setup action that restore or keep uv's cache."""
    return [
        step
        for step in SETUP_ACTION["runs"]["steps"]
        if step.get("uses", "").startswith("actions/cache")
        and step["with"]["path"] == UV_CACHE
    ]


def wheels_compiler_caches():
    """The steps of the wheel job that restore or keep its ccache."""
    return [
        step
        for step in jobs_of(TIER.NIGHTLY)["wheel"]["steps"]
        if step.get("uses", "").startswith("actions/cache")
    ]


def callers_of(name, jobs):
    """The jobs of a workflow's that are the job named, or call it: one for
    each chain it is in."""
    callers = [
        each
        for each, job in jobs.items()
        if each == name or ("uses" in job and name in called_jobs(job))
    ]
    assert callers, name
    return callers


def takers_of(what, tier):
    """Each job of a tier's workflow that has the setup action take what an
    input of it names, or calls one that does, with each machine it is on."""
    return [
        (caller, machine)
        for caller, written in WRAPPING_JOBS[tier.value].items()
        for job in made_by(written, caller).values()
        for machine in runners(job)
        if any(takes(setup, what, machine) for setup in setups_in(job))
    ]


def takes(setup, what, machine):
    """Whether a use of the setup action takes what an input names, there."""
    given = setup.get(what, "false").lower()
    if given == "${{ !endswith(matrix.os, '-intel') }}":
        return not machine.endswith("-intel")
    assert given in ("true", "false"), given
    return given == "true"


def made_before(caller, name, tier):
    """The machines the job named has run on before a job of a tier's
    workflow starts: those of each call of it that one waits for, or that
    is in the same call."""
    jobs = WRAPPING_JOBS[tier.value]
    return {
        machine
        for waited in {caller, *waits_for(caller, jobs)}
        for each, job in made_by(jobs[waited], waited).items()
        if each == name
        for machine in runners(job)
    }


def waits_for(name, jobs):
    """Every job of a workflow's that the job named waits for, at any remove,
    of those in the jobs given: WRAPPING_JOBS's leave out the plumbing."""
    waited = set()
    waiting = list(needs_of(jobs[name]))
    while waiting:
        need = waiting.pop()
        if need in jobs and need not in waited:
            waited.add(need)
            waiting.extend(needs_of(jobs[need]))
    return waited


def jobs_of(tier):
    """Every job a tier's workflow runs, by its name: its own, and those of
    each workflow it calls, on every machine any of its calls hands that."""
    made = collections.defaultdict(list)
    for name, job in WRAPPING_JOBS[tier.value].items():
        for each, one in made_by(job, name).items():
            made[each].append(one)
    return {
        name: on_machines(
            jobs[0], [machine for job in jobs for machine in runners(job)]
        )
        if len(jobs) > 1
        else jobs[0]
        for name, jobs in made.items()
    }


def made_by(job, name):
    """The jobs a job of a workflow is, by their names: itself, or those of
    the workflow it calls, and of any that calls, with the machines each is
    handed."""
    if "uses" not in job:
        return {name: job}
    # A workflow whose jobs all run on Linux is handed none.
    machines = json.loads(job.get("with", {}).get("os", "[]"))
    called = WORKFLOW_FILES[job["uses"].removeprefix(CALLED)]
    return {
        each: given_machines(one, machines)
        for inner, call in called.items()
        for each, one in made_by(call, inner).items()
    }


def given_machines(job, machines):
    """A job of a called workflow, its matrix made of the machines given."""
    if job.get("strategy", {}).get("matrix", {}).get("os") != MACHINES:
        return job
    return on_machines(job, machines)


def on_machines(job, machines):
    """A job with a matrix of machines, on these instead."""
    return {
        **job,
        "strategy": {
            **job["strategy"],
            "matrix": {**job["strategy"]["matrix"], "os": machines},
        },
    }


def this_systems_version():
    """The major version of macOS here, or the Ubuntu's version here."""
    if platform.system() == "Darwin":
        return platform.mac_ver()[0].split(".")[0]
    release = dict(
        line.split("=", 1)
        for line in Path("/etc/os-release").read_text().splitlines()
        if "=" in line
    )
    return release["VERSION_ID"].strip('"')


def called_by(tier):
    """The workflows a tier's workflow calls, and those they call, by their
    files' names."""
    called = set()
    calling = [tier.value]
    while calling:
        for job in WORKFLOW_FILES[calling.pop()].values():
            if "uses" in job:
                file = job["uses"].removeprefix(CALLED)
                if file not in called:
                    called.add(file)
                    calling.append(file)
    return called


def calls_of(file):
    """Each job that calls a workflow, as its file and its name."""
    return [
        (caller, name)
        for caller, jobs in WORKFLOW_FILES.items()
        for name, job in jobs.items()
        if job.get("uses") == CALLED + file
    ]


def called_jobs(job):
    """The names of the jobs of the workflow a job calls."""
    return workflows_jobs(job["uses"].removeprefix(CALLED))


def workflows_jobs(file):
    """The names of a workflow's jobs, with those of any it calls."""
    return {
        each
        for name, job in WORKFLOW_FILES[file].items()
        for each in made_by(job, name)
    }


def triggers_in(file):
    """What starts a workflow: its `on`, which YAML reads as True."""
    return WORKFLOW_DEFINITIONS[file][True]


def checkout_of(job):
    """What a job hands actions/checkout."""
    [checkout] = [
        step
        for step in job["steps"]
        if step.get("uses", "").startswith("actions/checkout@")
    ]
    return checkout.get("with", {})


def environment_of(job):
    """The GitHub environment a job runs in, by its name, or None."""
    environment = job.get("environment")
    return (
        environment.get("name")
        if isinstance(environment, dict)
        else environment
    )


def needs_of(job):
    """The jobs a job of a workflow names in its needs, as a list."""
    needs = job.get("needs", [])
    return [needs] if isinstance(needs, str) else needs


def load_tool(name):
    """A script in tools/ as a module, for what its tables say.

    Its siblings import as they do when it runs, such as tools/needs.py.
    """
    path = REPO / "tools" / name
    spec = importlib.util.spec_from_file_location(path.stem, path)
    module = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(path.parent))
    try:
        spec.loader.exec_module(module)
    finally:
        sys.path.remove(str(path.parent))
    return module


def packages_of(name):
    """The Ubuntu packages a set of the setup action's installs, by its name."""
    script = next(
        step["run"]
        for step in SETUP_ACTION["runs"]["steps"]
        if "PACKAGES" in step.get("env", {})
    )
    (case,) = re.findall(
        rf"^ +{re.escape(name)}\)$(.*?);;", script, re.MULTILINE | re.DOTALL
    )
    return [
        package
        for listed in re.findall(r"ubuntu\+=\(([^)]*)\)", case)
        for package in listed.split()
    ]


def setups_in(job):
    """What each of a job's steps hands the setup action."""
    for step in job["steps"]:
        if step.get("uses") == SETUP:
            yield {
                name: str(value) for name, value in step.get("with", {}).items()
            }


def fixed_part_of_group(tier):
    """A tier's concurrency group up to the first `${{`, GitHub's to fill."""
    group = WORKFLOW_DEFINITIONS[tier.value]["concurrency"]["group"]
    return group.split("${{")[0]


def triggers_of(tier):
    """What starts a tier's workflow."""
    return triggers_in(tier.value)


def base_images(dockerfile):
    """The image each FROM instruction of a Dockerfile builds on, with each
    ARG before it as its default."""
    defaults = {}
    for line in dockerfile.read_text().splitlines():
        words = line.split()
        if words and words[0].upper() == "ARG" and "=" in words[1]:
            name, default = words[1].split("=", 1)
            defaults[name] = default
        if words and words[0].upper() == "FROM":
            image = next(
                word for word in words[1:] if not word.startswith("--")
            )
            yield re.sub(r"\$\{(\w+)\}", lambda m: defaults[m[1]], image)


def ubuntus_in_cache_keys(job):
    """Each cache key of a job's steps, with the Ubuntu runners it names."""
    for key in cache_keys(job):
        yield key, set(UBUNTU.findall(key))


def cache_keys(job):
    """The key of each cache a job of the workflow keeps or restores: its
    steps', and the setup action's for what the job hands it."""
    for step in job["steps"]:
        if "key" in step.get("with", {}):
            yield step["with"]["key"]
    for given in setups_in(job):
        for step in SETUP_ACTION["runs"]["steps"]:
            if "key" in step.get("with", {}) and runs_with(step, given):
                yield re.sub(
                    r"\$\{\{ inputs\.([\w-]+) \}\}",
                    lambda m, given=given: given.get(m[1], ""),
                    step["with"]["key"],
                )


def runs_with(step, given):
    """Whether a step of the setup action runs for what a job hands it: it
    does if each input its condition names was given, and is not false."""
    return all(
        given.get(name, "false") not in ("", "false")
        for name in re.findall(r"inputs\.([\w-]+)", step.get("if", ""))
    )


def keys_of_what_it_builds(job):
    """A job's cache keys, less the portable caches and the saves that keep
    a restore's own key."""
    for key in cache_keys(job):
        if cache_named_by(key) not in PORTABLE_CACHES and not KEPT.fullmatch(
            key
        ):
            yield key


def ubuntus_of(job):
    """The Ubuntu runners a job of the workflow runs on."""
    return {runner for runner in runners(job) if UBUNTU.fullmatch(runner)}


# The actions that keep a job's files: in a cache, and as an artifact for
# the jobs after it. Not actions/cache/restore, which keeps nothing.
def test_each_coverage_job_is_given_the_packages_libvfio_users_build_needs():
    # It builds libvfio-user before it measures, so that the tests of the
    # blade's Python run (tools/ci.py). SIL Kit's build, which it does too,
    # needs nothing the runner and uv have not got.
    coverage = {name for name in JOBS if name.startswith("coverage")}
    for file, jobs in DEFINED.items():
        for name in coverage & set(jobs):
            (given,) = setups_in(jobs[name])
            assert "vfio" in given["packages"].split(), f"{file}: {name}"


def test_the_setup_action_installs_what_libvfio_users_build_says_it_needs():
    build = load_tool("build_vfio_user.py")
    named = {apt for _, apt in (*build.PROGRAMS, *build.LIBRARIES)}

    assert named - ON_EVERY_RUNNER <= set(packages_of("vfio"))


KEEPERS = ("actions/cache", "actions/upload-artifact")


def paths_kept_by(job):
    """The files each action of KEEPERS keeps for a job, by the action."""
    return {
        action: step["with"]["path"].split()
        for step in job["steps"]
        for action in KEEPERS
        if step.get("uses", "").startswith(f"{action}@")
    }


def hashed_by(key):
    """The patterns of the files a cache key hashes, by its hashFiles()."""
    return {
        pattern
        for listed in re.findall(r"hashFiles\(([^)]*)\)", key)
        for pattern in re.findall(r"""['"]([^'"]+)['"]""", listed)
    }


def cache_named_by(key):
    """The cache a key is for: its first word, as in sdk-, zephyr-, llvm-."""
    return key.split("-")[0]


def runners(job):
    """The runners a job of the workflow runs on: its matrix's, or its own."""
    if job["runs-on"] == "${{ matrix.os }}":
        return job["strategy"]["matrix"]["os"]
    return [job["runs-on"]]


def jobs_run(job):
    """The jobs a job of the workflow runs with the runner, in order."""
    return [
        word
        for step in job["steps"]
        if step.get("run", "").startswith(RUN)
        for word in step["run"].removeprefix(RUN).split()
    ]


def program_of(step):
    """What a step of the runner's runs: a tool, or a script of ours."""
    words = [str(word) for word in step.argv]
    if words[:2] == ["uv", "run"]:
        words = words[2:]
    elif words[0] == "uv":
        return " ".join(words[:2])
    if words[0] == "python":
        words = words[1:]
    return words[0]


# Everything the runner's jobs run, which only the runner may.
PROGRAMS = {
    program_of(step)
    for job in JOBS.values()
    for mode in RUNNER.Mode
    for step in job.steps_for(mode)
}


# Every job each tier runs: where it is, as tier's file: job, its name, and
# it, on the machines the tier runs it on.
WORKFLOW_JOBS = [
    (f"{tier.value}: {name}", name, job)
    for tier in TIER
    for name, job in jobs_of(tier).items()
]
