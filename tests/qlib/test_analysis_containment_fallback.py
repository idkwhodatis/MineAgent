"""Verify when the issuer uses the post-lease containment transaction."""

from contextlib import contextmanager, nullcontext
from types import SimpleNamespace
from uuid import uuid4

import pytest

from backend.app import factor_analysis_services
from packages.research_runtime.process_contracts import ProcessError
from workers.research import analysis_process as target


@pytest.mark.parametrize(
    "failure", [None, "current", "execute", "write", "commit", "abort"]
)
def test_post_lease_containment_runs_only_without_committed_stop(monkeypatch, failure):
    events = []
    fault = KeyboardInterrupt() if failure == "abort" else ProcessError("failed")

    def record(name):
        events.append(name)
        if name == failure or (failure == "abort" and name == "execute"):
            raise fault

    class Factory:
        def __init__(self):
            self.kw = {"bind": object()}

        @contextmanager
        def __call__(self):
            record("fallback_open")
            yield SimpleNamespace(commit=lambda: record("fallback_commit"))

    @contextmanager
    def neutral(_factory, _fence, *, resource_scope):
        yield object()
        if resource_scope == "processes":
            record("commit")

    class Supervisor:
        def __init__(self, *_):
            pass

        def verified_inventory(self, _):
            return object()

        def execute(self, _root, _authority, **_callbacks):
            record("execute")

    def write(_session, _fence, admission_id, *, storage_root, with_output):
        assert admission_id == saved.id and storage_root == "/retained" and with_output
        record("write")

    def contain(_session, admission_id, *, storage_root):
        assert admission_id == saved.id and storage_root == "/retained"
        record("fallback_write")

    def persist(_session, _fence, intent):
        nonlocal saved
        saved = intent.admission

    saved = None
    pins = SimpleNamespace(
        analysis_dependency_lock_sha256=target.ANALYSIS_LOCK_SHA256,
        qlib_image_id="sha256:" + "a" * 64,
        qlib_installed_parent_image_id="sha256:" + "b" * 64,
        snapshot_id=uuid4(),
        label_source_id=uuid4(),
    )
    fence = SimpleNamespace(
        owner_id=uuid4(), run_id=uuid4(), attempt_id=uuid4(), generation=1
    )
    value = SimpleNamespace(protocol=SimpleNamespace(sha256="c" * 64))
    for name, replacement in {
        "shared_lifecycle": lambda *_: nullcontext(),
        "native_storage_guard": lambda *_: nullcontext(),
        "neutral_transaction": neutral,
        "AnalysisSupervisor": Supervisor,
        "_authorize_submission": lambda *_: None,
        "write_input": lambda _: b"retained input",
        "reserve_budget": lambda *_a, **_kw: SimpleNamespace(id=uuid4()),
        "persist_analysis_intent": persist,
        "claim_analysis_launch": lambda *_: None,
        "_mint_analysis_authority": lambda *_: object(),
        "check_analysis_claim": lambda *_: record("current"),
        "record_analysis_stopped": write,
        "record_analysis_containment": contain,
    }.items():
        monkeypatch.setattr(target, name, replacement)
    monkeypatch.setattr(
        factor_analysis_services, "require_analysis_plan", lambda *_: pins
    )
    monkeypatch.setattr(
        factor_analysis_services, "resolve_direct_analysis_input", lambda *_: value
    )

    def execute():
        return target.execute_analysis_acceptance_unit(
            Factory(), fence, uuid4(), SimpleNamespace(storage_root="/retained")
        )

    normal = ["current", "execute", "write", "commit"]
    if failure is None:
        assert execute() == saved.id
        assert events == normal
    else:
        with pytest.raises(type(fault)) as caught:
            execute()
        assert caught.value is fault
        stopped_at = "execute" if failure == "abort" else failure
        assert events == normal[: normal.index(stopped_at) + 1] + [
            "fallback_open",
            "fallback_write",
            "fallback_commit",
        ]
