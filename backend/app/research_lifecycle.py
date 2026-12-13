"""Control-plane adapter for pure immutable run identity checks."""

from packages.research_runtime.identity import RunIdentityError, require_legacy_identity


def require_legacy_run(run) -> str | None:
    try:
        return require_legacy_identity(run)
    except RunIdentityError:
        # Lazy import keeps services -> lifecycle -> pure contracts acyclic.
        from backend.app.services import DomainError

        raise DomainError(
            "unsupported_run_identity",
            "Run purpose, engine or immutable configuration is unsupported",
            409,
        ) from None


# Neutral helpers never own commit/rollback. This boundary is deliberately
# separate from legacy factor publication, whose entry rollback would erase a
# durable reservation and whose internal commit would release execution fences.
import hashlib
from contextlib import contextmanager
from contextvars import ContextVar

from sqlalchemy import event, select, text

from packages.research_runtime.fences import AttemptFence
from packages.research_runtime.resource_scopes import (
    SCOPES,
    advisory_lock_plan,
    scope_supplies,
)

_neutral_scope = ContextVar("mineagent_neutral_transaction", default=None)
_NEUTRAL_KEY = "mineagent_neutral_transaction"
_RESOURCE_SCOPES = SCOPES


def _neutral_error(code="neutral_transaction_lost"):
    from backend.app.services import DomainError

    return DomainError(code, "Neutral execution authority is unavailable", 409)


def _try_neutral_lock(session, scope):
    key = int.from_bytes(
        hashlib.sha256(scope.encode()).digest()[:8], "big", signed=True
    )
    if (
        session.scalar(text("SELECT pg_try_advisory_xact_lock(:key)"), {"key": key})
        is not True
    ):
        raise _neutral_error("neutral_busy")


def _terminal_fence_matches(run, attempt, terminal):
    """Exact producer-sealed final state, not authority to perform further work."""
    families = {
        "structured_succeeded": ("factor_strategy", "structured", "succeeded", None),
        "oe_structured_succeeded": ("strategy_search", "openevolve", "succeeded", None),
        "oe_initial_succeeded": ("strategy_search", "openevolve", "succeeded", 124),
        "rd_controller_succeeded": ("factor_research", "rdagent", "succeeded", 124),
        "rd_controller_failed": ("factor_research", "rdagent", "failed", "measured"),
    }
    if type(terminal) is not tuple or len(terminal) not in (4, 5):
        return False
    expected = families.get(terminal[0]) if type(terminal[0]) is str else None
    if expected is None:
        return False
    purpose, engine, status, exit_code = expected
    # Same engine family does not make initial and structured provider profiles
    # interchangeable. Normal identity validation still runs below this seal.
    schemas = {
        "oe_initial_succeeded": {"mineagent.strategy-search.v1"},
        "oe_structured_succeeded": {
            "mineagent.oe-structured-provider-run.v1",
            "mineagent.oe-structured-provider-run.v2",
        },
    }
    if terminal[0] in schemas and (
        type(run.config) is not dict
        or run.config.get("schema_version") not in schemas[terminal[0]]
    ):
        return False
    measured = attempt.exit_code
    if exit_code == "measured":
        if measured is not None and (
            type(measured) is not int or not 0 <= measured <= 255
        ):
            return False
        if attempt.error != "rd_controller_execution_failed":
            return False
    elif measured != exit_code or (measured is not None and type(measured) is not int):
        return False
    short = terminal[0] in {"structured_succeeded", "oe_structured_succeeded"}
    snapshot = (terminal[0], run.id, attempt.id, attempt.finished_at)
    if not short:
        snapshot += (measured,)
    return (
        terminal == snapshot
        and (run.purpose, run.engine) == (purpose, engine)
        and run.status == attempt.status == status
        and attempt.finished_at is not None
        and attempt.sandbox_stopped is True
    )


def _check_neutral_fence(
    run, attempt, fence, *, workflow=False, terminal=None, session=None
):
    from backend.app.models import utcnow

    if (
        run is None
        or attempt is None
        or run.owner_id != fence.owner_id
        or run.id != fence.run_id
        or run.active_attempt_id != fence.attempt_id
        or run.generation != fence.generation
        or attempt.run_id != fence.run_id
        or attempt.id != fence.attempt_id
        or attempt.generation != fence.generation
        or attempt.lease_token != fence.lease_token
        or attempt.lease_expires_at <= utcnow()
        or (
            terminal is None
            and (
                run.status not in {"preparing", "running", "finalizing"}
                or attempt.status not in {"preparing", "running", "finalizing"}
                or attempt.finished_at is not None
            )
        )
        or (
            terminal is not None and not _terminal_fence_matches(run, attempt, terminal)
        )
    ):
        raise _neutral_error("attempt_fenced")
    # Revision018 permits exact RD persistence, never dispatcher/launcher entry.
    # Legacy public services still call require_legacy_run directly.
    if (run.purpose, run.engine) == ("factor_research", "rdagent"):
        from packages.rdagent_adapter.persisted_identity import require_source_identity

        try:
            if workflow:
                from packages.rdagent_adapter.workflow_identity import (
                    require_workflow_source_identity,
                )

                require_workflow_source_identity(run)
            else:
                require_source_identity(run)
        except ValueError:
            raise _neutral_error("unsupported_run_identity") from None
    elif (run.purpose, run.engine) == ("strategy_search", "openevolve"):
        from packages.openevolve_adapter.persisted_identity import (
            require_search_identity,
        )

        try:
            if isinstance(run.config, dict) and run.config.get("schema_version") in {
                "mineagent.oe-structured-provider-run.v1",
                "mineagent.oe-structured-provider-run.v2",
            }:
                from backend.app.oe_structured_identity import (
                    decode_spec,
                    require_run_identity,
                )

                if (
                    session is not None
                    and run.config["schema_version"]
                    == "mineagent.oe-structured-provider-run.v2"
                ):
                    # decode_spec validates the run identity before the attachment.
                    decode_spec(session, run)
                else:
                    require_run_identity(run)
            else:
                require_search_identity(run)
        except ValueError:
            raise _neutral_error("unsupported_run_identity") from None
    elif (run.purpose, run.engine) == ("factor_strategy", "structured"):
        from backend.app.structured_factor_services import require_structured_identity

        require_structured_identity(run)
    else:
        require_legacy_run(run)


def require_neutral_transaction(
    session, fence: AttemptFence, *, resource_scope=None, _terminal_commit=False
):
    """Require the same active, locked transaction; never reconnect lost authority."""
    state = session.info.get(_NEUTRAL_KEY)
    if (
        type(fence) is not AttemptFence
        or state is None
        or _neutral_scope.get() is not state
        or state["fence"] != fence
        or (
            resource_scope is not None
            and not scope_supplies(state["resource_scope"], resource_scope)
        )
        or session.get_transaction() is not state["transaction"]
        or not state["transaction"].is_active
        or not session.is_active
        or state["connection"].closed
        or state["connection"].invalidated
        or (state.get("terminal") is not None and not _terminal_commit)
    ):
        raise _neutral_error()
    _check_neutral_fence(
        state["run"],
        state["attempt"],
        fence,
        workflow=state.get("workflow", False),
        terminal=state.get("terminal"),
        session=session,
    )
    return state["run"], state["attempt"]


def finish_oe_structured_transaction(session, fence, epoch_id, settings):
    """Closed normal027 terminal transition, never a generic caller stop flag.

    The fixed validator freshly checks durable positive completion, full physical
    graph and charges while caller retains the native storage guard. The marker
    permits ONLY this exact terminal row state through the existing commit veto;
    fence, lease, scope, identity and transaction checks remain active.
    """
    run, attempt = require_neutral_transaction(
        session, fence, resource_scope="factor_numeric"
    )
    if session.scalars(text("SELECT version_num FROM alembic_version")).all() not in (
        ["028_oe_structured_search"],
        ["029_research_workflow"],
        ["030_declared_upload_basket"],
        ["031_workflow_structured_stage"],
        ["032_normal_oe_note_pins"],
        ["032a_rd_terminal_results"],
        ["032b_oe_append_run_state"],
        ["032c_oe_provider_table_checks"],
        ["032d_rd_validation_cost"],
        ["032e_rd_workflow_cost"],
        ["032f_shared_validation_cost"],
        ["032g_schema_keyset_cost"],
        ["032h_provider_row_checks"],
    ):
        raise _neutral_error("unsupported_run_identity")
    from backend.app.models import utcnow
    from workers.research.oe_structured_finish import _validate_current_success

    final_id = _validate_current_success(session, fence, epoch_id, settings)
    require_neutral_transaction(session, fence, resource_scope="factor_numeric")
    if session.info[_NEUTRAL_KEY].get("terminal") is not None:
        raise _neutral_error()
    finished_at = utcnow()
    run.status = attempt.status = "succeeded"
    attempt.sandbox_stopped = True
    attempt.finished_at = finished_at
    attempt.exit_code = None
    session.info[_NEUTRAL_KEY]["terminal"] = (
        "oe_structured_succeeded",
        run.id,
        attempt.id,
        finished_at,
    )
    require_neutral_transaction(
        session, fence, resource_scope="factor_numeric", _terminal_commit=True
    )
    return final_id


@contextmanager
def _local_rd_admission(factory, fence):
    """Keep a queued RD heartbeat out of its own fenced transaction.

    Wait before acquiring any DB resource. External contenders still get
    exactly one NOWAIT attempt, and no handler or commit is ever replayed.
    """
    binding = getattr(factory, "_rd_lease_admission", None)
    if binding is None:
        yield
        return
    expected, lock = binding
    if fence != expected:
        raise _neutral_error("attempt_fenced")
    if not lock.acquire(timeout=2):
        raise _neutral_error("neutral_busy")
    try:
        yield
    finally:
        lock.release()


@contextmanager
def _neutral_transaction_once(factory, fence: AttemptFence, *, resource_scope="none"):
    """Own one short fenced transaction, never a transport/container lifetime.

    Session's global maintenance admission occurs before the first SQL. Existing
    owner submission locks precede Run/Attempt locks, avoiding resume inversion.
    Physical quota locks are declared up front, never acquired by nested helpers.
    A supervisor must also retain shared_lifecycle around external I/O and stop.
    """
    from sqlalchemy.orm import sessionmaker

    from backend.app.models import ExecutionAttempt, ResearchRun

    if (
        type(fence) is not AttemptFence
        or type(resource_scope) is not str
        or resource_scope not in _RESOURCE_SCOPES
    ):
        raise _neutral_error("neutral_contract_invalid")
    if _neutral_scope.get() is not None:
        raise _neutral_error("neutral_transaction_nested")
    # Never accept a caller-owned Session disguised as a factory: closing that
    # session on rejection would silently roll back unrelated pending work.
    if not isinstance(factory, sessionmaker):
        raise _neutral_error("neutral_factory_required")
    with _local_rd_admission(factory, fence), factory() as session:
        if session.in_transaction():
            raise _neutral_error("neutral_transaction_nested")
        with session.begin() as transaction:
            for lock_scope in advisory_lock_plan(fence.owner_id, resource_scope):
                _try_neutral_lock(session, lock_scope)
            run = session.scalar(
                select(ResearchRun)
                .where(
                    ResearchRun.id == fence.run_id,
                    ResearchRun.owner_id == fence.owner_id,
                )
                .with_for_update()
            )
            attempt = session.scalar(
                select(ExecutionAttempt)
                .where(
                    ExecutionAttempt.id == fence.attempt_id,
                    ExecutionAttempt.run_id == fence.run_id,
                )
                .with_for_update()
            )
            workflow = (
                run is not None
                and type(run.config) is dict
                and run.config.get("schema_version") == "mineagent.factor-research.v3"
            )
            if workflow:
                from backend.app.rdagent_workflow_capability import (
                    require_workflow_revision,
                )

                require_workflow_revision(session)
            _check_neutral_fence(
                run, attempt, fence, workflow=workflow, session=session
            )
            state = {
                "workflow": workflow,
                "fence": fence,
                "run": run,
                "attempt": attempt,
                "transaction": transaction,
                "connection": session.connection(),
                "allow_commit": False,
                "resource_scope": resource_scope,
            }
            session.info[_NEUTRAL_KEY] = state
            token = _neutral_scope.set(state)

            def before_commit(_session):
                if not state["allow_commit"]:
                    raise _neutral_error("neutral_helper_commit_forbidden")
                require_neutral_transaction(session, fence, _terminal_commit=True)

            event.listen(session, "before_commit", before_commit)
            try:
                yield session
                require_neutral_transaction(session, fence, _terminal_commit=True)
                session.flush()
                require_neutral_transaction(session, fence, _terminal_commit=True)
                state["allow_commit"] = True
                # Commit while the authority context and veto remain installed.
                transaction.commit()
            finally:
                event.remove(session, "before_commit", before_commit)
                session.info.pop(_NEUTRAL_KEY, None)
                _neutral_scope.reset(token)


@contextmanager
def neutral_transaction(factory, fence: AttemptFence, *, resource_scope="none"):
    # Default callers retain exactly one NOWAIT attempt. Only the initial OE
    # socket handler opts into this thread/fence-bound acquisition window.
    import time
    from contextlib import ExitStack

    from backend.app.openevolve_lock_admission import (
        acquisition_deadline,
        current_window,
    )
    from backend.app.services import DomainError

    deadline = acquisition_deadline(fence)
    if deadline is None:
        with _neutral_transaction_once(
            factory, fence, resource_scope=resource_scope
        ) as session:
            yield session
        return
    while True:
        current_window(fence)
        if time.monotonic() >= deadline:
            raise _neutral_error("neutral_busy")
        stack = ExitStack()
        try:
            session = stack.enter_context(
                _neutral_transaction_once(factory, fence, resource_scope=resource_scope)
            )
        except DomainError as exc:
            # __enter__ failed: the original generator has already unwound
            # Session/begin and released every lock. Never catch a body/commit
            # exception, and never replay any dispatched helper side effect.
            stack.close()
            if exc.code != "neutral_busy":
                raise
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise
            time.sleep(min(0.05, remaining))
            continue
        with stack:
            if time.monotonic() >= deadline:
                raise _neutral_error("neutral_busy")
            yield session
        return
