from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime

from doppelganger.config import AppConfig, Credentials, name_part
from doppelganger.http import MAX_PAGES, Http, boolean, items, json_body, next_link, record, string
from doppelganger.models import (
    ApiError,
    AuthError,
    CollisionError,
    ForgejoRef,
    InventoryIncompleteError,
    MirrorSettings,
    Repository,
    Upstream,
)
from doppelganger.urls import normalize_repo_url

_PAGE_SIZE = 50
_AMBIGUOUS = {409, 422, 500, 502, 503, 504}


@dataclass(frozen=True)
class Identity:
    login: str
    account_id: int
    is_admin: bool


@dataclass(frozen=True)
class OwnerEndpoint:
    path: str
    user_id: int | None = None


def _id(data: dict[str, object]) -> int:
    value = data.get("id")
    if type(value) is not int or not isinstance(value, int) or value <= 0:
        raise ApiError("Forgejo returned an invalid user id")
    return value


def _date(data: dict[str, object], key: str) -> datetime | None:
    value = data.get(key)
    if value is None or value == "":
        return None
    try:
        parsed = datetime.fromisoformat(string(data, key))
    except ValueError:
        raise ApiError(f"Forgejo returned an invalid {key}") from None
    if parsed.year <= 1:
        return None
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed


def _repository(value: object) -> Repository:
    data = record(value)
    original = data.get("original_url") or ""
    if not isinstance(original, str):
        raise ApiError("Forgejo returned an invalid original_url")
    return Repository(
        ForgejoRef(name_part(string(record(data.get("owner")), "login")), name_part(string(data, "name"))),
        boolean(data, "mirror"),
        original,
        boolean(data, "private"),
        string(data, "mirror_interval", ""),
        _date(data, "mirror_updated"),
        _date(data, "created_at"),
    )


class ForgejoClient:
    def __init__(self, config: AppConfig, credentials: Credentials, log: Callable[[str], None]) -> None:
        self.config = config
        self.credentials = credentials
        self.http = Http(
            config.forgejo.url,
            {"Authorization": f"token {credentials.forgejo_token}", "Accept": "application/json"},
            config.reconcile,
            log,
            ca_bundle=config.forgejo.ca_bundle,
        )

    def close(self) -> None:
        self.http.close()

    def verify(self) -> Identity:
        try:
            data = record(json_body(self.http.request("GET", "api/v1/user")))
        except ApiError as error:
            if error.status in (401, 403) and not error.rate_limited:
                raise AuthError("Forgejo token could not verify its account") from error
            raise
        return Identity(string(data, "login"), _id(data), boolean(data, "is_admin", default=False))

    def version(self) -> str:
        version = string(record(json_body(self.http.request("GET", "api/v1/version"))), "version")
        self.http.log(f"Forgejo version {version}")
        return version

    def verify_schema(self) -> bool:
        response = self.http.request("GET", "swagger.v1.json", allow_missing=True)
        if response.status_code == 404:
            self.http.log("Forgejo Swagger is unavailable (HTTP 404)")
            return False
        schema = record(json_body(response))
        paths = record(schema.get("paths"))
        required = {"/repos/migrate", "/repos/{owner}/{repo}", "/repos/{owner}/{repo}/mirror-sync"}
        if missing := required - paths.keys():
            raise ApiError(f"Forgejo Swagger is missing paths: {', '.join(sorted(missing))}")
        definitions = record(schema.get("definitions"))
        properties = record(record(definitions.get("MigrateRepoOptions")).get("properties"))
        if missing := {"mirror_interval", "auth_token", "lfs"} - properties.keys():
            raise ApiError(f"Forgejo Swagger lacks migration options: {', '.join(sorted(missing))}")
        return True

    def _owner(self, owner: str, identity: Identity) -> OwnerEndpoint:
        if owner.lower() == identity.login.lower():
            return OwnerEndpoint("api/v1/user/repos")
        org = self.http.request("GET", f"api/v1/orgs/{owner}", allow_missing=True)
        if org.status_code != 404:
            return OwnerEndpoint(f"api/v1/orgs/{owner}/repos")
        user = self.http.request("GET", f"api/v1/users/{owner}", allow_missing=True)
        if user.status_code == 404:
            raise AuthError(f"create the Forgejo user or organization {owner!r} first")
        if not identity.is_admin:
            raise AuthError(
                f"use a Forgejo organization or a token belonging to {owner!r} to see private mirrors"
            )
        return OwnerEndpoint("api/v1/repos/search", _id(record(json_body(user))))

    def _list_owner(self, endpoint: OwnerEndpoint, owner: str) -> tuple[Repository, ...]:
        found: dict[str, Repository] = {}
        seen: set[str] = set()
        fetched = 0
        total: int | None = None
        for page in range(1, MAX_PAGES + 1):
            params: dict[str, str | int] = {"page": page, "limit": _PAGE_SIZE}
            if endpoint.user_id is not None:
                params.update(uid=endpoint.user_id, exclusive="true")
            response = self.http.request("GET", endpoint.path, params=params)
            body = json_body(response)
            if endpoint.user_id is not None:
                search = record(body)
                if search.get("ok") is False:
                    raise InventoryIncompleteError("Forgejo user repository search failed")
                body = search.get("data")
            values = items(body)
            for value in values:
                row = record(value)
                ref = ForgejoRef(string(record(row.get("owner")), "login"), string(row, "name"))
                if ref.key in seen:
                    raise InventoryIncompleteError("Forgejo pagination repeated a repository")
                seen.add(ref.key)
                if ref.owner.lower() == owner.lower():
                    repo = _repository(value)
                    found[repo.ref.key] = repo
            fetched += len(values)
            if (header := response.headers.get("X-Total-Count")) is not None:
                try:
                    count = int(header)
                except ValueError:
                    raise InventoryIncompleteError("Forgejo returned an invalid X-Total-Count") from None
                if (total is not None and total != count) or count < fetched:
                    raise InventoryIncompleteError("Forgejo pagination disagrees with X-Total-Count")
                total = count
            has_next = next_link(response) is not None
            if total is not None and fetched == total:
                if has_next:
                    raise InventoryIncompleteError("Forgejo next page exceeds X-Total-Count")
                return tuple(found.values())
            if not has_next and len(values) < _PAGE_SIZE:
                if total is not None:
                    raise InventoryIncompleteError("Forgejo pagination ended before X-Total-Count")
                return tuple(found.values())
        raise InventoryIncompleteError("Forgejo pagination exceeded the page limit")

    def inventory(self) -> tuple[Repository, ...]:
        identity = self.verify()
        repos: list[Repository] = []
        for owner in self.config.managed_owners:
            try:
                endpoint = self._owner(name_part(owner), identity)
                repos.extend(self._list_owner(endpoint, owner))
            except (ApiError, AuthError, InventoryIncompleteError, ValueError) as error:
                raise InventoryIncompleteError(
                    f"Forgejo inventory for {owner!r} is incomplete: {error}"
                ) from error
        return tuple(repos)

    @staticmethod
    def _path(ref: ForgejoRef) -> str:
        return f"api/v1/repos/{name_part(ref.owner)}/{name_part(ref.name)}"

    def get(self, ref: ForgejoRef) -> Repository | None:
        response = self.http.request("GET", self._path(ref), allow_missing=True)
        return None if response.status_code == 404 else _repository(json_body(response))

    def create(self, ref: ForgejoRef, repo: Upstream, settings: MirrorSettings) -> None:
        payload: dict[str, str | bool] = {
            "clone_addr": repo.clone_url,
            "repo_name": ref.name,
            "repo_owner": ref.owner,
            "service": "github" if repo.private else "git",
            "mirror": True,
            "mirror_interval": settings.interval,
            "private": settings.private,
            "lfs": self.config.forgejo.lfs,
            "issues": False,
            "pull_requests": False,
            "releases": False,
            "wiki": False,
            "labels": False,
            "milestones": False,
            "description": repo.description,
        }
        if repo.private:
            payload["auth_token"] = self.credentials.github_token
        for attempt in range(self.config.reconcile.retries + 1):
            try:
                self.http.request("POST", "api/v1/repos/migrate", payload=payload)
            except ApiError as error:
                if not (error.transient or error.rate_limited or error.status in _AMBIGUOUS):
                    raise
                existing = self.get(ref)
                if existing is not None:
                    if existing.mirror and normalize_repo_url(existing.original_url) == normalize_repo_url(
                        repo.clone_url
                    ):
                        return
                    raise CollisionError("destination became occupied during migration") from None
                if error.status == 500 or not self.http.retry(error, attempt):
                    raise
            else:
                return

    def update(self, ref: ForgejoRef, settings: MirrorSettings) -> None:
        self.http.request(
            "PATCH",
            self._path(ref),
            payload={"mirror_interval": settings.interval, "private": settings.private},
            retry=True,
        )

    def sync(self, ref: ForgejoRef) -> None:
        self.http.request("POST", f"{self._path(ref)}/mirror-sync")
