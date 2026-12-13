"""The combined provider migration must retain the deferred graph and roll back."""

import pytest
from alembic import command
from sqlalchemy.exc import DBAPIError

from script import generate_provider_row_checks as migration
from tests.integration.test_row_validation_invariants import catalog
from tests.integration.test_shared_validation_cost_migration import configuration

pytestmark = pytest.mark.postgres


def test_provider_row_checks_round_trip(keyset_engine):
    from tests.rdagent.test_rdagent_workflow_child_contracts import (
        config as workflow_config,
    )

    assert migration.TARGET.read_text() == migration.document()
    with keyset_engine.begin() as connection:
        config = configuration(connection)
        before = catalog(connection)
        command.upgrade(config, migration.REVISION)
        after = catalog(connection)
        assert before[2:] == after[2:]
        assert {r[0] for r in set(after[0]) - set(before[0])} == set(
            migration.oe.CHANGED + migration.rd.CHANGED + (migration.ROOT_READER,)
        )
        assert not set(before[1]) - set(after[1])
        added = set(after[1]) - set(before[1])
        assert len(added) == 16
        assert all(validated and not deferred for _, _, _, validated, deferred in added)
        connection.exec_driver_sql(
            "CREATE TEMP TABLE workflow_root_test (plan_canonical text, plan_sha256 text, "
            "creation_canonical text, creation_sha256 text, CHECK ("
            + migration.ROOT_EXPRESSION.replace("@SCHEMA@.", "")
            + ")) ON COMMIT DROP"
        )
        with pytest.raises(DBAPIError) as malformed, connection.begin_nested():
            connection.exec_driver_sql(
                "INSERT INTO workflow_root_test VALUES ('{}', NULL, '{}', NULL)"
            )
        assert malformed.value.orig.sqlstate == "23514"

        # A malformed workflow run cannot pass the very same CHECK expression
        # used on the full table, even when the expected digest is NULL.
        expression = migration.RD_EXPRESSION.replace("@SCHEMA@.", "")
        connection.exec_driver_sql(
            "CREATE TEMP TABLE provider_run_test (purpose text, engine text, "
            f"config jsonb, request_sha256 text, CHECK ({expression})) ON COMMIT DROP"
        )
        workflow = workflow_config()
        connection.exec_driver_sql(
            "INSERT INTO provider_run_test VALUES ('factor_research','rdagent',%s::jsonb,%s)",
            (workflow.model_dump_json(), workflow.sha256),
        )
        with pytest.raises(DBAPIError) as drift, connection.begin_nested():
            connection.exec_driver_sql(
                "UPDATE provider_run_test SET request_sha256=repeat('0',64)"
            )
        assert drift.value.orig.sqlstate == "23514"
        with pytest.raises(DBAPIError) as failure, connection.begin_nested():
            connection.exec_driver_sql(
                """INSERT INTO provider_run_test VALUES ('factor_research','rdagent',
                '{"schema_version":"mineagent.factor-research.v3"}',NULL)"""
            )
        assert failure.value.orig.sqlstate == "23514"
        command.downgrade(config, migration.rd.PREDECESSOR)
        assert catalog(connection) == before
