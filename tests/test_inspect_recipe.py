"""find_bitbake_dir / inspect_recipe tests. Real tinfoil is never invoked
here -- inspect_recipe takes an injectable runner (same pattern as
bbdash.remote's SSHRunner), so the subprocess plumbing is fully testable
with a fake stand-in. Bitbake-dir discovery is verified both against
synthetic layouts and (informationally, not as part of the automated
suite) against the real build tree during development -- see the task's
commit message."""

import os
import subprocess

import pytest

from bbdash.inspect import (
    BitbakeNotFoundError,
    BuildNotIdleError,
    RecipeInfo,
    TinfoilError,
    _layers_from_bblayers_conf,
    find_bitbake_dir,
    inspect_recipe,
)
from proc_fixtures import add_proc, make_proc_root


def make_bitbake_dir(root, name="bitbake"):
    path = os.path.join(root, name)
    os.makedirs(os.path.join(path, "lib", "bb"))
    open(os.path.join(path, "lib", "bb", "tinfoil.py"), "w").close()
    return path


def make_build_dir(root, *parts, layers=()):
    build_dir = os.path.join(root, *parts)
    os.makedirs(os.path.join(build_dir, "conf"))
    layers_text = " \\\n  ".join(layers)
    with open(os.path.join(build_dir, "conf", "bblayers.conf"), "w") as f:
        f.write(f'BBLAYERS ?= " \\\n  {layers_text} \\\n  "\n')
    return build_dir


# --- bblayers.conf parsing ---------------------------------------------


def test_layers_from_bblayers_conf_multiline(tmp_path) -> None:
    build_dir = make_build_dir(
        str(tmp_path), "build",
        layers=[str(tmp_path / "layers" / "meta"), str(tmp_path / "layers" / "meta-oe")],
    )
    layers = _layers_from_bblayers_conf(build_dir)
    assert layers == [str(tmp_path / "layers" / "meta"), str(tmp_path / "layers" / "meta-oe")]


def test_layers_from_bblayers_conf_missing_file(tmp_path) -> None:
    assert _layers_from_bblayers_conf(str(tmp_path)) == []


def test_layers_from_bblayers_conf_plain_equals(tmp_path) -> None:
    build_dir = tmp_path / "build"
    (build_dir / "conf").mkdir(parents=True)
    (build_dir / "conf" / "bblayers.conf").write_text('BBLAYERS = "/a/meta /a/meta-oe"\n')
    assert _layers_from_bblayers_conf(str(build_dir)) == ["/a/meta", "/a/meta-oe"]


# --- find_bitbake_dir ----------------------------------------------------


def test_find_bitbake_dir_bitbake_setup_convention(tmp_path) -> None:
    root = tmp_path / "project"
    make_bitbake_dir(str(root / "layers"))
    build_dir = make_build_dir(str(root), "build", layers=[str(root / "layers" / "meta")])
    assert find_bitbake_dir(build_dir) == str(root / "layers" / "bitbake")


def test_find_bitbake_dir_poky_style_convention(tmp_path) -> None:
    # poky/bitbake sits alongside poky/meta -- no "layers/" indirection,
    # unlike the bitbake-setup convention tested above.
    root = tmp_path / "poky"
    make_bitbake_dir(str(root))
    (root / "meta").mkdir(parents=True)
    build_dir = make_build_dir(str(root), "build", layers=[str(root / "meta")])
    assert find_bitbake_dir(build_dir) == str(root / "bitbake")


def test_find_bitbake_dir_not_found(tmp_path) -> None:
    build_dir = make_build_dir(str(tmp_path), "build", layers=[str(tmp_path / "meta")])
    assert find_bitbake_dir(build_dir) is None


# --- inspect_recipe: idle gate is unconditional ------------------------------


def test_inspect_recipe_refuses_active_build_before_touching_bitbake(tmp_path) -> None:
    build_dir = make_build_dir(str(tmp_path), "build", layers=[str(tmp_path / "meta")])
    proc_root = make_proc_root(tmp_path)
    add_proc(
        proc_root, 999, "bitbake-server",
        ["python3", "/opt/bitbake/bin/bitbake-server", "decafbad", "3",
         f"{build_dir}/bitbake-cookerdaemon.log", f"{build_dir}/bitbake.lock",
         f"{build_dir}/bitbake.sock", "0", ""],
    )

    def runner_that_must_not_be_called(argv, cwd, timeout):
        raise AssertionError("tinfoil subprocess must not run against an active build")

    with pytest.raises(BuildNotIdleError):
        inspect_recipe(build_dir, "my-recipe", proc_root=str(proc_root),
                        runner=runner_that_must_not_be_called)


# --- inspect_recipe: bitbake discovery ---------------------------------------


def test_inspect_recipe_bitbake_not_found(tmp_path) -> None:
    build_dir = make_build_dir(str(tmp_path), "build", layers=[str(tmp_path / "meta")])
    proc_root = make_proc_root(tmp_path)
    with pytest.raises(BitbakeNotFoundError):
        inspect_recipe(build_dir, "my-recipe", proc_root=str(proc_root))


def test_inspect_recipe_explicit_bitbake_dir_overrides_discovery(tmp_path) -> None:
    build_dir = make_build_dir(str(tmp_path), "build", layers=[str(tmp_path / "meta")])
    bb_dir = make_bitbake_dir(str(tmp_path), "custom-bitbake-location")
    proc_root = make_proc_root(tmp_path)

    def fake_runner(argv, cwd, timeout):
        assert bb_dir in argv[-1]  # lib dir path embedded in the generated script
        return subprocess.CompletedProcess(argv, 0, '{"recipe": "x"}', "")

    info = inspect_recipe(build_dir, "x", bitbake_dir=bb_dir, proc_root=str(proc_root),
                           runner=fake_runner)
    assert info.recipe == "x"


def test_inspect_recipe_invalid_explicit_bitbake_dir(tmp_path) -> None:
    build_dir = make_build_dir(str(tmp_path), "build", layers=[str(tmp_path / "meta")])
    proc_root = make_proc_root(tmp_path)
    not_bitbake = tmp_path / "not-bitbake"
    not_bitbake.mkdir()
    with pytest.raises(BitbakeNotFoundError):
        inspect_recipe(build_dir, "x", bitbake_dir=str(not_bitbake), proc_root=str(proc_root))


# --- inspect_recipe: subprocess/output handling ------------------------------


def _setup(tmp_path):
    root = tmp_path / "project"
    bb_dir = make_bitbake_dir(str(root / "layers"))
    build_dir = make_build_dir(str(root), "build", layers=[str(root / "layers" / "meta")])
    proc_root = make_proc_root(tmp_path)
    return build_dir, bb_dir, str(proc_root)


def test_inspect_recipe_success(tmp_path) -> None:
    build_dir, bb_dir, proc_root = _setup(tmp_path)

    def fake_runner(argv, cwd, timeout):
        assert cwd == build_dir  # tinfoil resolves bblayers.conf relative to cwd
        doc = ('{"recipe": "my-recipe", "file": "/x/my-recipe_1.0.bb", "pn": "my-recipe", '
               '"pv": "1.0", "pr": "r0", "summary": "A recipe", "license": "MIT", '
               '"depends": ["foo", "bar"], "rdepends": ["baz"]}')
        return subprocess.CompletedProcess(argv, 0, doc, "")

    info = inspect_recipe(build_dir, "my-recipe", proc_root=proc_root, runner=fake_runner)
    assert info == RecipeInfo(
        recipe="my-recipe", file="/x/my-recipe_1.0.bb", pn="my-recipe", pv="1.0", pr="r0",
        summary="A recipe", license="MIT", depends=["foo", "bar"], rdepends=["baz"],
    )


def test_inspect_recipe_tinfoil_reported_error(tmp_path) -> None:
    build_dir, bb_dir, proc_root = _setup(tmp_path)

    def fake_runner(argv, cwd, timeout):
        return subprocess.CompletedProcess(
            argv, 1, '{"error": "NoProvider: nothing provides bogus-recipe"}', ""
        )

    with pytest.raises(TinfoilError, match="NoProvider"):
        inspect_recipe(build_dir, "bogus-recipe", proc_root=proc_root, runner=fake_runner)


def test_inspect_recipe_nonzero_exit_no_json(tmp_path) -> None:
    build_dir, bb_dir, proc_root = _setup(tmp_path)

    def fake_runner(argv, cwd, timeout):
        return subprocess.CompletedProcess(argv, 1, "", "Traceback: ImportError: no module bb")

    with pytest.raises(TinfoilError, match="exited 1"):
        inspect_recipe(build_dir, "x", proc_root=proc_root, runner=fake_runner)


def test_inspect_recipe_unparseable_output(tmp_path) -> None:
    build_dir, bb_dir, proc_root = _setup(tmp_path)

    def fake_runner(argv, cwd, timeout):
        return subprocess.CompletedProcess(argv, 0, "not json", "")

    with pytest.raises(TinfoilError, match="could not parse"):
        inspect_recipe(build_dir, "x", proc_root=proc_root, runner=fake_runner)


def test_inspect_recipe_timeout(tmp_path) -> None:
    build_dir, bb_dir, proc_root = _setup(tmp_path)

    def fake_runner(argv, cwd, timeout):
        raise subprocess.TimeoutExpired(cmd=argv, timeout=timeout)

    with pytest.raises(TinfoilError, match="timed out"):
        inspect_recipe(build_dir, "x", timeout=5.0, proc_root=proc_root, runner=fake_runner)


def test_inspect_recipe_subprocess_not_runnable(tmp_path) -> None:
    build_dir, bb_dir, proc_root = _setup(tmp_path)

    def fake_runner(argv, cwd, timeout):
        raise FileNotFoundError("python3 not found")

    with pytest.raises(TinfoilError, match="could not run tinfoil"):
        inspect_recipe(build_dir, "x", proc_root=proc_root, runner=fake_runner)
