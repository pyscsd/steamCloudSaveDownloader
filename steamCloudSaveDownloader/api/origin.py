import re
from ipaddress import IPv6Address
from urllib.parse import urlsplit

from starlette.requests import HTTPConnection


def configured_origin(value: str | None) -> str | None:
    if not value:
        return None

    url = value.strip()
    try:
        parts = urlsplit(url)
        if (
            parts.scheme not in {"http", "https"}
            or parts.hostname is None
            or parts.username is not None
            or parts.path not in {"", "/"}
            or any(char.isspace() or char in "\\?#%" for char in url)
        ):
            raise ValueError
        port = parts.port
        if port == 0:
            raise ValueError
        if ":" in parts.hostname:
            host = f"[{IPv6Address(parts.hostname).compressed}]"
        else:
            host = parts.hostname.encode("idna").decode("ascii")
            if not re.fullmatch(r"[a-z0-9.-]+", host):
                raise ValueError
    except (ValueError, UnicodeError):
        raise ValueError("SCSD_WEB_PUBLIC_URL must be an HTTP or HTTPS origin, such as https://scsd.example.com.") from None

    default_port = 443 if parts.scheme == "https" else 80
    suffix = f":{port}" if port is not None and port != default_port else ""
    return f"{parts.scheme}://{host}{suffix}"


def target_origin(connection: HTTPConnection) -> str:
    public_origin = connection.app.state.public_origin
    if public_origin:
        return public_origin
    scheme = {"ws": "http", "wss": "https"}.get(connection.url.scheme, connection.url.scheme)
    return f"{scheme}://{connection.url.netloc}"


def matches_origin(connection: HTTPConnection, *, allow_missing: bool = False) -> bool:
    source = connection.headers.get("origin")
    return (source is None and allow_missing) or source == target_origin(connection)
