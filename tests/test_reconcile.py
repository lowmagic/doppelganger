from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from doppelganger.models import (
    ActionKind,
    ApiError,
    FindingKind,
    ForgejoRef,
    InventoryIncompleteError,
    MirrorHealth,
    NamingStrategy,
    Repository,
    Upstream,
)
from doppelganger.reconcile import apply_plan, build_plan, inspect, sync_mirrors

NOW = datetime(2026, 1, 1, tzinfo=UTC)


def upstream(owner, name, *, private=False):
    return Upstream(owner, name, f"https://github.com/{owner}/{name}.git", private)


def mirror(repo, *, ref=None, interval="1h0m0s", updated=NOW, created=NOW, private=True):
    return Repository(
        ref or ForgejoRef(repo.owner, repo.name), True, repo.clone_url, private, interval, updated, created
    )


class Source:
    def __init__(self, repos, moves=None):
        self.repos = repos
        self.moves = moves or {}

    def inventory(self):
        return self.repos

    def probe(self, owner, name):
        value = self.moves[f"{owner}/{name}"]
        if isinstance(value, ApiError):
            raise value
        return value


class Target:
    def __init__(self, repos=(), *, error=None):
        self.repos = {repo.ref: repo for repo in repos}
        self.synced = []
        self.error = error

    def inventory(self):
        return tuple(self.repos.values())

    def version(self):
        return "example-version"

    def verify_schema(self):
        return True

    def create(self, ref, repo, settings):
        if ref == self.error:
            raise ApiError("migration failed", status=422)
        self.repos[ref] = mirror(repo, ref=ref, interval=settings.interval, private=settings.private)

    def update(self, ref, settings):
        self.repos[ref] = replace(
            self.repos[ref], mirror_interval=settings.interval, private=settings.private
        )

    def sync(self, ref):
        self.synced.append(ref)


def test_multi_owner_creation_and_second_apply_is_idempotent(config):
    source = Source((upstream("example", "project"), upstream("example-org", "project", private=True)))
    target = Target()
    proposed, _ = inspect(config, source, target)
    assert [(action.kind, action.target.full_name) for action in proposed.actions] == [
        (ActionKind.CREATE, "example-org/project"),
        (ActionKind.CREATE, "example/project"),
    ]
    assert all(result.error is None for result in apply_plan(config, target, proposed))
    actual = build_plan(config, source.repos, target.inventory(), now=NOW)
    assert not actual.actions
    assert not actual.findings
    assert all(item.health == MirrorHealth.HEALTHY for item in actual.mirrors)


def test_flat_collision_skips_both_case_insensitively(config):
    config = replace(
        config, forgejo=replace(config.forgejo, owner="consolidated", naming_strategy=NamingStrategy.FLAT)
    )
    repos = (upstream("example", "project"), upstream("example-org", "Project"))
    plan = build_plan(config, repos, (), now=NOW)
    assert not plan.actions
    assert [finding.kind for finding in plan.findings] == [FindingKind.COLLISION, FindingKind.COLLISION]


def test_refuses_to_overwrite_and_updates_location_drift_without_duplicate(config):
    config = replace(config, forgejo=replace(config.forgejo, private=False))
    secret = upstream("example", "private", private=True)
    blocked = upstream("example-org", "project")
    former = mirror(secret, ref=ForgejoRef("example-org", "private"), private=False, interval="2h")
    ordinary = replace(mirror(blocked), mirror=False)
    plan = build_plan(config, (secret, blocked), (former, ordinary), now=NOW)
    assert [(action.kind, action.target, action.settings.private) for action in plan.actions] == [
        (ActionKind.UPDATE_SETTINGS, former.ref, True),
    ]
    assert {finding.kind for finding in plan.findings} == {FindingKind.COLLISION, FindingKind.CONFIG_DRIFT}
    drift = next(finding for finding in plan.findings if finding.kind == FindingKind.CONFIG_DRIFT)
    assert drift.expected_target.full_name == "example/private"


def test_reports_rename_transfer_disappearance_and_unexpected(config):
    incoming = (upstream("example", "new"), upstream("example-org", "arrival"))
    old = tuple(mirror(upstream("example", name)) for name in ("rename", "transfer", "gone"))
    unexpected = replace(
        mirror(upstream("example", "unexpected")), original_url="https://other.example.com/one/two"
    )
    moves = {"example/rename": "example/new", "example/transfer": "example-org/arrival", "example/gone": None}
    plan = build_plan(config, incoming, (*old, unexpected), now=NOW, moves=moves)
    assert {finding.kind for finding in plan.findings} == {
        FindingKind.RENAMED,
        FindingKind.TRANSFERRED,
        FindingKind.UPSTREAM_DISAPPEARED,
        FindingKind.UNEXPECTED_UPSTREAM,
    }
    assert {action.target.full_name for action in plan.actions} == {"example/new", "example-org/arrival"}
    assert {finding.moved_to for finding in plan.findings if finding.moved_to} == {
        "example/new",
        "example-org/arrival",
    }


def test_unchanged_probe_name_is_incomplete_inventory(config):
    old = mirror(upstream("example", "project"))
    with pytest.raises(InventoryIncompleteError, match="omitted"):
        build_plan(config, (), (old,), now=NOW, moves={"example/project": "Example/Project"})


def test_probe_api_failure_aborts_plan(config):
    old = mirror(upstream("example", "old"))
    source = Source((upstream("example", "new"),), {"example/old": ApiError("permission denied", status=403)})
    with pytest.raises(ApiError, match="permission"):
        inspect(config, source, Target((old,)))


def test_health_filtering_and_manual_sync(config):
    config = replace(config, github=replace(config.github, exclude=("*/excluded",)))
    repos = tuple(
        upstream("example", name) for name in ("migrating", "failed", "stale", "disabled", "excluded")
    )
    states = (
        mirror(repos[0], updated=None),
        mirror(repos[1], updated=None, created=NOW - timedelta(minutes=30)),
        mirror(repos[2], updated=NOW - timedelta(hours=25)),
        mirror(repos[3], interval="0s"),
        mirror(repos[4], updated=None, created=NOW - timedelta(days=1)),
    )
    target = Target(states)
    plan = build_plan(config, repos, states, now=NOW)
    assert {item.target.name: item.health for item in plan.mirrors} == {
        "migrating": MirrorHealth.MIGRATING,
        "failed": MirrorHealth.FAILED,
        "stale": MirrorHealth.STALE,
        "disabled": MirrorHealth.STALE,
    }
    assert {item.kind for item in plan.findings} == {
        FindingKind.FAILED_MIRROR,
        FindingKind.STALE_MIRROR,
        FindingKind.CONFIG_DRIFT,
    }
    assert [action.target.name for action in plan.actions] == ["disabled"]
    assert len(sync_mirrors(config, target, plan, repos)) == 3
    assert {ref.name for ref in target.synced} == {"disabled", "failed", "stale"}


def test_partial_failure_allows_independent_writes(config):
    repos = (upstream("example", "failure"), upstream("example-org", "success"))
    target = Target(error=ForgejoRef("example", "failure"))
    results = apply_plan(config, target, build_plan(config, repos, (), now=NOW))
    assert {result.target.name: result.error for result in results} == {
        "failure": "migration failed",
        "success": None,
    }
    assert tuple(target.repos) == (ForgejoRef("example-org", "success"),)
