from collections import Counter, defaultdict
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from typing import Protocol

from doppelganger.config import AppConfig, eligible, name_part
from doppelganger.models import (
    Action,
    ActionKind,
    ApiError,
    CollisionError,
    Finding,
    FindingKind,
    ForgejoRef,
    InventoryIncompleteError,
    MirrorHealth,
    MirrorSettings,
    MirrorStatus,
    MutationResult,
    Plan,
    Repository,
    Upstream,
)
from doppelganger.urls import normalize_repo_url, parse_go_duration_seconds


class GitHubSource(Protocol):
    def inventory(self) -> tuple[Upstream, ...]: ...
    def probe(self, owner: str, name: str) -> str | None: ...


class ForgejoTarget(Protocol):
    def inventory(self) -> tuple[Repository, ...]: ...
    def version(self) -> str: ...
    def verify_schema(self) -> bool: ...
    def create(self, ref: ForgejoRef, repo: Upstream, settings: MirrorSettings) -> None: ...
    def update(self, ref: ForgejoRef, settings: MirrorSettings) -> None: ...
    def sync(self, ref: ForgejoRef) -> None: ...


def evaluate_status(config: AppConfig, repo: Repository, now: datetime) -> MirrorHealth:
    if repo.mirror_updated is None or repo.mirror_updated.year <= 1:
        if repo.created_at and now - repo.created_at < timedelta(
            minutes=config.reconcile.migration_grace_minutes
        ):
            return MirrorHealth.MIGRATING
        return MirrorHealth.FAILED
    if not parse_go_duration_seconds(repo.mirror_interval) or now - repo.mirror_updated > timedelta(
        hours=config.reconcile.stale_after_hours,
    ):
        return MirrorHealth.STALE
    return MirrorHealth.HEALTHY


def _source_name(config: AppConfig, url: str) -> str | None:
    prefix = normalize_repo_url(f"{config.github.clone_base_url}/placeholder").removesuffix("placeholder")
    if not url.startswith(prefix):
        return None
    parts = url.removeprefix(prefix).split("/")
    if len(parts) != 2 or parts[0] not in {owner.lower() for owner in config.github.owners}:
        return None
    try:
        return "/".join(map(name_part, parts))
    except ValueError:
        return None


def _missing(
    mirror: Repository,
    name: str,
    moves: dict[str, str | None],
) -> Finding | None:
    if name not in moves:
        raise InventoryIncompleteError(f"missing GitHub probe for {name!r}")
    moved = moves[name]
    if moved is None:
        return Finding(FindingKind.UPSTREAM_DISAPPEARED, mirror.ref, name)
    if moved.lower() == name:
        raise InventoryIncompleteError(f"GitHub still resolves {name!r} but omitted it from the inventory")
    kind = (
        FindingKind.RENAMED
        if moved.split("/")[0].lower() == name.split("/", maxsplit=1)[0]
        else FindingKind.TRANSFERRED
    )
    return Finding(kind, mirror.ref, name, moved_to=moved)


def _match(
    config: AppConfig,
    upstream: Upstream,
    matches: list[Repository],
    target: ForgejoRef,
    occupied: Repository | None,
    *,
    colliding: bool,
) -> tuple[Action | None, Finding | None]:
    name = upstream.full_name
    if colliding:
        return None, Finding(
            FindingKind.COLLISION, target, name, "multiple upstreams map to this destination"
        )
    if occupied is not None and occupied not in matches:
        return None, Finding(
            FindingKind.COLLISION, target, name, "destination is occupied by another repository"
        )
    if len(matches) > 1:
        return None, Finding(FindingKind.COLLISION, target, name, "multiple mirrors point to this upstream")
    settings = config.settings(upstream)
    if not matches:
        return Action(ActionKind.CREATE, target, upstream, settings), None
    match = matches[0]
    drift = match.private != settings.private or parse_go_duration_seconds(
        match.mirror_interval,
    ) != parse_go_duration_seconds(settings.interval)
    action = Action(ActionKind.UPDATE_SETTINGS, match.ref, upstream, settings) if drift else None
    if match.ref.key != target.key:
        return action, Finding(
            FindingKind.CONFIG_DRIFT,
            match.ref,
            name,
            f"expected location {target.full_name}",
            expected_target=target,
        )
    if drift:
        return action, Finding(FindingKind.CONFIG_DRIFT, match.ref, name, "mirror settings differ")
    return None, None


def _in_scope(mirror: Repository, name: str | None, only: str | None, target: ForgejoRef | None) -> bool:
    return only is None or name == only.lower() or (target is not None and mirror.ref.key == target.key)


def build_plan(
    config: AppConfig,
    upstreams: tuple[Upstream, ...],
    repositories: tuple[Repository, ...],
    *,
    now: datetime,
    moves: dict[str, str | None] | None = None,
    only: str | None = None,
) -> Plan:
    discovered = {normalize_repo_url(repo.clone_url): repo for repo in upstreams}
    selected = {url: repo for url, repo in discovered.items() if eligible(config.github, repo, only=only)}
    targets = {url: config.target(repo) for url, repo in selected.items()}
    counts = Counter(target.key for target in targets.values())
    occupied = {repo.ref.key: repo for repo in repositories}
    mirrors_by_url: dict[str, list[Repository]] = defaultdict(list)
    selected_target = next(iter(targets.values()), None) if only else None
    actions: list[Action] = []
    findings: list[Finding] = []
    mirrors: list[MirrorStatus] = []
    for mirror in repositories:
        if not mirror.mirror:
            continue
        url = normalize_repo_url(mirror.original_url)
        mirrors_by_url[url].append(mirror)
        name = _source_name(config, url)
        if not _in_scope(mirror, name, only, selected_target):
            continue
        if url in discovered and url not in selected:
            continue
        if name is None:
            findings.append(Finding(FindingKind.UNEXPECTED_UPSTREAM, mirror.ref, url))
            continue
        if url not in discovered and (finding := _missing(mirror, name, moves or {})):
            findings.append(finding)
        health = evaluate_status(config, mirror, now)
        mirrors.append(MirrorStatus(mirror.ref, name, health))
        if health in (MirrorHealth.FAILED, MirrorHealth.STALE):
            kind = FindingKind.FAILED_MIRROR if health == MirrorHealth.FAILED else FindingKind.STALE_MIRROR
            findings.append(Finding(kind, mirror.ref, name))
    for url, upstream in selected.items():
        target = targets[url]
        action, finding = _match(
            config,
            upstream,
            mirrors_by_url[url],
            target,
            occupied.get(target.key),
            colliding=counts[target.key] > 1,
        )
        if action:
            actions.append(action)
        if finding:
            findings.append(finding)
    return Plan(
        tuple(sorted(actions, key=lambda item: (item.target.key, item.kind))),
        tuple(sorted(findings, key=lambda item: (item.target.key, item.kind, item.upstream.lower()))),
        tuple(sorted(mirrors, key=lambda item: item.target.key)),
    )


def inspect(
    config: AppConfig,
    github: GitHubSource,
    forgejo: ForgejoTarget,
    *,
    only: str | None = None,
) -> tuple[Plan, tuple[Upstream, ...]]:
    upstreams = github.inventory()
    repositories = forgejo.inventory()
    discovered = {normalize_repo_url(repo.clone_url) for repo in upstreams}
    target = next(
        (config.target(repo) for repo in upstreams if only and eligible(config.github, repo, only=only)), None
    )
    names: set[str] = set()
    for mirror in repositories:
        if not mirror.mirror:
            continue
        url = normalize_repo_url(mirror.original_url)
        name = _source_name(config, url)
        if name and url not in discovered and _in_scope(mirror, name, only, target):
            names.add(name)
    moves: dict[str, str | None] = {}
    for name in sorted(names):
        owner, repo = name.split("/")
        moves[name] = github.probe(owner, repo)
    return build_plan(
        config, upstreams, repositories, now=datetime.now(UTC), moves=moves, only=only
    ), upstreams


def _execute(forgejo: ForgejoTarget, action: Action) -> MutationResult:
    try:
        if action.kind == ActionKind.SYNC:
            forgejo.sync(action.target)
        elif action.settings is None:
            raise AssertionError("settings are required for a mirror mutation")
        elif action.kind == ActionKind.CREATE:
            forgejo.create(action.target, action.upstream, action.settings)
        else:
            forgejo.update(action.target, action.settings)
    except CollisionError as error:
        return MutationResult(action.kind, action.target, str(error), collision=True)
    except ApiError as error:
        return MutationResult(action.kind, action.target, str(error), fatal=error.fatal)
    return MutationResult(action.kind, action.target)


def _parallel(
    config: AppConfig,
    actions: tuple[Action, ...],
    execute: Callable[[Action], MutationResult],
) -> tuple[MutationResult, ...]:
    with ThreadPoolExecutor(max_workers=config.reconcile.concurrency) as pool:
        return tuple(pool.map(execute, actions))


def apply_plan(config: AppConfig, forgejo: ForgejoTarget, plan: Plan) -> tuple[MutationResult, ...]:
    return _parallel(config, plan.actions, lambda action: _execute(forgejo, action))


def sync_mirrors(
    config: AppConfig,
    forgejo: ForgejoTarget,
    plan: Plan,
    upstreams: tuple[Upstream, ...],
    *,
    only: str | None = None,
) -> tuple[MutationResult, ...]:
    sources = {repo.full_name.lower(): repo for repo in upstreams if eligible(config.github, repo, only=only)}
    blocked = {finding.upstream.lower() for finding in plan.findings if finding.kind == FindingKind.COLLISION}
    actions = tuple(
        Action(ActionKind.SYNC, mirror.target, sources[mirror.upstream])
        for mirror in plan.mirrors
        if mirror.health != MirrorHealth.MIGRATING and mirror.upstream in sources.keys() - blocked
    )
    return _parallel(config, actions, lambda action: _execute(forgejo, action))


def validate_setup(github: GitHubSource, forgejo: ForgejoTarget) -> dict[str, str | int | bool]:
    version = forgejo.version()
    swagger = forgejo.verify_schema()
    return {
        "forgejo_version": version,
        "swagger_checked": swagger,
        "upstream_count": len(github.inventory()),
        "target_count": len(forgejo.inventory()),
    }
