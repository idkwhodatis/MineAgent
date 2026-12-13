"""OE 600-second successor of the accepted RD container-bound kernel observation through the trusted local daemon.

Docker top's daemon-side ps supplies the real PID namespace inode when host
readlink is denied by ptrace checks. No namespace value is inferred from NSpid,
process names or controller claims. Caller must supply immutable host-owned unit
context. No launch, exec, shell, capability change, or authority issuance occurs.
Every read uses the fixed local Engine socket and a fresh connection. Retain
the ten-second per-request ceiling and reject late results.

Source: https://github.com/moby/moby/blob/master/daemon/top_unix.go
The accepted hostile-deadline no-reader proof uses this same fixed top inventory.
"""

import http.client
import json
import math
import re
import socket
import time
from dataclasses import dataclass
from pathlib import Path

from packages.research_runtime.process_contracts import ProcessError
from runtimes.rdagent_operational.peer import KernelIdentity

MAX_TOP_BYTES = 16384
MAX_PROCESSES = 64
TOP_FIELDS = "pid,uid,ppid,pidns,comm"


def _fail():
    raise ProcessError("oe_controller_daemon_identity")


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


class _DaemonReader:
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
            raise ProcessError("oe_controller_daemon_identity") from None

    def inspect(self, cid):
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


def parse_top(raw):
    """Strict daemon output only; names are bounded metadata, never authority."""
    if type(raw) is not bytes or not 1 <= len(raw) <= MAX_TOP_BYTES:
        _fail()
    try:
        text = raw.decode("ascii")
    except UnicodeError:
        _fail()
    lines = text.splitlines()
    if not 2 <= len(lines) <= MAX_PROCESSES + 1 or lines[0].split() != [
        "PID",
        "UID",
        "PPID",
        "PIDNS",
        "COMMAND",
    ]:
        _fail()
    result = {}
    for line in lines[1:]:
        fields = line.split()
        if len(fields) != 5 or any(
            re.fullmatch(r"[0-9]{1,20}", v) is None for v in fields[:4]
        ):
            _fail()
        pid, uid, ppid, namespace = map(int, fields[:4])
        if (
            pid <= 0
            or pid in result
            or namespace <= 0
            or ppid < 0
            or not 1 <= len(fields[4]) <= 64
            or any(ord(c) < 33 or ord(c) > 126 for c in fields[4])
        ):
            _fail()
        result[pid] = (uid, ppid, namespace)
    return result


def _read(pid, name, maximum):
    with (Path("/proc") / str(pid) / name).open("rb") as stream:
        raw = stream.read(maximum + 1)
    if not 1 <= len(raw) <= maximum:
        _fail()
    return raw.decode("utf-8", errors="strict")


def _host_snapshot(pid):
    text = _read(pid, "stat", 16384)
    if int(text.split(" (", 1)[0]) != pid:
        _fail()
    fields = text.rsplit(")", 1)[1].split()
    start, stat_ppid = int(fields[19]), int(fields[1])
    if fields[0] in {"Z", "X", "x"} or start <= 0:
        _fail()
    status = {}
    for line in _read(pid, "status", 65536).splitlines():
        key, value = line.split(":", 1)
        if key in status:
            _fail()
        status[key] = value.strip()
    if int(status["Pid"]) != pid or status["State"].split()[0] in {"Z", "X", "x"}:
        _fail()
    uids, gids = (
        tuple(map(int, status["Uid"].split())),
        tuple(map(int, status["Gid"].split())),
    )
    ppid = int(status["PPid"])
    if (
        ppid != stat_ppid
        or len(uids) != 4
        or len(gids) != 4
        or any(v < 0 for v in (*uids, *gids))
    ):
        _fail()
    group = _read(pid, "cgroup", 4096)
    if not group.strip():
        _fail()
    return (pid, start, group, ppid, uids, gids)


def _inspect(cli, container_id, image_id, leader_pid):
    doc = cli.inspect(container_id)
    if (
        type(doc) is not dict
        or doc.get("Id") != container_id
        or doc.get("Image") != image_id
        or type(doc.get("State")) is not dict
        or doc["State"].get("Running") is not True
        or doc["State"].get("Status") != "running"
        or type(doc["State"].get("Pid")) is not int
        or doc["State"]["Pid"] != leader_pid
    ):
        _fail()


def _observe(*, container_id, image_id, leader_pid, pid, deadline):
    """Read exact requested member plus leader, rejecting any known unit/PID drift.

    Context must come from independently verified host launch records, never RPC
    request fields. Caller still validates leader/root and direct child/65533,
    compares immutable prior identities and authenticates SO_PEERCRED each event.
    """
    if (
        type(container_id) is not str
        or re.fullmatch(r"[a-f0-9]{64}", container_id) is None
        or type(image_id) is not str
        or re.fullmatch(r"sha256:[a-f0-9]{64}", image_id) is None
        or type(pid) is not int
        or pid <= 0
        or type(leader_pid) is not int
        or leader_pid <= 0
        or type(deadline) not in (int, float)
        or not math.isfinite(deadline)
    ):
        _fail()

    def current():
        if not 0 < deadline - time.monotonic() <= 600:
            _fail()

    try:
        cli = _DaemonReader(deadline)
        current()
        _inspect(cli, container_id, image_id, leader_pid)
        current()
        targets = tuple(dict.fromkeys((leader_pid, pid)))
        before = {target: _host_snapshot(target) for target in targets}
        raw = cli.top(container_id)
        current()
        rows = parse_top(raw)
        after = {target: _host_snapshot(target) for target in targets}
        _inspect(cli, container_id, image_id, leader_pid)
        current()
        if before != after:
            _fail()
        for target, host in after.items():
            if target not in rows or rows[target][:2] != (host[4][1], host[3]):
                _fail()
        return {
            target: KernelIdentity(
                host_pid=target,
                start_ticks=host[1],
                cgroup=host[2],
                ppid=host[3],
                uids=host[4],
                gids=host[5],
                pid_namespace=f"pid:[{rows[target][2]}]",
            )
            for target, host in after.items()
        }
    except (OSError, ValueError, KeyError, TypeError, IndexError):
        _fail()


@dataclass(frozen=True)
class DaemonMemberObservation:
    """One full observed triple, never an execution or socket authority."""

    leader: KernelIdentity
    controller: KernelIdentity
    worker: KernelIdentity

    def __post_init__(self):
        members = (self.leader, self.controller, self.worker)
        if (
            any(type(member) is not KernelIdentity for member in members)
            or len({member.host_pid for member in members}) != 3
        ):
            _fail()


def _observe_members(
    *, container_id, image_id, leader_pid, controller_pid, worker_pid, deadline
):
    """Two fresh complete snapshots of one persisted leader/controller/worker.

    Share only the surrounding container inspections, never a result between
    calls. Each top inventory is bracketed by all three host snapshots. Reverse
    after-order rechecks the controller and leader after reading the worker.
    Both daemon namespace observations and every host identity must agree.
    """
    if (
        type(container_id) is not str
        or re.fullmatch(r"[a-f0-9]{64}", container_id) is None
        or type(image_id) is not str
        or re.fullmatch(r"sha256:[a-f0-9]{64}", image_id) is None
        or any(
            type(pid) is not int or pid <= 0
            for pid in (leader_pid, controller_pid, worker_pid)
        )
        or len({leader_pid, controller_pid, worker_pid}) != 3
        or type(deadline) not in (int, float)
        or not math.isfinite(deadline)
    ):
        _fail()

    def current():
        if not 0 < deadline - time.monotonic() <= 600:
            _fail()

    targets = (leader_pid, controller_pid, worker_pid)
    try:
        cli = _DaemonReader(deadline)
        current()
        _inspect(cli, container_id, image_id, leader_pid)
        current()
        snapshots = []
        for _ in range(2):
            before = {target: _host_snapshot(target) for target in targets}
            current()
            raw = cli.top(container_id)
            current()
            rows = parse_top(raw)
            after = {target: _host_snapshot(target) for target in reversed(targets)}
            current()
            if before != after:
                _fail()
            for target, host in after.items():
                if target not in rows or rows[target][:2] != (host[4][1], host[3]):
                    _fail()
            snapshots.append(
                DaemonMemberObservation(
                    *(
                        KernelIdentity(
                            host_pid=target,
                            start_ticks=after[target][1],
                            cgroup=after[target][2],
                            ppid=after[target][3],
                            uids=after[target][4],
                            gids=after[target][5],
                            pid_namespace=f"pid:[{rows[target][2]}]",
                        )
                        for target in targets
                    )
                )
            )
        _inspect(cli, container_id, image_id, leader_pid)
        current()
        if snapshots[0] != snapshots[1]:
            _fail()
        return snapshots[1]
    except (OSError, ValueError, KeyError, TypeError, IndexError):
        _fail()


@dataclass(frozen=True)
class DaemonIdentityContext:
    """Immutable host context, not serializable peer/execution authority."""

    container_id: str
    image_id: str
    leader_pid: int
    deadline: float

    def __post_init__(self):
        if (
            type(self.container_id) is not str
            or re.fullmatch(r"[a-f0-9]{64}", self.container_id) is None
            or type(self.image_id) is not str
            or re.fullmatch(r"sha256:[a-f0-9]{64}", self.image_id) is None
            or type(self.leader_pid) is not int
            or self.leader_pid <= 0
            or type(self.deadline) not in (int, float)
            or not math.isfinite(self.deadline)
            or self.deadline <= 0
        ):
            _fail()

    def observe_pair(self, controller_pid=None):
        target = self.leader_pid if controller_pid is None else controller_pid
        values = _observe(
            container_id=self.container_id,
            image_id=self.image_id,
            leader_pid=self.leader_pid,
            pid=target,
            deadline=self.deadline,
        )
        return values[self.leader_pid], None if controller_pid is None else values[
            target
        ]

    def observe_members(self, controller_pid, worker_pid) -> DaemonMemberObservation:
        return _observe_members(
            container_id=self.container_id,
            image_id=self.image_id,
            leader_pid=self.leader_pid,
            controller_pid=controller_pid,
            worker_pid=worker_pid,
            deadline=self.deadline,
        )

    def observe(self, pid):
        values = _observe(
            container_id=self.container_id,
            image_id=self.image_id,
            leader_pid=self.leader_pid,
            pid=pid,
            deadline=self.deadline,
        )
        return values[pid]


def observe_identity(*, container_id, image_id, leader_pid, pid, deadline):
    return DaemonIdentityContext(container_id, image_id, leader_pid, deadline).observe(
        pid
    )


# Same exact concrete type; descriptive batch-observer spelling is not authority.
DockerKernelObserver = DaemonIdentityContext
