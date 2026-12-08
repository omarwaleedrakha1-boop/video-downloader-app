"""Network guard for the yt-dlp child process.

Loaded through sitecustomize.py inside the child interpreter, so every socket
yt-dlp opens passes through here: the submitted page, redirects, and the media
or CDN fetches that follow. A destination is allowed only if the address is
globally routable; private, loopback, link-local, CGNAT, reserved, multicast
and cloud metadata addresses are refused.

The check runs at resolution time and again at connect time, against the IP
actually being dialled, so a DNS answer that changes between the two (DNS
rebinding) does not get through.
"""

import ipaddress
import socket

# Addresses that are technically public-looking but must never be reachable.
BLOCKED_LITERALS = {
    "169.254.169.254",   # AWS/GCP/Azure/OpenStack metadata
    "169.254.170.2",     # ECS task metadata
    "100.100.100.200",   # Alibaba metadata
    "0.0.0.0",
    "::",
}

_ORIG_CONNECT = socket.socket.connect
_ORIG_CONNECT_EX = socket.socket.connect_ex
_ORIG_GETADDRINFO = socket.getaddrinfo


class BlockedDestination(OSError):
    pass


def address_allowed(value):
    try:
        ip = ipaddress.ip_address(str(value).split("%")[0])
    except ValueError:
        return False
    if ip.version == 6 and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    if str(ip) in BLOCKED_LITERALS:
        return False
    return ip.is_global


def _check_sockaddr(sockaddr):
    if not isinstance(sockaddr, tuple) or not sockaddr:
        return  # AF_UNIX paths and the like
    host = sockaddr[0]
    if not address_allowed(host):
        raise BlockedDestination(13, f"blocked non-public destination {host}")


def _connect(self, address):
    _check_sockaddr(address)
    return _ORIG_CONNECT(self, address)


def _connect_ex(self, address):
    _check_sockaddr(address)
    return _ORIG_CONNECT_EX(self, address)


def _getaddrinfo(host, port, family=0, type=0, proto=0, flags=0):
    infos = _ORIG_GETADDRINFO(host, port, family, type, proto, flags)
    allowed = [info for info in infos if address_allowed(info[4][0])]
    if not allowed:
        raise socket.gaierror(
            getattr(socket, "EAI_NONAME", -2),
            f"blocked non-public address for {host}")
    return allowed


socket.socket.connect = _connect
socket.socket.connect_ex = _connect_ex
socket.getaddrinfo = _getaddrinfo

GUARD_ACTIVE = True
