from dataclasses import replace

import pytest

from doppelganger.config import Credentials, load_config

GH = "https://api.github.example"
FJ = "https://git.example.com"


@pytest.fixture
def config_path(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text(
        f"""
[github]
username = "example"
organizations = ["example-org"]
api_url = "{GH}"

[forgejo]
url = "{FJ}"

[reconcile]
lock_path = "{tmp_path / "mirrorctl.lock"}"
retries = 0
""",
        encoding="utf-8",
    )
    return path


@pytest.fixture
def config(config_path):
    return load_config(config_path)


@pytest.fixture
def credentials(monkeypatch):
    creds = Credentials("fixture-github-token", "fixture-forgejo-token")
    monkeypatch.setenv("GITHUB_TOKEN", creds.github_token)
    monkeypatch.setenv("FORGEJO_TOKEN", creds.forgejo_token)
    return creds


@pytest.fixture
def retry_config(config):
    return replace(config, reconcile=replace(config.reconcile, retries=1))


def gh_repo(owner, name, *, private=False, fork=False):
    return {
        "full_name": f"{owner}/{name}",
        "owner": {"login": owner},
        "private": private,
        "fork": fork,
        "archived": False,
        "description": None,
    }


def fj_repo(owner, name, *, original=None, private=True, mirror=True):
    return {
        "owner": {"login": owner},
        "name": name,
        "private": private,
        "mirror": mirror,
        "original_url": original or f"https://github.com/{owner}/{name}.git",
        "mirror_interval": "1h0m0s",
        "created_at": "2025-01-01T00:00:00Z",
        "mirror_updated": "0001-01-01T00:00:00Z",
    }


def inventory_routes(router, *, upstreams=(), mirrors=()):
    router.get(f"{GH}/user").respond(json={"login": "example"})
    router.get(f"{GH}/user/repos").respond(json=list(upstreams))
    router.get(f"{GH}/orgs/example-org/repos").respond(json=[])
    router.get(f"{FJ}/api/v1/user").respond(json={"login": "example", "id": 1, "is_admin": False})
    router.get(f"{FJ}/api/v1/user/repos").respond(json=list(mirrors))
    router.get(f"{FJ}/api/v1/orgs/example-org").respond(json={"id": 2})
    router.get(f"{FJ}/api/v1/orgs/example-org/repos").respond(json=[])
