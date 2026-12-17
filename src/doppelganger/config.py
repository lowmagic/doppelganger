import math
import os
import re
import tomllib
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from pathlib import Path
from urllib.parse import urlsplit

from doppelganger.models import ConfigError, ForgejoRef, MirrorSettings, NamingStrategy, Upstream
from doppelganger.urls import parse_go_duration_seconds

_NAME = re.compile(r"[a-zA-Z0-9_.-]+")
_LOCK_PATH = "/tmp/mirrorctl.lock"  # noqa: S108 - run_lock opens without following symlinks.


@dataclass(frozen=True, repr=False)
class Credentials:
    github_token: str
    forgejo_token: str = ""

    def __repr__(self) -> str:
        return "Credentials(<redacted>)"

    @property
    def secrets(self) -> tuple[str, str]:
        return self.github_token, self.forgejo_token


@dataclass(frozen=True)
class GitHubConfig:
    username: str
    organizations: tuple[str, ...] = ()
    include_private: bool = True
    include_public: bool = True
    include_forks: bool = False
    include_archived: bool = True
    include: tuple[str, ...] = ("*",)
    exclude: tuple[str, ...] = ()
    api_url: str = "https://api.github.com"
    clone_base_url: str = "https://github.com"

    @property
    def owners(self) -> tuple[str, ...]:
        return (self.username, *self.organizations)


@dataclass(frozen=True)
class ForgejoConfig:
    url: str
    owner: str = ""
    owner_map: tuple[tuple[str, str], ...] = ()
    mirror_interval: str = "1h"
    private: bool = True
    naming_strategy: NamingStrategy = NamingStrategy.ORG_PREFIX
    naming_separator: str = "--"
    lfs: bool = False
    ca_bundle: Path | None = None


@dataclass(frozen=True)
class ReconcileConfig:
    stale_after_hours: float = 24
    concurrency: int = 4
    retries: int = 3
    migration_grace_minutes: float = 30
    timeout_connect_seconds: float = 10
    timeout_read_seconds: float = 60
    max_retry_wait_seconds: float = 120
    lock_path: Path = Path(_LOCK_PATH)
    daemon_interval: str = "24h"


@dataclass(frozen=True)
class AppConfig:
    github: GitHubConfig
    forgejo: ForgejoConfig
    reconcile: ReconcileConfig = field(default_factory=ReconcileConfig)

    def target_owner(self, owner: str) -> str:
        return self.forgejo.owner or dict(self.forgejo.owner_map).get(owner.lower(), owner)

    @property
    def managed_owners(self) -> tuple[str, ...]:
        owners = {self.target_owner(owner).lower(): self.target_owner(owner) for owner in self.github.owners}
        return tuple(owners.values())

    def target(self, upstream: Upstream) -> ForgejoRef:
        source_owner = next(owner for owner in self.github.owners if owner.lower() == upstream.owner.lower())
        prefix = self.forgejo.owner and (
            self.forgejo.naming_strategy == NamingStrategy.OWNER_PREFIX
            or (
                self.forgejo.naming_strategy == NamingStrategy.ORG_PREFIX
                and source_owner.lower() != self.github.username.lower()
            )
        )
        name = f"{upstream.owner}{self.forgejo.naming_separator}{upstream.name}" if prefix else upstream.name
        return ForgejoRef(self.target_owner(source_owner), name)

    def settings(self, upstream: Upstream) -> MirrorSettings:
        return MirrorSettings(self.forgejo.mirror_interval, self.forgejo.private or upstream.private)


def eligible(config: GitHubConfig, repo: Upstream, *, only: str | None = None) -> bool:
    name = repo.full_name.lower()
    return (
        (only is None or name == only.lower())
        and (config.include_private if repo.private else config.include_public)
        and (config.include_forks or not repo.fork)
        and (config.include_archived or not repo.archived)
        and any(fnmatchcase(name, pattern.lower()) for pattern in config.include)
        and not any(fnmatchcase(name, pattern.lower()) for pattern in config.exclude)
    )


def name_part(value: str) -> str:
    if not _NAME.fullmatch(value) or value in (".", ".."):
        raise ValueError(f"invalid owner or repository name {value!r}")
    return value


def repo_filter(value: str | None) -> str | None:
    if value is None:
        return None
    parts = value.split("/")
    if len(parts) != 2:
        raise ValueError("--repo expects owner/name")
    return "/".join(map(name_part, parts))


def duration(value: str) -> int:
    seconds = parse_go_duration_seconds(value)
    if not 0 < seconds <= 2**31 - 1:
        raise ValueError(f"duration {value!r} is outside the supported range")
    return seconds


def _get[T](section: dict[str, object], key: str, kind: type[T], default: T) -> T:
    value = section.get(key, default)
    if type(value) is not kind or not isinstance(value, kind):
        raise ValueError(f"{key!r} must be {kind.__name__}")
    return value


def _table(value: object, name: str) -> dict[str, object]:
    if not isinstance(value, dict):
        raise TypeError(f"{name!r} must be a table")
    return {str(key): item for key, item in value.items()}


def _section(root: dict[str, object], key: str, model: type[object]) -> dict[str, object]:
    section = _table(root.get(key, {}), key)
    allowed = model.__annotations__
    if unknown := section.keys() - allowed.keys():
        raise ValueError(f"unknown {key} keys: {', '.join(sorted(unknown))}")
    return section


def _strings(section: dict[str, object], key: str, default: tuple[str, ...] = ()) -> tuple[str, ...]:
    value = section.get(key, list(default))
    if not isinstance(value, list) or not all(isinstance(item, str) and item.strip() for item in value):
        raise ValueError(f"{key!r} must be an array of nonempty strings")
    return tuple(value)


def _url(value: str, key: str) -> str:
    url = urlsplit(value)
    if (
        url.scheme != "https"
        or not url.hostname
        or url.username is not None
        or url.query
        or url.fragment
        or any(char.isspace() for char in value)
    ):
        raise ValueError(f"{key!r} must be an HTTPS base URL without credentials, query, or fragment")
    _ = url.port
    return value.rstrip("/")


def _github(section: dict[str, object]) -> GitHubConfig:
    username = name_part(_get(section, "username", str, ""))
    orgs = tuple(map(name_part, _strings(section, "organizations")))
    if len({owner.lower() for owner in (username, *orgs)}) != len(orgs) + 1:
        raise ValueError("github owners must be unique")
    return GitHubConfig(
        username=username,
        organizations=orgs,
        include_private=_get(section, "include_private", bool, True),
        include_public=_get(section, "include_public", bool, True),
        include_forks=_get(section, "include_forks", bool, False),
        include_archived=_get(section, "include_archived", bool, True),
        include=_strings(section, "include", ("*",)),
        exclude=_strings(section, "exclude"),
        api_url=_url(_get(section, "api_url", str, GitHubConfig.api_url), "api_url"),
        clone_base_url=_url(
            _get(section, "clone_base_url", str, GitHubConfig.clone_base_url), "clone_base_url"
        ),
    )


def _forgejo(section: dict[str, object], github: GitHubConfig) -> ForgejoConfig:
    owner = _get(section, "owner", str, "")
    owner_map = _table(section.get("owner_map", {}), "owner_map")
    mapped: dict[str, str] = {}
    for key, value in owner_map.items():
        if key.lower() not in {source.lower() for source in github.owners} or key.lower() in mapped:
            raise ValueError(f"invalid or duplicate owner_map key {key!r}")
        if not isinstance(value, str):
            raise TypeError("owner_map values must be owner names")
        mapped[key.lower()] = name_part(value)
    if owner and mapped:
        raise ValueError("owner_map requires 1:1 mode")
    interval = _get(section, "mirror_interval", str, "1h")
    duration(interval)
    separator = _get(section, "naming_separator", str, "--")
    if not _NAME.fullmatch(separator):
        raise ValueError("naming_separator must use letters, digits, dots, underscores, or hyphens")
    bundle = _get(section, "ca_bundle", str, "")
    return ForgejoConfig(
        url=_url(_get(section, "url", str, ""), "forgejo.url"),
        owner=name_part(owner) if owner else "",
        owner_map=tuple(mapped.items()),
        mirror_interval=interval,
        private=_get(section, "private", bool, True),
        naming_strategy=NamingStrategy(_get(section, "naming_strategy", str, "org-prefix")),
        naming_separator=separator,
        lfs=_get(section, "lfs", bool, False),
        ca_bundle=Path(bundle) if bundle else None,
    )


def _number(section: dict[str, object], key: str, default: float, *, allow_zero: bool = False) -> float:
    value = section.get(key, default)
    if (
        type(value) not in (int, float)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or not 0 <= value <= 2**31 - 1
        or (not allow_zero and value == 0)
    ):
        raise ValueError(f"invalid numeric setting {key!r}")
    return float(value)


def _reconcile(section: dict[str, object]) -> ReconcileConfig:
    concurrency = _get(section, "concurrency", int, 4)
    retries = _get(section, "retries", int, 3)
    if not 1 <= concurrency <= 128 or not 0 <= retries <= 20:
        raise ValueError("concurrency must be 1-128 and retries must be 0-20")
    interval = _get(section, "daemon_interval", str, "24h")
    duration(interval)
    lock = _get(section, "lock_path", str, _LOCK_PATH)
    if not lock:
        raise ValueError("lock_path must be nonempty")
    return ReconcileConfig(
        stale_after_hours=_number(section, "stale_after_hours", 24),
        concurrency=concurrency,
        retries=retries,
        migration_grace_minutes=_number(section, "migration_grace_minutes", 30, allow_zero=True),
        timeout_connect_seconds=_number(section, "timeout_connect_seconds", 10),
        timeout_read_seconds=_number(section, "timeout_read_seconds", 60),
        max_retry_wait_seconds=_number(section, "max_retry_wait_seconds", 120),
        lock_path=Path(lock),
        daemon_interval=interval,
    )


def load_config(path: Path) -> AppConfig:
    try:
        with path.open("rb") as file:
            root = tomllib.load(file)
        if unknown := root.keys() - {"github", "forgejo", "reconcile"}:
            raise ConfigError(f"unknown config sections: {', '.join(sorted(unknown))}")
        github = _github(_section(root, "github", GitHubConfig))
        return AppConfig(
            github,
            _forgejo(_section(root, "forgejo", ForgejoConfig), github),
            _reconcile(_section(root, "reconcile", ReconcileConfig)),
        )
    except (OSError, TypeError, ValueError, OverflowError) as error:
        raise ConfigError(f"cannot load config {str(path)!r}: {error}") from None


def load_credentials(*, require_forgejo: bool = True) -> Credentials:
    github = os.getenv("GITHUB_TOKEN", "").strip()
    forgejo = os.getenv("FORGEJO_TOKEN", "").strip()
    for key, value, required in (("GITHUB_TOKEN", github, True), ("FORGEJO_TOKEN", forgejo, require_forgejo)):
        if required and (not value or not re.fullmatch(r"[!-~]+", value)):
            raise ConfigError(f"{key} must contain a valid token (see .env.example)")
    return Credentials(github, forgejo)
