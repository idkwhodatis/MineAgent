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
            migration.oe.CHANGED
            + migration.rd.CHANGED
            + (migration.ROOT_READER, migration.OE_GRAPH, migration.OE_APPLICATION)
            + tuple(migration.prompt_readers())
        )
        assert migration.UNCHANGED_METADATA in migration.application_reader()
        for value, changed in ((1, False), (2, True)):
            assert (
                connection.exec_driver_sql(
                    "SELECT "
                    + migration.UNCHANGED_METADATA
                    + " FROM (VALUES (jsonb_build_object('metadata', "
                    "jsonb_build_object('last_iteration',1,'island',%s::int)),"
                    """'{"metadata":{"last_iteration":0,"island":1}}'::jsonb)) """
                    "states(after_state,before_state)",
                    (value,),
                ).scalar_one()
                is changed
            )
        readers = migration.oe_readers()
        assert "Workflow declaration attachment missing" in readers[migration.OE_SPEC]
        traversal = "mineagent_oe_workflow_attachment(q.id)"
        assert traversal not in readers[migration.OE_SPEC]
        graph = readers[migration.OE_GRAPH]
        assert graph.count(traversal) == 1
        assert graph.index("mineagent_oes_spec_check(rid)") < graph.index(traversal)
        assert graph.index(traversal) < graph.index("mineagent_oes_controller_check")
        assert "mineagent_workflow_checkpoint(" in readers[migration.OE_ATTACHMENT]
        removed = set(before[1]) - set(after[1])
        assert [(r[0], r[1]) for r in removed] == [
            ("research_runs", migration.RUN_CHECK)
        ]
        added = set(after[1]) - set(before[1])
        assert len(added) == 24
        for table in ("commands", "revisions", "stages", "checkpoints"):
            assert any(
                r[:2] == (f"research_workflow_{table}", f"ck_workflow_{table}_payload")
                for r in added
            )
        assert "mineagent_workflow_raw(" not in migration.root_reader()
        assert "mineagent_workflow_raw(" not in readers[migration.OE_ATTACHMENT]
        (updated,) = [r for r in added if r[1] == migration.RUN_CHECK]
        assert "mineagent.oe-structured-provider-run.v2" in updated[2]
        assert "mineagent.oe-structured-provider-run.v1" in updated[2]
        assert "mineagent_oes_contract" in updated[2]
        from packages.factors.contracts import canonical_bytes, digest
        from packages.openevolve_structured.workflow_run import (
            WorkflowStructuredRunConfig,
        )
        from tests.openevolve.test_workflow_run import config as oe_workflow

        template = {
            "objective": {"initial_cash": 10000.0},
            "seed_parameters": {"maximum_weight": 0.5, "threshold": 1e-7},
        }
        plan_bytes = canonical_bytes({"structured_template": template}).decode()
        assert migration.TEMPLATE_SHA in readers[migration.OE_ATTACHMENT]
        assert connection.exec_driver_sql(
            "SELECT "
            + migration.TEMPLATE_SHA
            + " FROM (VALUES (%s)) root(plan_canonical)",
            (plan_bytes,),
        ).scalar_one() == digest(template)

        # Exercise the installed table predicate with a typed workflow run.
        # No provider, budget, or successful execution rows are manufactured.
        connection.exec_driver_sql(
            "CREATE TEMP TABLE oe_run_test ON COMMIT DROP AS "
            "SELECT * FROM research_runs WITH NO DATA"
        )
        connection.exec_driver_sql("ALTER TABLE oe_run_test ADD " + updated[2])
        child = WorkflowStructuredRunConfig.model_validate_json(
            canonical_bytes(oe_workflow())
        )
        from packages.openevolve_structured.provider_contracts import RenderedPrompt
        from packages.openevolve_structured.workflow_prompt import SYSTEM, _block

        ctx = child.workflow_context
        prompt = RenderedPrompt(
            system=SYSTEM,
            user="Native task" + _block(ctx),
            references=(),
            current_candidate_sha256=child.search.seed_candidate_sha256,
            artifact_section_sha256=None,
        )
        for alias, name in (
            ("i", migration.OE_PROVIDER),
            ("iteration", migration.OE_CONSUMPTION),
        ):
            messages = migration.prompt_messages(alias)
            assert messages in migration.prompt_readers()[name]
            for suffix in ("", "trailing"):
                raw = prompt.model_copy(
                    update={"user": prompt.user + suffix}
                ).model_dump_json()
                assert connection.exec_driver_sql(
                    "SELECT mineagent_oes_iteration_contract('rendered',rendered_canonical::jsonb),"
                    f"mineagent_oe_workflow_rendered(%s::jsonb,{messages}) "
                    f"FROM (VALUES (%s)) {alias}(rendered_canonical)",
                    (ctx.model_dump_json(), raw),
                ).one() == (True, not suffix)

        from backend.app.oe_structured_config_manifest import expected_config_manifest
        from packages.openevolve_structured.candidate import CandidateDocument

        manifest_sha = migration.controller_manifest_sha()
        assert manifest_sha in readers[migration.OE_EPOCH]
        from packages.openevolve_structured.provider_bootstrap import (
            ProviderStructuredBootstrap,
            runtime_profile_sha256,
        )
        from tests.openevolve.test_workflow_prompt import bootstrap

        assert "mineagent_rd_schema(" not in readers[migration.OE_EPOCH]
        assert "mineagent.oe-structured-bootstrap.v3" in readers[migration.OE_EPOCH]
        expression = migration.bootstrap_expression().replace("@SCHEMA@.", "")
        declaration = bootstrap().model_dump(mode="json")
        standalone = {
            k: v for k, v in declaration.items() if not k.startswith("workflow_context")
        }
        standalone.update(
            schema_version="mineagent.oe-structured-bootstrap.v2",
            runtime_profile_sha256=runtime_profile_sha256(),
        )
        ProviderStructuredBootstrap.model_validate_json(canonical_bytes(standalone))
        for raw, valid in (
            (declaration, True),
            (standalone, True),
            ({**standalone, "schema_version": declaration["schema_version"]}, False),
            (
                {
                    **declaration,
                    "schema_version": "mineagent.oe-structured-bootstrap.v2",
                },
                False,
            ),
            ({**declaration, "workflow_context": None}, False),
            ({**declaration, "schema_version": "unknown"}, False),
        ):
            assert (
                connection.exec_driver_sql(
                    "SELECT "
                    + expression
                    + " FROM (VALUES (%s::text)) e(bootstrap_canonical)",
                    (canonical_bytes(raw).decode(),),
                ).scalar_one()
                is valid
            )
        seed = canonical_bytes(
            CandidateDocument(program=child.search.domain.seed_program)
        )
        for model, tokens, slots in (
            ("model-a", 127, 1),
            ("models/model.b:1", 4096, 2),
        ):
            binding = child.model_binding.model_copy(
                update={"model": model, "max_output_tokens": tokens}
            )
            search = child.search.model_copy(update={"maximum_mutation_slots": slots})
            run = child.model_copy(update={"model_binding": binding, "search": search})
            expected = digest(expected_config_manifest(search, seed, binding))
            assert expected != digest(run)
            assert (
                connection.exec_driver_sql(
                    "SELECT " + manifest_sha + " FROM (VALUES (%s::jsonb)) s(config)",
                    (run.model_dump_json(),),
                ).scalar_one()
                == expected
            )

        connection.exec_driver_sql(
            """INSERT INTO oe_run_test
            (purpose,engine,generation,config,dataset_version_id,research_image_digest)
            VALUES ('strategy_search','openevolve',1,%s::jsonb,%s,%s)""",
            (
                child.model_dump_json(),
                child.fixed_inputs.dataset_version_id,
                child.runtime.controller_image_id,
            ),
        )
        with pytest.raises(DBAPIError) as bad_child, connection.begin_nested():
            connection.exec_driver_sql(
                "UPDATE oe_run_test SET config=config-'workflow_context'"
            )
        assert bad_child.value.orig.sqlstate == "23514"
        assert all(validated and not deferred for _, _, _, validated, deferred in added)
        connection.exec_driver_sql(
            "CREATE TEMP TABLE workflow_root_test (plan_canonical text, plan_sha256 text, "
            "creation_canonical text, creation_sha256 text, creation_result_canonical text, "
            "budget_canonical text, budget_sha256 text, CHECK ("
            + migration.ROOT_EXPRESSION.replace("@SCHEMA@.", "")
            + ")) ON COMMIT DROP"
        )
        with pytest.raises(DBAPIError) as malformed, connection.begin_nested():
            connection.exec_driver_sql(
                "INSERT INTO workflow_root_test VALUES ('{}', NULL, '{}', NULL, '{}', '{}', NULL)"
            )
        assert malformed.value.orig.sqlstate == "23514"
        for table, expression in migration.WORKFLOW_CHECKS.items():
            connection.exec_driver_sql(
                f"CREATE TEMP TABLE test_{table} ON COMMIT DROP AS "
                f"SELECT * FROM research_workflow_{table} WITH NO DATA"
            )
            connection.exec_driver_sql(
                f"ALTER TABLE test_{table} ADD CHECK ({expression.replace('@SCHEMA@.', '')})"
            )
            with pytest.raises(DBAPIError) as bad_row, connection.begin_nested():
                connection.exec_driver_sql(f"INSERT INTO test_{table} DEFAULT VALUES")
            assert bad_row.value.orig.sqlstate == "23514"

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
        from packages.rdagent_provider.codec import parse_request, request_sha256
        from tests.integration.test_row_validation_invariants import row_corpus

        connection.exec_driver_sql(
            "CREATE TEMP TABLE provider_operation_test (protocol text, request jsonb, "
            "request_sha256 text, CHECK ("
            + migration.REQUEST_EXPRESSION.replace("@SCHEMA@.", "")
            + ")) ON COMMIT DROP"
        )
        for request in row_corpus()[1]:
            protocol = request["schema_version"]
            connection.exec_driver_sql(
                "INSERT INTO provider_operation_test VALUES (%s,%s::jsonb,%s)",
                (
                    protocol,
                    canonical_bytes(request).decode(),
                    request_sha256(protocol, parse_request(protocol, request)),
                ),
            )
        for assignment in (
            "request_sha256=NULL",
            "request_sha256=repeat('1',64)",
            "request=request-'model'",
        ):
            with pytest.raises(DBAPIError) as bad_operation, connection.begin_nested():
                connection.exec_driver_sql(
                    f"UPDATE provider_operation_test SET {assignment}"
                )
            assert bad_operation.value.orig.sqlstate == "23514"
        command.downgrade(config, migration.rd.PREDECESSOR)
        assert catalog(connection) == before
