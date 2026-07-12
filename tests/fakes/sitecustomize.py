"""Deny non-loopback INET sockets in full-case Python subprocesses."""
from __future__ import annotations

import ipaddress
import socket


_connect = socket.socket.connect
_connect_ex = socket.socket.connect_ex
_create_connection = socket.create_connection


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


def connect_ex(self: socket.socket, address: object):
    if self.family in (socket.AF_INET, socket.AF_INET6) and not _allowed(address):
        raise OSError("external sockets denied by Pixsembly case")
    return _connect_ex(self, address)


def create_connection(address: object, *args, **kwargs):
    if not _allowed(address): raise OSError("external sockets denied by Pixsembly case")
    return _create_connection(address, *args, **kwargs)


socket.socket.connect_ex = connect_ex
socket.create_connection = create_connection
