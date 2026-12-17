from collections.abc import Callable

from doppelganger.config import AppConfig, Credentials, name_part
from doppelganger.http import Http, boolean, items, json_body, record, string
from doppelganger.models import ApiError, AuthError, InventoryIncompleteError, Upstream


def _repo_name(data: dict[str, object]) -> tuple[str, str]:
    try:
        owner, name = string(data, "full_name").split("/")
        return name_part(owner), name_part(name)
    except ValueError:
        raise ApiError("GitHub returned an invalid repository name") from None


class GitHubClient:
    def __init__(self, config: AppConfig, credentials: Credentials, log: Callable[[str], None]) -> None:
        self.config = config.github
        self.http = Http(
            self.config.api_url,
            {
                "Authorization": f"Bearer {credentials.github_token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "doppelganger/0.0.0",
            },
            config.reconcile,
            log,
        )

    def close(self) -> None:
        self.http.close()

    def verify(self) -> str:
        try:
            login = string(record(json_body(self.http.request("GET", "user"))), "login")
        except ApiError as error:
            if error.status in (401, 403) and not error.rate_limited:
                raise AuthError("GitHub token could not verify the configured account") from error
            raise
        if login.lower() != self.config.username.lower():
            raise AuthError("GitHub token identity does not match github.username")
        return login

    def _repository(self, data: dict[str, object]) -> Upstream:
        owner, name = _repo_name(data)
        return Upstream(
            owner,
            name,
            f"{self.config.clone_base_url}/{owner}/{name}.git",
            boolean(data, "private"),
            boolean(data, "fork", default=False),
            boolean(data, "archived", default=False),
            string(data, "description", "") if data.get("description") is not None else "",
        )

    def _owner_inventory(self, owner: str, *, personal: bool) -> tuple[Upstream, ...]:
        path = "user/repos" if personal else f"orgs/{owner}/repos"
        scope = {"affiliation": "owner"} if personal else {"type": "all"}
        params: dict[str, str | int] = {**scope, "per_page": 100, "sort": "full_name", "direction": "asc"}
        repos: dict[str, Upstream] = {}
        for page in self.http.linked_pages(path, params):
            for value in items(json_body(page)):
                data = record(value)
                login = string(record(data.get("owner")), "login")
                if login.lower() != owner.lower():
                    continue
                repo = self._repository(data)
                if repo.owner.lower() != owner.lower():
                    raise InventoryIncompleteError("GitHub repository owner disagrees with full_name")
                key = repo.full_name.lower()
                if key in repos:
                    raise InventoryIncompleteError("GitHub pagination repeated a repository")
                repos[key] = repo
        return tuple(repos.values())

    def inventory(self) -> tuple[Upstream, ...]:
        self.verify()
        repos: list[Upstream] = []
        for index, owner in enumerate(self.config.owners):
            try:
                repos.extend(self._owner_inventory(owner, personal=index == 0))
            except (ApiError, InventoryIncompleteError) as error:
                raise InventoryIncompleteError(
                    f"GitHub inventory for {owner!r} is incomplete: {error}"
                ) from error
        return tuple(repos)

    def probe(self, owner: str, name: str) -> str | None:
        response = self.http.request(
            "GET", f"repos/{name_part(owner)}/{name_part(name)}", follow=True, allow_missing=True
        )
        if response.status_code == 404:
            return None
        return "/".join(_repo_name(record(json_body(response))))
