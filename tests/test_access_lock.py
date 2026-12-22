"""The Studio is closed to strangers unless the owner has set a password (aro_studio/security/access.py)."""

import re

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from pydantic import SecretStr

from aro_studio.api.app import create_app
from aro_studio.app_context import build_context
from aro_studio.config import Settings
from aro_studio.security.access import is_local_request, route_path, startup_warnings
from tests.support import PlumbingEngine

PASSWORD = "made-up-for-this-test"
OPEN = {"/", "/api/health"}
OUTSIDE = ("203.0.113.7", 40000)


def studio(tmp_path, **settings):
    s = Settings(
        data_dir=tmp_path / "data",
        verified_model_licenses="plumbing_test_double",
        default_engine="plumbing_test_double",
        **{"access_token": None, **settings},
    )
    return build_context(s, engines=[PlumbingEngine()], start_workers=False)


def visitor(ctx, client=OUTSIDE, host="studio.example", **kw):
    return TestClient(create_app(ctx), base_url=f"http://{host}", client=client, **kw)


@pytest.fixture
def no_password(tmp_path):
    ctx = studio(tmp_path)
    yield ctx
    ctx.close()


@pytest.fixture
def with_password(tmp_path):
    ctx = studio(tmp_path, access_token=PASSWORD)
    yield ctx
    ctx.close()


def bearer(value):
    return {"Authorization": f"Bearer {value}"}


def every_route(app):
    for r in app.routes:
        path = re.sub(r"{[^}]+}", "x", r.path)
        if isinstance(r, APIRoute):
            for method in r.methods:
                yield method, path
        elif getattr(r, "methods", None):  # /api/docs, /api/openapi.json
            yield "GET", path


@pytest.mark.parametrize(("password", "status"), [(None, 403), (PASSWORD, 401)])
def test_every_route_is_closed_to_a_stranger(tmp_path, password, status):
    ctx = studio(tmp_path, access_token=password)
    try:
        c = visitor(ctx)
        routes = [(m, p) for m, p in every_route(c.app) if p not in OPEN]
        assert len(routes) > 50 and ("GET", "/api/jobs/x/stream") in routes and ("GET", "/api/docs") in routes
        left_open = [(m, p) for m, p in routes if c.request(m, p).status_code != status]
        assert left_open == []
        assert c.get("/a/path/nobody/wrote").status_code == status
    finally:
        ctx.close()


def test_page_and_health_check_load_without_a_password(no_password, with_password):
    for ctx in (no_password, with_password):
        c = visitor(ctx)
        assert c.get("/api/health").json()["status"] == "ok"
        assert "ARO 3D Studio" in c.get("/").text
        assert c.get("/static/js/lock.js").status_code == 200


def test_locked_answer_tells_the_owner_what_to_do(no_password):
    r = visitor(no_password).post("/api/projects", json={"name": "stranger"})
    error = r.json()["error"]
    assert (r.status_code, error["code"]) == (403, "STUDIO_LOCKED")
    assert "ARO_ACCESS_TOKEN" in error["recommended_action"]
    assert no_password.projects.list() == []


@pytest.mark.parametrize("peer", ["127.0.0.1", "::1", "::ffff:127.0.0.1"])
@pytest.mark.parametrize("host", ["localhost:7860", "127.0.0.1:7860", "[::1]:7860"])
def test_same_computer_works_without_a_password(no_password, peer, host):
    c = visitor(no_password, client=(peer, 40000), host=host)
    assert c.post("/api/projects", json={"name": "mine"}, headers={"Origin": f"http://{host}"}).status_code == 201


@pytest.mark.parametrize(
    "headers",
    [
        {"X-Forwarded-For": "203.0.113.7"},
        {"X-Forwarded-For": "127.0.0.1"},
        {"X-Forwarded-For": "testclient"},
        {"X-Forwarded-Proto": "https"},
        {"Forwarded": "for=203.0.113.7"},
        {"X-Real-IP": "127.0.0.1"},
        {"CF-Connecting-IP": "203.0.113.7"},
        {"Host": "studio.example"},
        {"Host": "localhost.studio.example"},
        {"Origin": "https://another-site.example"},
        {"Origin": "null"},
    ],
)
@pytest.mark.parametrize("peer", ["127.0.0.1", "testclient"])
def test_proxies_tunnels_and_other_websites_are_not_this_computer(no_password, headers, peer):
    if peer == "testclient" and not any(k.startswith(("X-", "Forwarded", "CF-")) for k in headers):
        pytest.skip("Host and Origin mean nothing in memory")
    c = visitor(no_password, client=(peer, 40000), host="localhost:7860")
    assert c.get("/api/projects").status_code == 200
    assert c.get("/api/projects", headers=headers).status_code == 403


def test_connection_without_an_address_is_not_local():
    assert not is_local_request({"client": None, "headers": [(b"host", b"localhost")]})


def test_right_and_wrong_password(with_password):
    c = visitor(with_password)
    assert c.get("/api/projects").status_code == 401
    r = c.get("/api/projects", headers=bearer("wrong"))
    assert r.status_code == 401 and PASSWORD not in r.text
    assert c.get("/api/projects", headers=bearer(PASSWORD)).status_code == 200
    assert c.get("/api/projects", headers={"Authorization": PASSWORD}).status_code == 401  # not a Bearer header
    local = visitor(with_password, client=("127.0.0.1", 1), host="localhost")
    assert local.get("/api/projects").status_code == 401  # once a password is set, this computer needs it too


@pytest.mark.parametrize("blank", ["", "   "])
def test_blank_password_counts_as_none(tmp_path, blank):
    assert Settings(data_dir=tmp_path, access_token=blank).access_token is None
    ctx = studio(tmp_path, access_token=blank)
    try:
        assert visitor(ctx).get("/api/projects").status_code == 403
        assert visitor(ctx).get("/api/projects", headers={"Authorization": "Bearer "}).status_code == 403
    finally:
        ctx.close()


def test_guessing_is_limited_per_address(tmp_path):
    ctx = studio(tmp_path, access_token=PASSWORD, password_attempts_per_minute=3)
    try:
        c = visitor(ctx)
        for _ in range(20):  # opening the page is not a guess
            assert c.get("/api/projects").status_code == 401
        guesses = [c.get("/api/projects", headers=bearer(f"guess-{i}")).status_code for i in range(5)]
        assert guesses == [401, 401, 401, 429, 429]
        r = c.get("/api/projects", headers=bearer(PASSWORD))
        assert r.status_code == 429 and 1 <= int(r.headers["Retry-After"]) <= 61
        somebody_else = visitor(ctx, client=("198.51.100.9", 1))
        assert somebody_else.get("/api/projects", headers=bearer(PASSWORD)).status_code == 200
    finally:
        ctx.close()


def test_host_header_and_path_prefix_cannot_skip_the_password(with_password):
    c = visitor(with_password)
    for host in ("studio.example/?x=", "studio.example/static/", "studio.example/#"):  # CVE-2026-48710
        assert c.get("/api/projects", headers={"Host": host}).status_code == 401
    behind_prefix = visitor(with_password, root_path="/studio")
    assert behind_prefix.get("/studio/api/projects").status_code == 401
    assert behind_prefix.get("/studio/api/projects", headers=bearer(PASSWORD)).status_code == 200


def test_route_path_matches_the_router():
    assert route_path({"path": "/api/x"}) == "/api/x"
    assert route_path({"path": "/studio/api/x", "root_path": "/studio"}) == "/api/x"
    assert route_path({"path": "/studio", "root_path": "/studio"}) == "/"
    assert route_path({"path": "/studios/api/x", "root_path": "/studio"}) == "/studios/api/x"


def test_startup_warnings_never_show_the_password(tmp_path):
    def warnings(value):
        return startup_warnings(Settings(data_dir=tmp_path, access_token=value))

    assert "No password is set" in warnings(None)[0]
    assert "shorter" in warnings("short")[0] and "short" not in warnings("short")[0].replace("shorter", "")
    assert "cannot send" in warnings("a-long-password-with-ọ")[0]
    assert warnings(SecretStr(PASSWORD)) == []


def test_gpu_worker_still_runs_when_the_environment_has_a_password(monkeypatch, tmp_path):
    """aro_worker/headless.py calls the Studio in memory: neither the lock nor an ARO_ACCESS_TOKEN on the host may stop it."""
    from aro_worker import headless

    monkeypatch.setenv("ARO_ACCESS_TOKEN", PASSWORD)
    seen = {}

    def capture(settings, **_):
        seen["token"] = settings.access_token
        raise RuntimeError("stop here")

    monkeypatch.setattr(headless, "build_context", capture)

    class Engine:
        id = "fake"

    monkeypatch.setattr(headless, "InProcessEngine", lambda e: e)
    with pytest.raises(RuntimeError, match="stop here"):
        headless.run_pipeline(
            Engine(),
            b"",
            filename="a.png",
            category="other",
            preset="BALANCED",
            seed=None,
            target_triangles=1000,
            texture_resolution=512,
            length_m=None,
            verified_licenses="",
            timeout_s=5,
            workdir=tmp_path,
        )
    assert seen == {"token": None}
