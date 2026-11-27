"""The hard safety guard of the War Room range.

Every target an attack or a firewall rule may touch passes through `check_target` BEFORE any command is
built. It must be a single host address inside RANGE_SUBNET, the --internal Docker network the range runs
on (no gateway, so nothing on it can reach the host, the LAN or the internet). Anything else - the host,
an external IP, a hostname, a CIDR, the network or broadcast address - is refused with RangeGuardError.
Commands are only ever run inside containers whose names start with CONTAINER_PREFIX.
"""
from __future__ import annotations

import ipaddress

RANGE_SUBNET = ipaddress.ip_network("10.89.0.0/24")
CONTAINER_PREFIX = "wr-"


class RangeGuardError(ValueError):
    """A target outside the range: the action is refused and nothing is run."""


def check_target(value: str) -> str:
    """Return `value` if it is one host address inside the range subnet, else raise RangeGuardError."""
    try:
        ip = ipaddress.ip_address(str(value).strip())
    except ValueError:
        raise RangeGuardError(f"refused: {value!r} is not a single IP address (hostnames and ranges are not allowed)")
    if ip not in RANGE_SUBNET:
        raise RangeGuardError(f"refused: {ip} is outside the range subnet {RANGE_SUBNET}; "
                              "the War Room only attacks or blocks hosts inside the isolated Docker range")
    if ip in (RANGE_SUBNET.network_address, RANGE_SUBNET.broadcast_address):
        raise RangeGuardError(f"refused: {ip} is the range's network or broadcast address")
    return str(ip)


def check_container(name: str) -> str:
    if not isinstance(name, str) or not name.startswith(CONTAINER_PREFIX) or not name[len(CONTAINER_PREFIX):].replace("-", "").isalnum():
        raise RangeGuardError(f"refused: {name!r} is not a War Room range container")
    return name
