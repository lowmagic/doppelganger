from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum


class ConfigError(Exception):
    pass


class ApiError(Exception):
    def __init__(
        self,
        message: str,
        *,
        status: int | None = None,
        transient: bool = False,
        rate_limited: bool = False,
        wait: float | None = None,
        fatal: bool = False,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.transient = transient
        self.rate_limited = rate_limited
        self.wait = wait
        self.fatal = fatal or status in (401, 403) or rate_limited


class AuthError(Exception):
    pass


class InventoryIncompleteError(Exception):
    pass


class CollisionError(Exception):
    pass


class LockError(Exception):
    pass


class NamingStrategy(StrEnum):
    ORG_PREFIX = "org-prefix"
    OWNER_PREFIX = "owner-prefix"
    FLAT = "flat"


class ActionKind(StrEnum):
    CREATE = "create"
    UPDATE_SETTINGS = "update_settings"
    SYNC = "sync"


class FindingKind(StrEnum):
    CONFIG_DRIFT = "config_drift"
    COLLISION = "collision"
    RENAMED = "renamed"
    TRANSFERRED = "transferred"
    UPSTREAM_DISAPPEARED = "upstream_disappeared"
    UNEXPECTED_UPSTREAM = "unexpected_upstream"
    FAILED_MIRROR = "failed_mirror"
    STALE_MIRROR = "stale_mirror"


class MirrorHealth(StrEnum):
    HEALTHY = "healthy"
    MIGRATING = "migrating"
    STALE = "stale"
    FAILED = "failed"


@dataclass(frozen=True)
class ForgejoRef:
    owner: str
    name: str

    @property
    def full_name(self) -> str:
        return f"{self.owner}/{self.name}"

    @property
    def key(self) -> str:
        return self.full_name.lower()


@dataclass(frozen=True)
class Upstream:
    owner: str
    name: str
    clone_url: str
    private: bool
    fork: bool = False
    archived: bool = False
    description: str = ""

    @property
    def full_name(self) -> str:
        return f"{self.owner}/{self.name}"


@dataclass(frozen=True)
class Repository:
    ref: ForgejoRef
    mirror: bool
    original_url: str
    private: bool
    mirror_interval: str = ""
    mirror_updated: datetime | None = None
    created_at: datetime | None = None


@dataclass(frozen=True)
class MirrorSettings:
    interval: str
    private: bool


@dataclass(frozen=True)
class Action:
    kind: ActionKind
    target: ForgejoRef
    upstream: Upstream
    settings: MirrorSettings | None = None


@dataclass(frozen=True)
class Finding:
    kind: FindingKind
    target: ForgejoRef
    upstream: str
    detail: str = ""
    moved_to: str | None = None
    expected_target: ForgejoRef | None = None


@dataclass(frozen=True)
class MirrorStatus:
    target: ForgejoRef
    upstream: str
    health: MirrorHealth


@dataclass(frozen=True)
class Plan:
    actions: tuple[Action, ...] = ()
    findings: tuple[Finding, ...] = ()
    mirrors: tuple[MirrorStatus, ...] = ()


@dataclass(frozen=True)
class MutationResult:
    kind: ActionKind
    target: ForgejoRef
    error: str | None = None
    fatal: bool = False
    collision: bool = False
