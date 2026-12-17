from contextlib import closing

import httpx
import pytest
import respx
from conftest import GH, gh_repo

from doppelganger.github import GitHubClient
from doppelganger.models import ApiError, AuthError, InventoryIncompleteError


@respx.mock
def test_private_inventory_uses_authenticated_endpoint_and_links(config, credentials):
    respx.get(f"{GH}/user").respond(json={"login": "EXAMPLE"})
    route = respx.get(
        f"{GH}/user/repos",
        params={"affiliation": "owner", "per_page": 100, "sort": "full_name", "direction": "asc"},
    ).respond(
        json=[gh_repo("example", "private", private=True), gh_repo("other", "unrelated")],
        headers={"Link": '</user/repos?page=2>; rel="next", </user/repos?page=2>; rel="last"'},
    )
    respx.get(f"{GH}/user/repos?page=2").respond(json=[gh_repo("example", "second")])
    respx.get(
        f"{GH}/orgs/example-org/repos",
        params={"type": "all", "per_page": 100, "sort": "full_name", "direction": "asc"},
    ).respond(json=[gh_repo("example-org", "org-private", private=True)])
    with closing(GitHubClient(config, credentials, lambda _: None)) as client:
        assert [repo.full_name for repo in client.inventory()] == [
            "example/private",
            "example/second",
            "example-org/org-private",
        ]
    assert route.calls.last.request.headers["Authorization"] == f"Bearer {credentials.github_token}"
    assert route.calls.last.request.headers["X-GitHub-Api-Version"] == "2022-11-28"


@respx.mock
@pytest.mark.parametrize("status", [403, 404, 500])
def test_org_inventory_fails_closed(config, credentials, status):
    respx.get(f"{GH}/user").respond(json={"login": "example"})
    respx.get(f"{GH}/user/repos").respond(json=[gh_repo("example", "private", private=True)])
    respx.get(f"{GH}/orgs/example-org/repos").respond(status)
    with (
        closing(GitHubClient(config, credentials, lambda _: None)) as client,
        pytest.raises(InventoryIncompleteError),
    ):
        client.inventory()


@respx.mock
def test_pagination_rejects_loop_and_cross_origin(config, credentials):
    respx.get(f"{GH}/user").respond(json={"login": "example"})
    route = respx.get(f"{GH}/user/repos")
    with closing(GitHubClient(config, credentials, lambda _: None)) as client:
        route.respond(
            json=[],
            headers={"Link": '<?affiliation=owner&per_page=100&sort=full_name&direction=asc>; rel="next"'},
        )
        with pytest.raises(InventoryIncompleteError, match="repeated"):
            client.inventory()
        route.respond(json=[], headers={"Link": '<https://other.example.com/repos>; rel="next"'})
        with pytest.raises(InventoryIncompleteError, match="unsafe"):
            client.inventory()


@respx.mock
def test_probe_redirect_rate_limit_and_missing(retry_config, credentials):
    respx.get(f"{GH}/repos/example/old").respond(301, headers={"Location": "/repositories/18"})
    respx.get(f"{GH}/repositories/18").respond(json=gh_repo("example-org", "new"))
    respx.get(f"{GH}/repos/example/missing").respond(404)
    route = respx.get(f"{GH}/repos/example/limited").mock(
        side_effect=[
            httpx.Response(429, headers={"Retry-After": "0"}),
            httpx.Response(200, json=gh_repo("example", "limited")),
        ]
    )
    with closing(GitHubClient(retry_config, credentials, lambda _: None)) as client:
        assert client.probe("example", "old") == "example-org/new"
        assert client.probe("example", "missing") is None
        assert client.probe("example", "limited") == "example/limited"
        route.respond(403, headers={"X-RateLimit-Remaining": "0", "Retry-After": "10000"})
        with pytest.raises(ApiError, match="rate limit"):
            client.probe("example", "limited")
    assert route.call_count == 3


@respx.mock
def test_identity_mismatch_prevents_discovery(config, credentials):
    respx.get(f"{GH}/user").respond(json={"login": "another"})
    with closing(GitHubClient(config, credentials, lambda _: None)) as client, pytest.raises(AuthError):
        client.inventory()
