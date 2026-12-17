import math
import ssl
import time
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from pathlib import Path
from secrets import SystemRandom

import httpx

from doppelganger.config import ReconcileConfig
from doppelganger.models import ApiError, InventoryIncompleteError

MAX_PAGES = 500
_TRANSIENT = {500, 502, 503, 504}
_REDIRECTS = {301, 302, 303, 307, 308}


def next_link(response: httpx.Response) -> str | None:
    for link in response.links.values():
        if "next" in link.get("rel", "").split():
            return link["url"]
    return None


def _retry_wait(response: httpx.Response, *, rate_limited: bool) -> float | None:
    if header := response.headers.get("Retry-After"):
        try:
            return max(0, int(header))
        except ValueError:
            try:
                return max(
                    0, (parsedate_to_datetime(header).astimezone(UTC) - datetime.now(UTC)).total_seconds()
                )
            except (ValueError, OverflowError):
                pass
    if rate_limited and (reset := response.headers.get("X-RateLimit-Reset")):
        try:
            seconds = float(reset) - time.time()
            if math.isfinite(seconds):
                return max(0, seconds)
        except ValueError:
            pass
    return None


def _tls_error(error: BaseException) -> bool:
    while error.__cause__ is not None:
        if isinstance(error, ssl.SSLError):
            return True
        error = error.__cause__
    return isinstance(error, ssl.SSLError)


class Http:
    def __init__(
        self,
        base: str,
        headers: dict[str, str],
        config: ReconcileConfig,
        log: Callable[[str], None],
        *,
        ca_bundle: Path | None = None,
    ) -> None:
        self.base = httpx.URL(base.rstrip("/") + "/")
        self.config = config
        self.log = log
        self.random = SystemRandom()
        try:
            verify = ssl.create_default_context(cafile=ca_bundle) if ca_bundle else True
            timeout = httpx.Timeout(config.timeout_read_seconds, connect=config.timeout_connect_seconds)
            self.client = httpx.Client(headers=headers, timeout=timeout, verify=verify)
        except (OSError, ValueError) as error:
            raise ApiError(
                "cannot load TLS trust store (check ca_bundle or SSL_CERT_FILE)", fatal=True
            ) from error

    def close(self) -> None:
        self.client.close()

    def _same_origin(self, url: httpx.URL) -> None:
        if (url.scheme, url.host, url.port) != (
            self.base.scheme,
            self.base.host,
            self.base.port,
        ) or url.userinfo:
            raise ApiError("API supplied an unsafe redirect or pagination URL", fatal=True)

    def retry(self, error: ApiError, attempt: int) -> bool:
        if attempt >= self.config.retries or not (error.transient or error.rate_limited):
            return False
        limit = self.config.max_retry_wait_seconds
        if error.wait is not None and error.wait > limit:
            return False
        wait = error.wait
        if wait is None:
            wait = min(limit, 2**attempt * self.random.uniform(0.5, 1.5))
        self.log(f"{error}; retrying in {wait:.1f}s")
        time.sleep(wait)
        return True

    def request(
        self,
        method: str,
        path: str | httpx.URL,
        *,
        params: dict[str, str | int] | None = None,
        payload: dict[str, str | bool] | None = None,
        allow_missing: bool = False,
        follow: bool = False,
        retry: bool = False,
    ) -> httpx.Response:
        url = self.base.join(path)
        for attempt in range(self.config.retries + 1):
            try:
                return self._request(
                    method, url, params=params, payload=payload, allow_missing=allow_missing, follow=follow
                )
            except ApiError as error:
                if not (method == "GET" or retry) or not self.retry(error, attempt):
                    raise
        raise AssertionError("retry loop exhausted")

    def _request(
        self,
        method: str,
        url: httpx.URL,
        *,
        params: dict[str, str | int] | None,
        payload: dict[str, str | bool] | None,
        allow_missing: bool,
        follow: bool,
    ) -> httpx.Response:
        for _ in range(10):
            self._same_origin(url)
            try:
                response = self.client.request(method, url, params=params, json=payload)
            except httpx.RequestError as error:
                if _tls_error(error):
                    raise ApiError(
                        "API TLS verification failed (check the certificate and CA bundle)", fatal=True
                    ) from None
                transient = isinstance(
                    error, (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError)
                )
                raise ApiError(
                    f"{method} API request failed ({type(error).__name__})", transient=transient
                ) from None
            if response.is_success or (allow_missing and response.status_code == 404):
                return response
            if (
                follow
                and response.status_code in _REDIRECTS
                and (location := response.headers.get("Location"))
            ):
                try:
                    url = response.url.join(location)
                except (httpx.InvalidURL, ValueError) as error:
                    raise ApiError("invalid API redirect URL", fatal=True) from error
                params = None
                continue
            status = response.status_code
            rate_limited = status == 429 or (
                status == 403
                and (
                    response.headers.get("X-RateLimit-Remaining") == "0"
                    or "Retry-After" in response.headers
                    or "rate limit" in response.text.lower()
                )
            )
            raise ApiError(
                f"{method} API request returned HTTP {status}" + (" (rate limit)" if rate_limited else ""),
                status=status,
                transient=status in _TRANSIENT,
                rate_limited=rate_limited,
                wait=_retry_wait(response, rate_limited=rate_limited),
            )
        raise ApiError("too many API redirects", fatal=True)

    def linked_pages(self, path: str, params: dict[str, str | int]) -> Iterator[httpx.Response]:
        url = self.base.join(path).copy_merge_params(params)
        visited: set[httpx.URL] = set()
        for _ in range(MAX_PAGES):
            if url in visited:
                raise InventoryIncompleteError("GitHub pagination repeated a page")
            visited.add(url)
            response = self.request("GET", url)
            yield response
            if not (link := next_link(response)):
                return
            try:
                url = response.url.join(link)
            except (httpx.InvalidURL, ValueError) as error:
                raise InventoryIncompleteError("invalid GitHub pagination URL") from error
        raise InventoryIncompleteError("GitHub pagination exceeded the page limit")


def json_body(response: httpx.Response) -> object:
    try:
        return response.json()
    except ValueError:
        raise ApiError("API returned invalid JSON") from None


def record(value: object) -> dict[str, object]:
    if not isinstance(value, dict):
        raise ApiError("API returned an invalid object")
    return {str(key): item for key, item in value.items()}


def items(value: object) -> list[object]:
    if not isinstance(value, list):
        raise ApiError("API returned an invalid repository list")
    return list(value)


def string(data: dict[str, object], key: str, default: str | None = None) -> str:
    value = data.get(key, default)
    if not isinstance(value, str):
        raise ApiError(f"API returned an invalid {key!r}")
    return value


def boolean(data: dict[str, object], key: str, *, default: bool | None = None) -> bool:
    value = data.get(key, default)
    if not isinstance(value, bool):
        raise ApiError(f"API returned an invalid {key!r}")
    return value
