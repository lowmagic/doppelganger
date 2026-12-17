import json
import signal
from datetime import UTC, datetime

import httpx
import respx
from conftest import FJ, GH, fj_repo, gh_repo, inventory_routes
from typer.testing import CliRunner

from doppelganger.cli import app
from doppelganger.lock import run_lock

runner = CliRunner()


@respx.mock
def test_apply_plan_json_and_idempotent_second_run(config_path, credentials):
    inventory_routes(respx, upstreams=[gh_repo("example", "repo", private=True)])
    create = respx.post(f"{FJ}/api/v1/repos/migrate").respond(201)
    args = ["--config", str(config_path), "--json", "--verbose"]
    planned = runner.invoke(app, ["plan", *args])
    assert planned.exit_code == 0, planned.stderr
    assert not create.called
    assert json.loads(planned.stdout)["actions"][0]["kind"] == "create"
    assert planned.stderr.strip() != ""
    applied = runner.invoke(app, ["apply", *args])
    assert applied.exit_code == 0, applied.stderr
    assert json.loads(applied.stdout)["results"][0]["error"] is None
    repo = fj_repo("example", "repo")
    repo["mirror_updated"] = datetime.now(UTC).isoformat()
    respx.get(f"{FJ}/api/v1/user/repos").respond(json=[repo])
    repeated = runner.invoke(app, ["apply", *args])
    assert repeated.exit_code == 0, repeated.stderr
    assert json.loads(repeated.stdout)["actions"] == []
    assert create.call_count == 1


@respx.mock
def test_auth_failure_inventory_failure_and_bad_arguments(config_path, credentials):
    respx.get(f"{GH}/user").respond(401, text=credentials.github_token)
    result = runner.invoke(app, ["apply", "--config", str(config_path), "--json"])
    assert result.exit_code == 2
    assert not result.stdout
    assert credentials.github_token not in result.stderr
    assert "traceback" not in result.stderr.lower()
    assert runner.invoke(app, ["plan", "--repo", "bad", "--config", str(config_path)]).exit_code == 2
    inventory_routes(respx)
    respx.get(f"{GH}/orgs/example-org/repos").respond(403)
    failed = runner.invoke(app, ["apply", "--config", str(config_path), "--json"])
    assert failed.exit_code == 2
    assert "incomplete" in failed.stderr


@respx.mock
def test_discovery_redacts_credentials_in_json_and_uses_config_env(config_path, credentials, monkeypatch):
    monkeypatch.setenv("MIRRORCTL_CONFIG", str(config_path))
    monkeypatch.delenv("FORGEJO_TOKEN")
    item = gh_repo("example", "repo")
    item["description"] = f"https://user:embedded-secret@github.com/example/repo {credentials.github_token}"
    respx.get(f"{GH}/user").respond(json={"login": "example"})
    respx.get(f"{GH}/user/repos").respond(json=[item])
    respx.get(f"{GH}/orgs/example-org/repos").respond(json=[])
    result = runner.invoke(app, ["discover", "--repo", "EXAMPLE/REPO", "--json", "--verbose"])
    assert result.exit_code == 0, result.stderr
    assert (
        json.loads(result.stdout)["repositories"][0]["description"]
        == "https://github.com/example/repo <redacted>"
    )
    assert "embedded-secret" not in result.output
    assert credentials.github_token not in result.output
    assert credentials.forgejo_token not in repr(credentials)


@respx.mock
def test_lock_contention_and_partial_mutation(config, config_path, credentials):
    args = ["apply", "--config", str(config_path), "--json"]
    with run_lock(config.reconcile.lock_path):
        locked = runner.invoke(app, args)
        assert locked.exit_code == 3
        assert not locked.stdout
    inventory_routes(respx, upstreams=[gh_repo("example", "failure"), gh_repo("example", "success")])
    respx.get(f"{FJ}/api/v1/repos/example/failure").respond(404)

    def migration(request):
        if json.loads(request.content)["repo_name"] == "failure":
            return httpx.Response(422, text=f"{credentials.github_token} {credentials.forgejo_token}")
        return httpx.Response(201)

    respx.post(f"{FJ}/api/v1/repos/migrate").mock(side_effect=migration)
    result = runner.invoke(app, args)
    assert result.exit_code == 1, result.output
    assert {bool(item["error"]) for item in json.loads(result.stdout)["results"]} == {False, True}
    assert all(secret not in result.output for secret in credentials.secrets)


@respx.mock
def test_status_sync_and_validation(config_path, credentials):
    initial = fj_repo("example", "repo")
    inventory_routes(respx, upstreams=[gh_repo("example", "repo")], mirrors=[initial])
    respx.get(f"{FJ}/api/v1/version").respond(json={"version": "test-release"})
    respx.get(f"{FJ}/swagger.v1.json").respond(404)
    sync = respx.post(f"{FJ}/api/v1/repos/example/repo/mirror-sync").respond(200)
    args = ["--config", str(config_path), "--json"]
    validation = runner.invoke(app, ["validate", *args])
    assert validation.exit_code == 0, validation.stderr
    assert json.loads(validation.stdout)["swagger_checked"] is False
    status = runner.invoke(app, ["status", *args])
    assert status.exit_code == 4
    assert json.loads(status.stdout)["findings"][0]["kind"] == "failed_mirror"
    result = runner.invoke(app, ["sync", *args])
    assert result.exit_code == 4
    assert sync.call_count == 1
    assert json.loads(result.stdout)["results"][0]["kind"] == "sync"


@respx.mock
def test_daemon_runs_apply_and_exits_on_sigterm(config_path, credentials):
    inventory_routes(respx, upstreams=[gh_repo("example", "repo")])
    previous = signal.getsignal(signal.SIGTERM)

    def migration(request):
        signal.raise_signal(signal.SIGTERM)
        return httpx.Response(201)

    respx.post(f"{FJ}/api/v1/repos/migrate").mock(side_effect=migration)
    result = runner.invoke(app, ["daemon", "--config", str(config_path), "--interval", "1h", "--json"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["results"][0]["kind"] == "create"
    assert signal.getsignal(signal.SIGTERM) == previous
