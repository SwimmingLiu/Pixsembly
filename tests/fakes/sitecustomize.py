"""Deny non-loopback INET sockets in full-case Python subprocesses."""
from __future__ import annotations

import ipaddress
import socket


_connect = socket.socket.connect


def _allowed(address: object) -> bool:
    if not isinstance(address, tuple) or not address:
        return True
    host = str(address[0])
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def connect(self: socket.socket, address: object):
    if self.family in (socket.AF_INET, socket.AF_INET6) and not _allowed(address):
        raise OSError("external sockets denied by Pixsembly case")
    return _connect(self, address)


socket.socket.connect = connect
