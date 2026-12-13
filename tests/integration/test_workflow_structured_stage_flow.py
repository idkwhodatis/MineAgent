"""Restore the 031 control state, then run the provider bridge on current SQL.

The completed graph requires the 032a terminal checks and 032c provider tables.
Upgrade the 031 controls through 032f and 032g before admitting OE v2.
Restore the full graph before release, after notes and after rollback refusal. All restores use separate destinations.
"""

import os

import pytest
from test_backup_restore import drill_databases as drill_databases  # noqa: PLC0414
from workflow_structured_stage_fixture import (
    actual_environment,
    assert_restore,
    command,
    create_workflow,
    no_engine_child,
    run_bridge,
)

pytestmark = pytest.mark.postgres


@pytest.fixture
def note_restore_databases():
    """An independently owned empty destination, with normal fixture cleanup."""
    yield from drill_databases.__wrapped__()


@pytest.fixture
def keyset_restore_databases():
    """A third independent destination, never either historical restore DB."""
    yield from drill_databases.__wrapped__()


@pytest.fixture
def control_restore_databases():
    yield from drill_databases.__wrapped__()


def test_actual_final_rd_checkpoint_drives_one_oe_stage_and_exact031_restore(
    drill_databases,
    control_restore_databases,
    note_restore_databases,
    keyset_restore_databases,
    tmp_path,
    monkeypatch,
):
    if os.environ.get("MINEAGENT_WORKFLOW_STRUCTURED_FLOW_REQUIRED") != "1":
        pytest.fail("Explicit actual031 workflow/OE gate required", pytrace=False)
    import test_backup_restore as legacy

    from workers.research.workflow_tick import drive_one

    source = legacy._engine(drill_databases.source)
    try:
        legacy._upgrade(source, "031_workflow_structured_stage")
        storage = tmp_path / "workflow-oe-source"
        storage.mkdir(mode=0o700)
        settings = legacy._note_settings(source, storage)
        with actual_environment(source, settings, monkeypatch) as env:
            # Authenticated controls before admission create no child or model call.
            for action, state in (
                ("pause_after_stage", "paused"),
                ("cancel", "cancelled"),
            ):
                wid = create_workflow(env)
                changed = command(env.client, env.headers, wid, action)
                assert changed.status_code == 200, changed.text
                stale = command(env.client, env.headers, wid, "cancel", revision=1)
                assert stale.status_code == 409, stale.text
                result = drive_one(
                    env.factory,
                    env.settings,
                    owner_id=env.account.user.id,
                    workflow_id=wid,
                )
                assert result.state in {"paused", "control_pending_or_terminal"}
                current = env.client.get(
                    f"/api/v1/research-workflows/{wid}", headers=env.headers
                )
                assert current.json()["status"] == state
                no_engine_child(env.factory, wid)
            assert env.rd_calls == env.oe_calls == []
            from dataclasses import replace

            from normal_oe_note_flow import (
                assert_notes_restore,
                assert_unavailable_before032,
                create_released_notes,
            )
            from test_neutral_restore import _roundtrip

            assert_unavailable_before032(env)
            control_root = tmp_path / "control-roundtrip"
            control_root.mkdir(mode=0o700)
            manifest = _roundtrip(
                replace(control_restore_databases, source=drill_databases.source),
                control_root,
                source,
                env.settings.storage_root,
                control_root / "restored",
            )
            assert manifest["schema_revision"] == "031_workflow_structured_stage"
            from workflow_keyset_upgrade import (
                assert_keyset_upgrade,
                assert_protected_history_and_restore,
            )

            legacy._upgrade(source, "032_normal_oe_note_pins")
            legacy._upgrade(source, "032f_shared_validation_cost")
            assert_keyset_upgrade(source)
            legacy._upgrade(source, "032h_provider_row_checks")
            completed = run_bridge(env, source, tmp_path)
            assert_restore(drill_databases, tmp_path, source, env, completed)
            call_counts = (len(env.rd_calls), len(env.oe_calls))
            notes = create_released_notes(env, completed)
            note_root = tmp_path / "normal-note-roundtrip"
            note_root.mkdir(mode=0o700)
            assert_notes_restore(
                replace(note_restore_databases, source=drill_databases.source),
                note_root,
                source,
                env,
                completed,
                notes,
                expected_revision="032h_provider_row_checks",
            )
            assert (len(env.rd_calls), len(env.oe_calls)) == call_counts
            # The 032f reverse outbox guards remain installed at head.
            from oe_outbox_guard_native import assert_native_workflow_outbox_retained

            assert_native_workflow_outbox_retained(source, completed.oe_run_id)
            assert (len(env.rd_calls), len(env.oe_calls)) == call_counts

            assert (
                len(
                    {
                        drill_databases.restored,
                        control_restore_databases.restored,
                        note_restore_databases.restored,
                        keyset_restore_databases.restored,
                    }
                )
                == 4
            )
            keyset_root = tmp_path / "keyset-workflow-roundtrip"
            keyset_root.mkdir(mode=0o700)
            assert_protected_history_and_restore(
                replace(keyset_restore_databases, source=drill_databases.source),
                keyset_root,
                source,
                env,
                completed,
                notes,
            )
            assert (len(env.rd_calls), len(env.oe_calls)) == call_counts
    finally:
        source.dispose()
