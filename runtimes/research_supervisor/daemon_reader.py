"""Read-only Docker snapshots for RD and OE host peer observations."""

import http.client
import json
import re
import socket
import time

TOP_FIELDS = "pid,uid,ppid,pidns,comm"
MAX_PROCESSES = 64


class DaemonReadError(ValueError):
    """The observer must reject incomplete or malformed local daemon evidence."""


def _fail():
    raise DaemonReadError()


class _DeadlineSocket(socket.socket):
    """Also bound reads while HTTPResponse consumes headers or chunked data."""

    def _remaining(self):
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            _fail()
        self.settimeout(remaining)

    def recv_into(self, *args, **kwargs):
        self._remaining()
        return super().recv_into(*args, **kwargs)


class DaemonReader:
    """Only the two Docker Engine GETs needed by the host observer.

    The daemon supplies the same ps inventory as docker top. Do not accept
    arbitrary endpoints, caller-supplied ps arguments, redirects or proxies.
    """

    def __init__(self, deadline):
        self.deadline = deadline

    def _read(self, cid, *, top):
        if type(cid) is not str or not re.fullmatch("[a-f0-9]{64}", cid):
            _fail()
        action = f"top?ps_args=-eo%20{TOP_FIELDS}" if top else "json"
        request = (
            f"GET /v1.47/containers/{cid}/{action} HTTP/1.1\r\n"
            "Host: localhost\r\nConnection: close\r\n\r\n"
        ).encode("ascii")
        try:
            with _DeadlineSocket(socket.AF_UNIX, socket.SOCK_STREAM) as stream:
                stream.deadline = min(self.deadline, time.monotonic() + 10)
                stream._remaining()
                stream.connect("/var/run/docker.sock")
                stream._remaining()
                stream.sendall(request)
                with http.client.HTTPResponse(stream) as response:
                    response.begin()
                    if response.status != 200:
                        _fail()
                    raw = response.read(65537)
                    if len(raw) > 65536 or response.length not in (0, None):
                        _fail()
                value = json.loads(raw)
                stream._remaining()
                if type(value) is not dict:
                    _fail()
                return value
        except (OSError, http.client.HTTPException, ValueError, RecursionError):
            raise DaemonReadError() from None

    def _inspect(self, cid):
        return self._read(cid, top=False)

    def top(self, cid):
        data = self._read(cid, top=True)
        titles, rows = data.get("Titles"), data.get("Processes")
        if (
            titles != ["PID", "UID", "PPID", "PIDNS", "COMMAND"]
            or type(rows) is not list
            or not 1 <= len(rows) <= MAX_PROCESSES
        ):
            _fail()
        for row in rows:
            if (
                type(row) is not list
                or len(row) != 5
                or any(
                    type(field) is not str or re.fullmatch("[!-~]+", field) is None
                    for field in row
                )
            ):
                _fail()
        return b"".join(
            (" ".join(row) + "\n").encode("ascii") for row in [titles, *rows]
        )
