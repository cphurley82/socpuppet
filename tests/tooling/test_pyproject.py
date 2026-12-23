"""pyproject.toml, held to itself where it says one thing twice."""

import importlib
import importlib.metadata
import re
import sys
import sysconfig
import tomllib
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "tools"))
LINT = importlib.import_module("lint")
TIDY = importlib.import_module("tidy")
with (REPO / "pyproject.toml").open("rb") as _pyproject:
    PYPROJECT = tomllib.load(_pyproject)

#: The name a requirement in a dependency group is for.
REQUIREMENT_NAME = re.compile(r"[A-Za-z0-9._-]+")
#: A CPython wheel cibuildwheel builds, as its `build` selector names it.
BUILT = re.compile(r"cp3(\d+)-")
#: A version of Python the project says it supports, as PyPI lists it.
CLASSIFIED = re.compile(r"Programming Language :: Python :: 3\.(\d+)")


def test_each_python_a_wheel_is_built_for_is_a_classifier_and_no_other():
    classified = {
        match.group(1)
        for each in PYPROJECT["project"]["classifiers"]
        if (match := CLASSIFIED.fullmatch(each))
    }

    assert built_pythons() == classified


def test_a_wheel_is_built_for_python_3_15():
    # 💡 3.15 is the python3 Homebrew installs, and the tap installs into it.
    assert "15" in built_pythons()


def test_the_wheels_tests_get_the_packages_of_each_of_the_wheels_extras():
    # A user has an extra only by asking for it, and the wheel's tests ask
    # for them all: a test of what an extra brings would fail without it.
    extras = PYPROJECT["project"]["optional-dependencies"]
    required = set(PYPROJECT["tool"]["cibuildwheel"]["test-requires"])

    for extra, packages in extras.items():
        assert set(packages) <= required, extra


@pytest.mark.parametrize("system", ["linux", "macos"])
def test_what_a_wheels_build_runs_first_is_in_the_source_distribution(system):
    # tools/ci.py builds this machine's wheel from an sdist, which
    # cibuildwheel unpacks as {package}, so the script before-all names has
    # to be in it: in the repo, and under no directory the sdist leaves out.
    before_all = PYPROJECT["tool"]["cibuildwheel"][system]["before-all"]
    script = Path(before_all.split("{package}/")[1].split()[0])
    left_out = PYPROJECT["tool"]["scikit-build"]["sdist"]["exclude"]

    assert (REPO / script).is_file()
    assert script.parts[0] not in left_out


def test_the_linters_programs_come_from_the_lint_group_alone():
    # 💡 So that a job that never lints can go without them: two are builds
    # that fetch a binary from GitHub at install time (docs/upstream.md).
    groups = PYPROJECT["dependency-groups"]
    from_lint = programs_installed_by(groups["lint"])
    from_dev = programs_installed_by(groups["dev"])

    for program in linters_programs():
        assert program in from_lint, program
        assert program not in from_dev, program


def test_uv_sync_installs_the_linters_with_the_rest_of_the_tools():
    # docs/style.md: `uv sync` installs every tool, with nothing else to run.
    assert {"dev", "lint"} <= set(PYPROJECT["tool"]["uv"]["default-groups"])


#: The optional groups of what is big and used by one part alone: PyTorch for
#: the torch backend, and vLLM, with that PyTorch, for the platform plugin.
OPTIONAL_GROUPS = ("pytorch", "vllm")
#: PyTorch and the packages built against it, which come from its own index.
PYTORCHS_FAMILY = ("torch", "torchaudio", "torchcodec", "torchvision")


@pytest.mark.parametrize("group", OPTIONAL_GROUPS)
def test_a_big_optional_group_is_never_installed_unasked(group):
    # 💡 PyTorch is hundreds of megabytes and vLLM more: their tests skip
    # without them, and `uv sync --group pytorch` (or `vllm`) brings them.
    assert group in PYPROJECT["dependency-groups"]
    assert group not in PYPROJECT["tool"]["uv"]["default-groups"]


@pytest.mark.parametrize("group", OPTIONAL_GROUPS)
def test_nothing_an_optional_group_brings_is_a_requirement_of_the_wheel(
    group,
):
    wheel = [
        *PYPROJECT["project"]["dependencies"],
        *(
            requirement
            for extra in PYPROJECT["project"]["optional-dependencies"].values()
            for requirement in extra
        ),
    ]
    brought = {
        REQUIREMENT_NAME.match(each).group() for each in requirements_of(group)
    }

    assert not brought & {
        REQUIREMENT_NAME.match(each).group() for each in wheel
    }


@pytest.mark.parametrize("group", OPTIONAL_GROUPS)
def test_every_package_of_an_optional_group_is_pinned(group):
    # A wheel's own address, with its version in the name, pins it too,
    # and a distribution of the repository's own is the checkout's.
    ours = {
        name
        for name, source in PYPROJECT["tool"]["uv"]["sources"].items()
        if "path" in source
    }
    unpinned = [
        each
        for each in requirements_of(group)
        if "==" not in each
        and " @ https://" not in each
        and REQUIREMENT_NAME.match(each).group() not in ours
    ]

    assert unpinned == []


def test_vllm_comes_with_the_pytorch_of_the_pytorch_group():
    # 🎓 vLLM pins the PyTorch it was built against, and it is ours: one
    # environment holds the torch backend and the plugin over it.
    assert set(requirements_of("pytorch")) <= set(requirements_of("vllm"))


@pytest.mark.parametrize("package", PYTORCHS_FAMILY)
def test_pytorchs_family_comes_from_its_own_index_of_cpu_wheels(package):
    # ⚠️ PyPI's torch for Linux brings CUDA's libraries, gigabytes of them,
    # which a simulated card has no use for, and the rest of the family is
    # built against one torch or the other.
    indexes = {
        index["name"]: index for index in PYPROJECT["tool"]["uv"]["index"]
    }
    (source,) = PYPROJECT["tool"]["uv"]["sources"][package]

    assert (
        indexes[source["index"]]["url"]
        == "https://download.pytorch.org/whl/cpu"
    )
    assert indexes[source["index"]]["explicit"]


def requirements_of(group):
    """The requirements a dependency group names, with those of the groups
    it includes."""
    found = []
    for each in PYPROJECT["dependency-groups"][group]:
        if isinstance(each, dict):
            found += requirements_of(each["include-group"])
        else:
            found.append(each)
    return found


def built_pythons():
    """The minor versions of Python 3 that cibuildwheel builds wheels for."""
    found = set()
    for selector in PYPROJECT["tool"]["cibuildwheel"]["build"]:
        match = BUILT.match(selector)
        assert match, f"{selector} names no CPython 3 wheel"
        found.add(match.group(1))
    return found


def linters_programs():
    """The programs tools/lint.py and tools/tidy.py run from the scripts
    directory: every linter's but those that are Python scripts of ours."""
    programs = {linter.check[0] for linter in LINT.LINTERS}
    return (programs - {"python"}) | {TIDY.RUN_CLANG_TIDY, TIDY.CLANG_TIDY}


def programs_installed_by(requirements):
    """The programs the packages a group requires put in the scripts
    directory, read from what `uv sync` installed next to this interpreter."""
    scripts = Path(sysconfig.get_path("scripts")).name
    programs = set()
    for requirement in requirements:
        name = REQUIREMENT_NAME.match(requirement).group()
        try:
            files = importlib.metadata.distribution(name).files or []
        except importlib.metadata.PackageNotFoundError:
            pytest.fail(f"{name} is not installed here: run `uv sync`")
        programs |= {f.name for f in files if scripts in f.parts}
    return programs


def test_the_vllm_plugin_is_the_repositorys_own_distribution_installed_editable():
    # 🎓 vLLM finds a platform plugin by its entry point, which only an
    # installed distribution has: the vllm group installs the plugin's
    # from plugins/vllm, editable, so the checkout's code is what runs.
    assert "socpuppet-vllm" in {
        REQUIREMENT_NAME.match(each).group() for each in requirements_of("vllm")
    }
    source = PYPROJECT["tool"]["uv"]["sources"]["socpuppet-vllm"]
    assert source["editable"]
    plugin = tomllib.loads(
        (REPO / source["path"] / "pyproject.toml").read_text()
    )["project"]
    assert plugin["name"] == "socpuppet-vllm"
    assert "vllm.platform_plugins" in plugin["entry-points"]
