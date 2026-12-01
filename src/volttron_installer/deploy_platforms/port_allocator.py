import socket
from collections.abc import Awaitable, Callable, Iterator
from urllib.parse import ParseResult, urlparse

from volttron_installer import db

MAX_CANDIDATES = 32


def _normalize_host(host: str) -> str:
    host = (host or "localhost").strip().lower()
    if host in {"127.0.0.1", "::1", "0.0.0.0", "::", "*"}:
        return "localhost"
    return host


def _is_port_bound(host: str, port: int) -> bool:
    connect_host = {"0.0.0.0": "127.0.0.1", "::": "::1"}.get(host, host)
    try:
        with socket.create_connection((connect_host, port), timeout=0.5):
            return True
    except ConnectionRefusedError:
        return False


def _bind_address(address: str) -> ParseResult:
    parsed = urlparse(address.strip())
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username is not None:
        raise ValueError("Enter an HTTP or HTTPS bind URL, for example http://127.0.0.1:8443.")
    if parsed.port == 0:
        raise ValueError("The web bind port must be between 1 and 65535.")
    return parsed


def _port(parsed: ParseResult) -> int:
    return parsed.port or (443 if parsed.scheme == "https" else 80)


def _ports_recorded_for_host(host: str) -> set[int]:
    normalized_host = _normalize_host(host)
    ports: set[int] = set()
    for instance in db.get_instances():
        if _normalize_host(instance.get("host", "localhost")) != normalized_host:
            continue
        # Prefer the listen address; the management address may use a different port.
        address = instance.get("web_listen_address") or instance.get("web_bind_address")
        if address:
            try:
                ports.add(_port(_bind_address(address)))
            except ValueError:
                # A stale malformed record shouldn't prevent another deployment.
                continue
    return ports


def _candidates(start: int, recorded: set[int], messages: list[str]) -> Iterator[int]:
    end = min(start + MAX_CANDIDATES - 1, 65535)
    for port in range(start, end + 1):
        if port in recorded:
            messages.append(f"Web port {port} is already recorded for this host.")
        else:
            yield port


def _ports_unavailable(parsed: ParseResult) -> ValueError:
    return ValueError(f"No available web port starting at {_port(parsed)}. Choose a different port.")


def _allocated(parsed: ParseResult, port: int, messages: list[str]) -> tuple[str, list[str]]:
    hostname = parsed.hostname
    netloc = f"[{hostname}]:{port}" if ":" in hostname else f"{hostname}:{port}"
    address = parsed._replace(netloc=netloc, params="", query="", fragment="").geturl()
    if port != _port(parsed):
        messages.append(f"Using web bind address {address}.")
    return address, messages


def allocate_web_bind_address(requested_address: str, host: str, can_probe_socket: bool) -> tuple[str, list[str]]:
    """Find a local web port not recorded or already listening."""
    parsed = _bind_address(requested_address)
    messages: list[str] = []
    for port in _candidates(_port(parsed), _ports_recorded_for_host(host), messages):
        if not can_probe_socket or not _is_port_bound(parsed.hostname, port):
            return _allocated(parsed, port, messages)
        messages.append(f"Web port {port} is already listening on the local host.")
    raise _ports_unavailable(parsed)


async def allocate_remote_web_bind_address(
    requested_address: str,
    host: str,
    is_remote_port_bound: Callable[[str, int], Awaitable[bool]],
) -> tuple[str, list[str]]:
    """Find a remote web port without treating SSH failures as available ports."""
    parsed = _bind_address(requested_address)
    messages: list[str] = []
    for port in _candidates(_port(parsed), _ports_recorded_for_host(host), messages):
        if not await is_remote_port_bound(parsed.hostname, port):
            return _allocated(parsed, port, messages)
        messages.append(f"Web port {port} is already listening on the remote host.")
    raise _ports_unavailable(parsed)
