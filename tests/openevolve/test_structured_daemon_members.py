"""Batch observer adversarial doubles; actual Docker proof remains a separate gate."""

import io
import json
from unittest.mock import MagicMock, Mock

import pytest

from packages.research_runtime.process_contracts import ProcessError
from runtimes.openevolve_operational import daemon_identity as module
from runtimes.research_supervisor import daemon_reader
from tests.openevolve import test_operational_daemon_identity as predecessor


@pytest.fixture
def daemon(monkeypatch):
    stream = MagicMock()
    stream.__enter__.return_value = stream
    monkeypatch.setattr(daemon_reader.socket, "AF_UNIX", 1, raising=False)
    monkeypatch.setattr(daemon_reader, "_DeadlineSocket", lambda *_: stream)

    def respond(value, status=200):
        body = json.dumps(value).encode()
        stream.makefile.return_value = io.BytesIO(
            f"HTTP/1.1 {status} response\r\nContent-Length: {len(body)}\r\n\r\n".encode()
            + body
        )

    return module.DaemonReader(module.time.monotonic() + 60), stream, respond


def test_fresh_fixed_local_inspect_and_top_reads(daemon):
    reader, stream, respond = daemon
    cid = "d" * 64
    respond({"Id": cid})
    assert reader._inspect(cid) == {"Id": cid}
    header, *rows = predecessor.RAW.decode().splitlines()
    respond({"Titles": header.split(), "Processes": [r.split() for r in rows]})
    assert reader.top(cid) == predecessor.RAW
    assert stream.connect.call_count == 2
    assert all(
        c.args == ("/var/run/docker.sock",) for c in stream.connect.call_args_list
    )
    requests = [c.args[0].split(b"\r\n")[0] for c in stream.sendall.call_args_list]
    assert requests == [
        f"GET /v1.47/containers/{cid}/json HTTP/1.1".encode(),
        f"GET /v1.47/containers/{cid}/top?ps_args=-eo%20pid,uid,ppid,pidns,comm HTTP/1.1".encode(),
    ]


@pytest.mark.parametrize(
    "status,value",
    [
        (302, {}),
        (200, {"data": "a" * 65536}),
        (200, []),
        (200, {"Titles": "PID UID PPID PIDNS COMMAND", "Processes": []}),
        (
            200,
            {
                "Titles": ["PID", "UID", "PPID", "PIDNS", "COMMAND"],
                "Processes": [["1", "0", "0", "1", "a\n2 0 0 2 b"]],
            },
        ),
    ],
)
def test_daemon_reader_rejects_invalid_responses(daemon, status, value):
    reader, stream, respond = daemon
    respond(value, status)
    with pytest.raises(daemon_reader.DaemonReadError):
        reader.top("d" * 64)
    assert stream.connect.call_count == 1


@pytest.fixture
def batch(monkeypatch):
    observer = predecessor.observer.__wrapped__(monkeypatch)
    observer.hosts[102] = (102, 502, "0::/unit\n", 101, (65533,) * 4, (65533,) * 4)
    raw = observer.cli.top.return_value + b"102 65533 101 4026532777 python\n"
    observer.cli.top.return_value = raw
    observer.raw = raw
    return observer


def test_two_complete_snapshots_share_only_outer_inspects(batch):
    observed = batch.value.observe_members(101, 102)
    assert type(observed) is module.DaemonMemberObservation
    identities = (observed.leader, observed.controller, observed.worker)
    assert tuple(i.host_pid for i in identities) == (100, 101, 102)
    assert tuple(i.start_ticks for i in identities) == (500, 501, 502)
    assert {i.pid_namespace for i in identities} == {"pid:[4026532777]"}
    assert batch.cli._inspect.call_count == batch.cli.top.call_count == 2
    assert [call.args[0] for call in batch.host.call_args_list] == [
        100,
        101,
        102,
        102,
        101,
        100,
    ] * 2
    for call in batch.cli.top.call_args_list:
        assert call.args == ("d" * 64,)
    batch.value.observe_members(101, 102)
    assert batch.cli.top.call_count == 4  # Never reuse a prior call.


@pytest.mark.parametrize("target", [100, 101, 102])
@pytest.mark.parametrize(
    "field,value", [(1, 999), (2, "0::/foreign"), (3, 99), (4, (1,) * 4), (5, (1,) * 4)]
)
def test_host_drift_for_each_identity_inside_snapshot(batch, target, field, value):
    count = 0

    def host(pid):
        nonlocal count
        count += 1
        old = batch.hosts[pid]
        if count > 3 and pid == target:
            changed = list(old)
            changed[field] = value
            return tuple(changed)
        return old

    batch.host.side_effect = host
    with pytest.raises(ProcessError):
        batch.value.observe_members(101, 102)


def test_controller_drift_during_worker_snapshot_is_rechecked_after_worker(batch):
    count = 0

    def host(pid):
        nonlocal count
        count += 1
        old = batch.hosts[pid]
        if count == 4:
            assert pid == 102
            c = batch.hosts[101]
            batch.hosts[101] = (c[0], 999, *c[2:])
        return old

    batch.host.side_effect = host
    with pytest.raises(ProcessError):
        batch.value.observe_members(101, 102)


@pytest.mark.parametrize("target", [100, 101, 102])
def test_pid_reuse_between_complete_snapshots_rejected(batch, target):
    count = 0

    def host(pid):
        nonlocal count
        count += 1
        old = batch.hosts[pid]
        return (old[0], 999, *old[2:]) if count > 6 and pid == target else old

    batch.host.side_effect = host
    with pytest.raises(ProcessError):
        batch.value.observe_members(101, 102)


@pytest.mark.parametrize("target", [b"100", b"101", b"102"])
def test_namespace_drift_between_daemon_snapshots_rejected(batch, target):
    lines = batch.raw.splitlines()
    changed = (
        b"\n".join(
            line.replace(b"4026532777", b"4026532999")
            if line.startswith(target + b" ")
            else line
            for line in lines
        )
        + b"\n"
    )
    batch.cli.top.side_effect = [batch.raw, changed]
    with pytest.raises(ProcessError):
        batch.value.observe_members(101, 102)


@pytest.mark.parametrize(
    "change", ["missing", "foreign", "duplicate", "uid", "parent", "malformed"]
)
def test_top_inventory_cannot_substitute_for_exact_members(batch, change):
    row = b"102 65533 101 4026532777 python\n"
    replacement = {
        "missing": b"",
        "foreign": row.replace(b"102", b"103"),
        "duplicate": row + row,
        "uid": row.replace(b"65533", b"0"),
        "parent": row.replace(b" 101 ", b" 100 "),
        "malformed": row.replace(b"4026532777", b"0"),
    }[change]
    batch.cli.top.return_value = batch.raw.replace(row, replacement)
    with pytest.raises(ProcessError):
        batch.value.observe_members(101, 102)


@pytest.mark.parametrize(
    "field,value",
    [
        ("Id", "e" * 64),
        ("Image", "sha256:" + "e" * 64),
        ("Pid", 999),
        ("Running", False),
        ("Status", "restarting"),
    ],
)
@pytest.mark.parametrize("when", ["before", "after"])
def test_unit_drift_rejected_at_either_inspect(batch, field, value, when):
    bad = {**batch.document, "State": dict(batch.document["State"])}
    if field in ("Id", "Image"):
        bad[field] = value
    else:
        bad["State"][field] = value
    batch.cli._inspect.side_effect = (
        [bad, batch.document] if when == "before" else [batch.document, bad]
    )
    with pytest.raises(ProcessError):
        batch.value.observe_members(101, 102)


@pytest.mark.parametrize("late_at", range(1, 10))
def test_original_deadline_checked_throughout_batch(batch, monkeypatch, late_at):
    monkeypatch.setattr(
        module.time, "monotonic", Mock(side_effect=[10.0] * (late_at - 1) + [61.0] * 12)
    )
    with pytest.raises(ProcessError):
        batch.value.observe_members(101, 102)


@pytest.mark.parametrize(
    "controller,worker",
    [
        (100, 102),
        (101, 100),
        (101, 101),
        (True, 102),
        (101, False),
        (101, 0),
        (None, 102),
        (101, "102"),
    ],
)
def test_invalid_member_inventory_fails_before_io(batch, controller, worker):
    with pytest.raises(ProcessError):
        batch.value.observe_members(controller, worker)
    batch.cli._inspect.assert_not_called()
    batch.cli.top.assert_not_called()
