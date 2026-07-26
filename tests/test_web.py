"""Web dashboard tests via FastAPI's TestClient (in-process, no real
uvicorn/socket involved). Points at the real recorded fixtures with
no_procfs=True so results are deterministic regardless of what's live on
the test machine."""

import os

import pytest

fastapi_testclient = pytest.importorskip(
    "fastapi.testclient", reason="requires the 'web' extra"
)
web = pytest.importorskip("bbdash.web", reason="requires the 'web' extra")

FIXTURES_ROOT = os.path.join(os.path.dirname(__file__), "fixtures")


def fixture(name: str) -> str:
    return os.path.join(FIXTURES_ROOT, name)


@pytest.fixture
def client():
    return fastapi_testclient.TestClient(web.app)


def test_index_serves_html(client) -> None:
    resp = client.get("/")
    assert resp.status_code == 200
    assert "text/html" in resp.headers["content-type"]
    assert "BitBake Dashboard" in resp.text
    assert "/api/snapshot" in resp.text


def test_api_snapshot_explicit_root(client) -> None:
    resp = client.get("/api/snapshot", params={
        "root": fixture("finished-sample-yocto-sitl"), "no_procfs": True,
    })
    assert resp.status_code == 200
    doc = resp.json()
    assert doc["schema_version"] == 1
    assert doc["builds"][0]["state"] == "finished"
    assert doc["builds"][0]["progress"]["current"] == 2717


def test_api_snapshot_multiple_roots(client) -> None:
    resp = client.get("/api/snapshot", params={
        "root": [fixture("finished-sample-yocto-sitl"), fixture("stale-lock-bitbake-src-checkout")],
        "no_procfs": True,
    })
    doc = resp.json()
    states = {b["build_dir"]: b["state"] for b in doc["builds"]}
    assert states[fixture("finished-sample-yocto-sitl")] == "finished"
    assert states[fixture("stale-lock-bitbake-src-checkout")] == "stale-lock"


def test_api_snapshot_level_default_is_l2(client) -> None:
    resp = client.get("/api/snapshot", params={
        "root": fixture("finished-sample-yocto-sitl"), "no_procfs": True,
    })
    doc = resp.json()
    assert doc["builds"][0]["sources"]["buildstats"] == "ok"
    assert len(doc["builds"][0]["recent_tasks"]) == 10


def test_api_snapshot_level_1_omits_buildstats(client) -> None:
    resp = client.get("/api/snapshot", params={
        "root": fixture("finished-sample-yocto-sitl"), "level": 1, "no_procfs": True,
    })
    doc = resp.json()
    assert "buildstats" not in doc["builds"][0]["sources"]


def test_api_snapshot_no_builds_still_200(client, tmp_path) -> None:
    resp = client.get("/api/snapshot", params={"root": str(tmp_path), "no_procfs": True})
    assert resp.status_code == 200
    assert resp.json()["builds"] == []


def test_api_snapshot_unknown_host_reports_error(client) -> None:
    resp = client.get("/api/snapshot", params={
        "root": fixture("finished-sample-yocto-sitl"), "no_procfs": True, "host": "nonexistent",
    })
    doc = resp.json()
    assert doc["host_errors"] == {"nonexistent": "not found in config.toml [[hosts]]"}


def test_run_sets_default_roots_for_no_root_query(client, monkeypatch) -> None:
    web.app.state.default_roots = [fixture("finished-sample-yocto-sitl")]
    try:
        resp = client.get("/api/snapshot", params={"no_procfs": True})
        doc = resp.json()
        assert doc["builds"][0]["build_dir"] == fixture("finished-sample-yocto-sitl")
    finally:
        web.app.state.default_roots = None


def test_app_state_default_no_procfs_used_when_query_param_omitted(client) -> None:
    # Regression: `bbdash serve --no-procfs` must actually suppress procfs
    # scanning even though the query string never mentions it — verified by
    # hand against this exact gap (a live build outside --root still showed
    # up via procfs-based discovery until run() started setting this).
    web.app.state.default_no_procfs = True
    try:
        resp = client.get("/api/snapshot", params={"root": fixture("finished-sample-yocto-sitl")})
        assert resp.status_code == 200
        assert len(resp.json()["builds"]) == 1  # only the requested root, no procfs-found extras
    finally:
        web.app.state.default_no_procfs = False


def test_query_no_procfs_overrides_app_default(client) -> None:
    web.app.state.default_no_procfs = True
    try:
        resp = client.get("/api/snapshot", params={
            "root": fixture("finished-sample-yocto-sitl"), "no_procfs": False,
        })
        assert resp.status_code == 200
    finally:
        web.app.state.default_no_procfs = False
