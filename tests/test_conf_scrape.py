"""conf-file scraper tests. Assignment syntax mirrors what's actually in the
two live build trees here (BBMULTICONFIG, INHERIT += rm_work, DL_DIR/
SSTATE_DIR ?= in site.conf, self-referencing ${SSTATE_DIR}) plus synthetic
MACHINE/DISTRO/thread settings to exercise fields neither tree happens to
set explicitly."""

from pathlib import Path

from bbdash.collector.artifacts import scrape_build_conf


def make_conf_dir(tmp_path: Path) -> Path:
    d = tmp_path / "conf"
    d.mkdir()
    return d


def test_real_world_site_and_local_conf(tmp_path: Path) -> None:
    conf = make_conf_dir(tmp_path)
    (conf / "site.conf").write_text(
        'DL_DIR ?= "/proj/bitbake-builds/.bitbake-setup-downloads"\n'
        'SSTATE_DIR ?= "/proj/bitbake-builds/.sstate-cache"\n'
        'BB_HASHSERVE_DB_DIR ?= "${SSTATE_DIR}"\n'
    )
    (conf / "local.conf").write_text(
        'BBMULTICONFIG = "machine-a machine-a-io"\n'
        'INHERIT += "rm_work"\n'
    )
    summary = scrape_build_conf(str(tmp_path))
    assert summary.dl_dir == "/proj/bitbake-builds/.bitbake-setup-downloads"
    assert summary.sstate_dir == "/proj/bitbake-builds/.sstate-cache"
    assert summary.machine is None  # not set in either file; must degrade, not guess


def test_local_conf_overrides_site_conf(tmp_path: Path) -> None:
    conf = make_conf_dir(tmp_path)
    (conf / "site.conf").write_text('MACHINE ?= "qemux86-64"\n')
    (conf / "local.conf").write_text('MACHINE = "machine-a"\n')
    assert scrape_build_conf(str(tmp_path)).machine == "machine-a"


def test_auto_conf_has_highest_precedence(tmp_path: Path) -> None:
    conf = make_conf_dir(tmp_path)
    (conf / "local.conf").write_text('DISTRO = "poky"\n')
    (conf / "auto.conf").write_text('DISTRO = "poky-tiny"\n')
    assert scrape_build_conf(str(tmp_path)).distro == "poky-tiny"


def test_conditional_assign_does_not_override_earlier_set(tmp_path: Path) -> None:
    conf = make_conf_dir(tmp_path)
    (conf / "local.conf").write_text('BB_NUMBER_THREADS = "8"\n')
    (conf / "auto.conf").write_text('BB_NUMBER_THREADS ?= "16"\n')
    assert scrape_build_conf(str(tmp_path)).bb_number_threads == "8"


def test_double_conditional_sets_if_unset(tmp_path: Path) -> None:
    conf = make_conf_dir(tmp_path)
    (conf / "local.conf").write_text('PARALLEL_MAKE ??= "-j 8"\n')
    assert scrape_build_conf(str(tmp_path)).parallel_make == "-j 8"


def test_one_pass_var_expansion(tmp_path: Path) -> None:
    conf = make_conf_dir(tmp_path)
    (conf / "local.conf").write_text(
        'SSTATE_DIR = "/proj/.sstate-cache"\n'
        'TMPDIR = "${SSTATE_DIR}/../tmp"\n'
    )
    assert scrape_build_conf(str(tmp_path)).tmpdir == "/proj/.sstate-cache/../tmp"


def test_unresolvable_var_reference_left_as_is(tmp_path: Path) -> None:
    conf = make_conf_dir(tmp_path)
    (conf / "local.conf").write_text('TMPDIR = "${TOPDIR}/tmp"\n')
    assert scrape_build_conf(str(tmp_path)).tmpdir == "${TOPDIR}/tmp"


def test_unhandled_operators_ignored(tmp_path: Path) -> None:
    conf = make_conf_dir(tmp_path)
    (conf / "local.conf").write_text(
        'INHERIT += "rm_work"\n'
        'MACHINE_append = "-extra"\n'
    )
    assert scrape_build_conf(str(tmp_path)).machine is None


def test_missing_conf_dir_degrades_gracefully(tmp_path: Path) -> None:
    summary = scrape_build_conf(str(tmp_path))
    assert summary.machine is None
    assert summary.sstate_dir is None
