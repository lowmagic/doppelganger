import json
from contextlib import closing

import httpx
import pytest
import respx
from conftest import FJ, fj_repo

from doppelganger.forgejo import ForgejoClient
from doppelganger.models import ApiError, CollisionError, ForgejoRef, InventoryIncompleteError, Upstream


@respx.mock
def test_enumerates_private_user_org_and_admin_search(config, credentials):
    from dataclasses import replace

    config = replace(config, github=replace(config.github, organizations=("example-org", "example-other")))
    respx.get(f"{FJ}/api/v1/user").respond(json={"login": "example", "id": 1, "is_admin": True})
    respx.get(f"{FJ}/api/v1/user/repos", params={"page": 1, "limit": 50}).respond(
        json=[fj_repo("example", "personal"), fj_repo("outside", "unmanaged")],
    )
    respx.get(f"{FJ}/api/v1/orgs/example-org").respond(json={})
    respx.get(f"{FJ}/api/v1/orgs/example-org/repos", params={"page": 1, "limit": 50}).respond(
        json=[fj_repo("example-org", "first")],
        headers={"X-Total-Count": "2", "Link": '</next>; rel="next"'},
    )
    respx.get(f"{FJ}/api/v1/orgs/example-org/repos", params={"page": 2, "limit": 50}).respond(
        json=[fj_repo("example-org", "second")],
        headers={"X-Total-Count": "2"},
    )
    respx.get(f"{FJ}/api/v1/orgs/example-other").respond(404)
    respx.get(f"{FJ}/api/v1/users/example-other").respond(json={"id": 3})
    respx.get(
        f"{FJ}/api/v1/repos/search", params={"uid": 3, "exclusive": "true", "page": 1, "limit": 50}
    ).respond(
        json={"ok": True, "data": [fj_repo("example-other", "private")]},
    )
    with closing(ForgejoClient(config, credentials, lambda _: None)) as client:
        assert {repo.ref.full_name for repo in client.inventory()} == {
            "example/personal",
            "example-org/first",
            "example-org/second",
            "example-other/private",
        }


@respx.mock
def test_non_admin_cannot_scan_other_personal_namespace(config, credentials):
    respx.get(f"{FJ}/api/v1/user").respond(json={"login": "example", "id": 1, "is_admin": False})
    respx.get(f"{FJ}/api/v1/user/repos").respond(json=[])
    respx.get(f"{FJ}/api/v1/orgs/example-org").respond(404)
    respx.get(f"{FJ}/api/v1/users/example-org").respond(json={"id": 2})
    with (
        closing(ForgejoClient(config, credentials, lambda _: None)) as client,
        pytest.raises(
            InventoryIncompleteError,
            match="token belonging",
        ),
    ):
        client.inventory()


@respx.mock
@pytest.mark.parametrize("private", [False, True])
def test_migration_auth_and_metadata(config, credentials, private):
    create = respx.post(f"{FJ}/api/v1/repos/migrate").respond(201)
    upstream = Upstream("example", "project", "https://github.com/example/project.git", private)
    with closing(ForgejoClient(config, credentials, lambda _: None)) as client:
        client.create(config.target(upstream), upstream, config.settings(upstream))
    request = create.calls.last.request
    payload = json.loads(request.content)
    assert request.headers["Authorization"] == f"token {credentials.forgejo_token}"
    assert payload["clone_addr"] == upstream.clone_url
    assert payload["service"] == ("github" if private else "git")
    assert payload.get("auth_token") == (credentials.github_token if private else None)
    assert payload["mirror"] is True
    assert all(
        payload[key] is False
        for key in ("issues", "pull_requests", "releases", "wiki", "labels", "milestones")
    )


@respx.mock
@pytest.mark.parametrize(
    "failure",
    [httpx.ReadTimeout("synthetic timeout"), httpx.Response(409), httpx.Response(422), httpx.Response(500)],
)
def test_ambiguous_migration_accepts_existing_match(retry_config, credentials, failure):
    create = respx.post(f"{FJ}/api/v1/repos/migrate").mock(side_effect=[failure])
    respx.get(f"{FJ}/api/v1/repos/example/project").respond(
        json=fj_repo("example", "project", original="git@github.com:Example/Project.git"),
    )
    upstream = Upstream("example", "project", "https://github.com/example/project.git", True)
    with closing(ForgejoClient(retry_config, credentials, lambda _: None)) as client:
        client.create(retry_config.target(upstream), upstream, retry_config.settings(upstream))
    assert create.call_count == 1


@respx.mock
def test_migration_rechecks_before_retry_and_refuses_collision(retry_config, credentials):
    create = respx.post(f"{FJ}/api/v1/repos/migrate").mock(
        side_effect=[
            httpx.Response(502, headers={"Retry-After": "0"}),
            httpx.Response(201),
        ]
    )
    get = respx.get(f"{FJ}/api/v1/repos/example/project").respond(404)
    upstream = Upstream("example", "project", "https://github.com/example/project.git", False)
    ref = ForgejoRef("example", "project")
    settings = retry_config.settings(upstream)
    with closing(ForgejoClient(retry_config, credentials, lambda _: None)) as client:
        client.create(ref, upstream, settings)
        assert [call.request.method for call in respx.calls] == ["POST", "GET", "POST"]
        create.respond(503)
        get.respond(json=fj_repo("example", "project", mirror=False))
        with pytest.raises(CollisionError):
            client.create(ref, upstream, settings)
    assert create.call_count == 3


@respx.mock
def test_swagger_checks_capabilities_and_allows_disabled(config, credentials):
    swagger = respx.get(f"{FJ}/swagger.v1.json").respond(404)
    with closing(ForgejoClient(config, credentials, lambda _: None)) as client:
        assert not client.verify_schema()
        swagger.respond(json={"paths": {}})
        with pytest.raises(ApiError, match="paths"):
            client.verify_schema()
        swagger.respond(
            json={
                "paths": {
                    key: {}
                    for key in (
                        "/repos/migrate",
                        "/repos/{owner}/{repo}",
                        "/repos/{owner}/{repo}/mirror-sync",
                    )
                },
                "definitions": {
                    "MigrateRepoOptions": {
                        "properties": {key: {} for key in ("auth_token", "mirror_interval", "lfs")}
                    }
                },
            }
        )
        assert client.verify_schema()
