"""v11 shape is distinct; full physical dispatcher is deliberately not active."""

import copy
from uuid import uuid4

import pytest

from backend.app import research_backup as backup


def closure(schema=backup.SCHEMA_V13, config="mineagent.oe-structured-provider-run.v1"):
    run = {
        "id": str(uuid4()),
        "owner_id": str(uuid4()),
        "generation": 1,
        "purpose": "strategy_search",
        "engine": "openevolve",
        "status": "failed",
    }
    if schema in (backup.SCHEMA_V13, backup.SCHEMA_V16):
        run["config_schema_version"] = config
    return {
        "schema_version": schema,
        "tables": {name: [] for name in backup.FIELDS},
        "external_bindings": {"runs": [run], "attempts": []},
    }


def test_normal_and_old_oe_are_distinguished_by_actual_v11_field():
    old = "mineagent.openevolve-context.v1"
    structured = "mineagent.oe-structured-context.v1"
    for version, schema, expected in (
        (backup.SCHEMA_V13, "mineagent.strategy-search.v1", old),
        (backup.SCHEMA_V13, "mineagent.oe-structured-provider-run.v1", structured),
        (backup.SCHEMA_V16, "mineagent.oe-structured-provider-run.v2", structured),
    ):
        value = closure(version, schema)
        run = value["external_bindings"]["runs"][0]
        identity = {"owner_id": run["owner_id"], "run_id": run["id"], "generation": 1}
        timestamp = "2026-12-01T00:00:00Z"
        attempt = dict(
            **identity,
            id=str(uuid4()),
            status="failed",
            sandbox_stopped=True,
            finished_at=timestamp,
        )
        value["external_bindings"]["attempts"].append(attempt)
        context = {"schema_version": expected}
        value["tables"]["research_operation_contexts"].append(
            dict(
                **identity,
                id=str(uuid4()),
                attempt_id=attempt["id"],
                created_at=timestamp,
                context=context,
                context_sha256="a" * 64,
            )
        )
        indexed = backup._indexes(value, 100)
        assert next(iter(indexed["runs"].values()))["config_schema_version"] == schema
        context["schema_version"] = old if expected == structured else structured
        with pytest.raises(ValueError, match="Run/context protocol mismatch"):
            backup._indexes(value, 100)


@pytest.mark.parametrize("value", [None, "", True, "mineagent.unknown-future.v12"])
def test_unknown_or_missing_oe_discriminator_is_not_legacy_fallback(value):
    with pytest.raises(ValueError):
        backup._indexes(closure(config=value), 100)


def test_v10_shape_stays_exact_and_v11_requires_new_field():
    old = closure(backup.SCHEMA_V10)
    backup._indexes(old, 100)
    extra = copy.deepcopy(old)
    extra["external_bindings"]["runs"][0]["config_schema_version"] = (
        "mineagent.strategy-search.v1"
    )
    with pytest.raises(ValueError, match="row fields"):
        backup._indexes(extra, 100)
    old["schema_version"] = backup.SCHEMA_V13
    with pytest.raises(ValueError, match="row fields"):
        backup._indexes(old, 100)


def test_shape_support_does_not_enable_incomplete_physical_restore():
    with pytest.raises(ValueError, match="successor final physical links"):
        backup.validate_closure(closure(), None, None, 100, inventory=[])
