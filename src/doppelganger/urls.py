import re
from urllib.parse import quote, quote_plus, urlsplit


def normalize_repo_url(raw: str) -> str:
    raw = raw.strip()
    if "://" not in raw:
        scp = re.fullmatch(r"(?:[^@/]+@)?([^:/]+):/?(.+)", raw)
        raw = f"ssh://{scp[1]}/{scp[2]}" if scp else f"//{raw}"
    try:
        url = urlsplit(raw)
        host = url.hostname
        port = url.port
    except ValueError:
        return ""
    if not host or url.scheme not in ("", "http", "https", "ssh", "git"):
        return ""
    if ":" in host:
        host = f"[{host}]"
    if port and port != {"http": 80, "https": 443, "ssh": 22, "git": 9418}.get(url.scheme):
        host = f"{host}:{port}"
    path = url.path.strip("/").lower().removesuffix(".git")
    return f"{host}/{path}" if path else ""


def redact(message: str, secrets: tuple[str, ...] = ()) -> str:
    variants = {
        variant
        for secret in secrets
        if secret
        for variant in (secret, quote(secret, safe=""), quote_plus(secret))
    }
    for secret in sorted(variants, key=lambda value: (-len(value), value)):
        message = message.replace(secret, "<redacted>")
    return re.sub(r"((?:https?|ssh|git)://)[^\s/?#]*@", r"\1", message, flags=re.IGNORECASE)


def parse_go_duration_seconds(raw: str) -> int:
    if raw in ("", "0"):
        return 0
    match = re.fullmatch(r"(?:([0-9]+)h)?(?:([0-9]+)m)?(?:([0-9]+)s)?", raw)
    if not match:
        raise ValueError(f"invalid duration {raw!r} (use hours, minutes, and seconds, e.g. '1h30m')")
    hours, minutes, seconds = (int(part or 0) for part in match.groups())
    return hours * 3600 + minutes * 60 + seconds
