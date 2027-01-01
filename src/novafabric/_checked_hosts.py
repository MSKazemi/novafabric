# Copyright 2024 NovaFabric Contributors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Where an opt-in, read-only collector may send a credential.

The caller names the hosts. Such a host is resolved once, every address it gives must be
acceptable, and each request connects to one of those addresses under the original name:
``Host`` and the TLS server name, and so certificate verification, stay the name, and a
second lookup cannot send the request to an address that was never checked.

No message raised here holds a credential or anything a server sent.
"""

from __future__ import annotations

import ipaddress
import socket
import ssl
import time
from collections.abc import Collection, Iterable, Mapping
from typing import Any, Final

import httpcore
import httpx

from novafabric._decode_error import without_document

#: Addresses a self-hosted server may have when the caller allows private ones.
_PRIVATE_NETWORKS: Final = tuple(
    ipaddress.ip_network(n)
    for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10", "fc00::/7")
)
#: Cloud metadata, credential and platform services inside otherwise usable ranges.
_METADATA_ADDRESSES: Final = frozenset(
    ipaddress.ip_address(a)
    for a in (
        "100.100.100.200",  # Alibaba Cloud metadata
        "168.63.129.16",  # Azure platform
        "fd00:ec2::254",  # AWS metadata
        "fd00:ec2::23",  # AWS EKS Pod Identity
        "fd20:ce::254",  # Google Cloud metadata
        "fd00:c1::a9fe:a9fe",  # Oracle Cloud metadata
    )
)
_NAT64: Final = ipaddress.ip_network("64:ff9b::/96")


class RefusedHost(ValueError):
    """The host does not resolve, or one of its addresses is not acceptable."""


def is_listed(host: str, allowed_hosts: Collection[str]) -> bool:
    """Whether the caller named *host*. Ports are not part of a name."""
    # A bare string is a collection of characters, which is not what was meant.
    if isinstance(allowed_hosts, str):
        return False
    return host.lower() in {name.lower() for name in allowed_hosts}


def is_loopback_name(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _judged_address(address: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address:
    """The address the rules apply to.

    A zone suffix would make an address compare unequal to the listed one, and an IPv6
    form that carries an IPv4 address is judged as that address.
    """
    ip = ipaddress.ip_address(address.partition("%")[0])
    if isinstance(ip, ipaddress.IPv6Address):
        carried = ip.ipv4_mapped or ip.sixtofour
        if carried is None and ip in _NAT64:
            carried = ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
        return carried or ip
    return ip


def _platform_or_site_local(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """A cloud platform service, or fec0::/10 (withdrawn; ``is_global`` is true for it)."""
    return ip in _METADATA_ADDRESSES or (
        isinstance(ip, ipaddress.IPv6Address) and ip.is_site_local
    )


def is_platform_address(address: str) -> bool:
    """Whether *address* is refused although it may look publicly reachable.

    For outbound callers that classify addresses themselves. Raises ``ValueError``
    for a string that is not an IP address.
    """
    return _platform_or_site_local(_judged_address(address))


def _address_allowed(address: str, *, loopback: bool, allow_private: bool) -> bool:
    ip = _judged_address(address)
    if loopback:
        return ip.is_loopback
    if _platform_or_site_local(ip):
        return False
    if ip.is_global and not (ip.is_multicast or ip.is_reserved):
        return True
    return allow_private and any(ip in network for network in _PRIVATE_NETWORKS)


def checked_addresses(url: httpx.URL, *, allow_private: bool) -> tuple[str, ...]:
    """The addresses of *url*'s host, resolved once; refused if any is not allowed.

    A loopback name must resolve to loopback addresses, any other host to public ones.
    *allow_private* also accepts private network addresses; link-local and cloud
    metadata addresses are refused either way.

    Raises:
        RefusedHost: the host does not resolve, or an address is refused.
    """
    host = url.raw_host.decode("ascii")  # the name Host and SNI will carry
    try:
        ipaddress.ip_address(host)
        addresses = [host]
    except ValueError:
        try:
            infos = socket.getaddrinfo(host, url.port, type=socket.SOCK_STREAM)
        except (OSError, UnicodeError) as exc:
            raise RefusedHost("the host does not resolve") from without_document(exc)
        addresses = list(dict.fromkeys(str(info[4][0]) for info in infos))
    loopback = is_loopback_name(host)
    if not addresses or not all(
        _address_allowed(a, loopback=loopback, allow_private=allow_private) for a in addresses
    ):
        raise RefusedHost("the host resolves to a refused address")
    return tuple(addresses)


class _DeadlineStream(httpcore.NetworkStream):
    """A connection whose every step ends by *deadline* (``time.monotonic``).

    A request's timeout bounds one step only, so a server that sends a byte, or an
    informational reply, now and then would never run into it.
    """

    def __init__(self, inner: httpcore.NetworkStream, deadline: float) -> None:
        self._inner = inner
        self._deadline = deadline

    def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
        return self._inner.read(max_bytes, _left(self._deadline, timeout, httpcore.ReadTimeout))

    def write(self, buffer: bytes, timeout: float | None = None) -> None:
        self._inner.write(buffer, _left(self._deadline, timeout, httpcore.WriteTimeout))

    def close(self) -> None:
        self._inner.close()

    def start_tls(
        self,
        ssl_context: ssl.SSLContext,
        server_hostname: str | None = None,
        timeout: float | None = None,
    ) -> httpcore.NetworkStream:
        # Python bounds a whole handshake by the socket's timeout.
        left = _left(self._deadline, timeout, httpcore.ConnectTimeout)
        return _DeadlineStream(
            self._inner.start_tls(ssl_context, server_hostname, left), self._deadline
        )

    def get_extra_info(self, info: str) -> Any:
        return self._inner.get_extra_info(info)


class _DeadlineBackend(httpcore.NetworkBackend):
    def __init__(self, inner: httpcore.NetworkBackend, deadline: float) -> None:
        self._inner = inner
        self._deadline = deadline

    def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable[Any] | None = None,
    ) -> httpcore.NetworkStream:
        left = _left(self._deadline, timeout, httpcore.ConnectTimeout)
        stream = self._inner.connect_tcp(host, port, left, local_address, socket_options)
        return _DeadlineStream(stream, self._deadline)

    def sleep(self, seconds: float) -> None:
        self._inner.sleep(seconds)


def _left(deadline: float, timeout: float | None, expired: type[Exception]) -> float:
    left = deadline - time.monotonic()
    if left <= 0:
        raise expired("the time limit was reached")
    return left if timeout is None else min(timeout, left)


def transport_with_deadline(deadline: float) -> httpx.HTTPTransport:
    """httpx's own transport, except that nothing it does on the network outlasts *deadline*.

    A step that would raises the ``httpx.TimeoutException`` of that step.
    """
    transport = httpx.HTTPTransport(trust_env=False)
    # httpx takes no network backend, so it goes into the pool before any connection exists.
    pool = transport._pool
    pool._network_backend = _DeadlineBackend(pool._network_backend, deadline)
    return transport


def get_from_checked_address(
    client: httpx.Client,
    url: httpx.URL,
    addresses: tuple[str, ...],
    *,
    headers: Mapping[str, str],
    params: Mapping[str, str] | None,
    timeout: float,
) -> httpx.Response:
    """A streamed GET to the first of *addresses* that accepts a connection.

    *addresses* come from :func:`checked_addresses` for *url*. The caller closes
    the response.
    """
    sent_headers = {**headers, "Host": url.netloc.decode("ascii")}
    extensions = {"sni_hostname": url.raw_host.decode("ascii")} if url.scheme == "https" else {}
    last_error: httpx.ConnectError | None = None
    for address in addresses:
        request = client.build_request(
            "GET",
            url.copy_with(host=address),
            params=params,
            headers=sent_headers,
            extensions=extensions,
            timeout=timeout,
        )
        try:
            return client.send(request, stream=True)
        except httpx.ConnectError as exc:
            last_error = exc
    assert last_error is not None  # addresses is never empty
    raise last_error
