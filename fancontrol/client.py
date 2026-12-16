# SPDX-License-Identifier: PolyForm-Shield-1.0.0
# Copyright (c) 2026 James
"""Talks to the background service over its local socket."""
from __future__ import annotations

import json
import socket

from .daemon import DEFAULT_SOCKET


class ServiceUnavailable(Exception):
    pass


class Client:
    def __init__(self, path: str = DEFAULT_SOCKET, timeout: float = 2.0):
        self.path = path
        self.timeout = timeout
        self._sock = None
        self._buf = b""

    def _connect(self):
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(self.timeout)
        try:
            s.connect(self.path)
        except PermissionError:
            s.close()
            raise ServiceUnavailable(
                "No permission to talk to the fan service. Your user needs to be in the wheel group.")
        except OSError:
            s.close()
            raise ServiceUnavailable("The fan service isn't running.")
        self._sock, self._buf = s, b""

    def request(self, cmd: str, **kw) -> dict:
        for attempt in (1, 2):      # reconnect once if the service restarted
            try:
                if self._sock is None:
                    self._connect()
                self._sock.sendall((json.dumps({"cmd": cmd, **kw}) + "\n").encode())
                while b"\n" not in self._buf:
                    chunk = self._sock.recv(1 << 20)
                    if not chunk:
                        raise ConnectionError("closed")
                    self._buf += chunk
                line, self._buf = self._buf.split(b"\n", 1)
                return json.loads(line)
            except ServiceUnavailable:
                raise
            except (OSError, ConnectionError, ValueError):
                self.close()
                if attempt == 2:
                    raise ServiceUnavailable("Lost connection to the fan service.")
        raise ServiceUnavailable("Lost connection to the fan service.")

    def close(self):
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
        self._sock = None
