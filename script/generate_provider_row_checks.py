"""Freeze the 032h provider checks from the pinned 032g SQL sources."""

import ast
import hashlib
from pathlib import Path

from backend.app import rd_v3_invariant_probe_sql as rd
from backend.app import row_validation_oe_032g_sql as oe

REVISION = "032h_provider_row_checks"
TARGET = (
    Path(__file__).resolve().parents[1]
    / "backend/alembic/versions"
    / (REVISION + ".py")
)
RD_CHECK = "ck_rd_workflow_run_config"
REQUEST_CHECK = "ck_rd_provider_request_bytes"
REQUEST_EXPRESSION = """CASE WHEN protocol IN ('mineagent.rdagent-provider-chat.v1','mineagent.rdagent-provider-embedding.v1')
 THEN (@SCHEMA@.mineagent_rd_provider_payload(request->>'kind',request)
 AND octet_length(@SCHEMA@.mineagent_rd_canonical_json(request,false))<=262144
 AND octet_length(@SCHEMA@.mineagent_rd_canonical_json(request,true))<=262144
 AND request_sha256=encode(sha256(convert_to(@SCHEMA@.mineagent_rd_canonical_json(request,false),'UTF8')),'hex')) IS TRUE
 ELSE true END"""
ROOT_CHECK = "ck_workflow_creation_payloads"
ROOT_READER = "mineagent_workflow_consistent"
RUN_CHECK = "ck_research_run_legacy_config"
OE_GRAPH = "mineagent_oes_graph_check"
OE_EPOCH = "mineagent_oes_epoch_check"
OE_BOOTSTRAP = "ck_oes_bootstrap_shape"
OE_PROGRAM = "ck_structured_program_bytes"
PROGRAM_EXPRESSION = "@SCHEMA@.mineagent_structured_raw_commitment(program_canonical,program,program_sha256,65536) IS TRUE"
OE_APPLICATION = "mineagent_oes_application_check"
OE_PROVIDER = "mineagent_oes_provider_check"
OE_CONSUMPTION = "mineagent_oe_workflow_consumption"
UNCHANGED_METADATA = (
    "(after_state->'metadata')-'last_iteration' IS DISTINCT FROM "
    "(before_state->'metadata')-'last_iteration'"
)
OE_SPEC = "mineagent_oes_spec_check"
OE_ATTACHMENT = "mineagent_oe_workflow_attachment"
TEMPLATE_SHA = (
    "encode(sha256(convert_to((root.plan_canonical::json->'structured_template')::text,"
    "'UTF8')),'hex')"
)
ROOT_EXPRESSION = """@SCHEMA@.mineagent_workflow_raw(plan_canonical,plan_sha256,'plan') IS TRUE
 AND @SCHEMA@.mineagent_analysis_raw_commitment(budget_canonical,plan_canonical::jsonb->'budget_ceiling',budget_sha256,8192) IS TRUE
 AND @SCHEMA@.mineagent_workflow_raw(creation_canonical,creation_sha256,'create') IS TRUE
 AND @SCHEMA@.mineagent_rd_canonical_json(creation_result_canonical::jsonb,true) IS NOT DISTINCT FROM creation_result_canonical
 AND @SCHEMA@.mineagent_workflow_payload('created',creation_result_canonical::jsonb) IS TRUE
 AND @SCHEMA@.mineagent_rd_provider_config(plan_canonical::jsonb->'research_template') IS TRUE"""
COMMAND_KIND = """CASE command_canonical::jsonb->>'schema_version'
 WHEN 'mineagent.workflow-command.v1' THEN 'command'
 WHEN 'mineagent.workflow-select-inputs.v1' THEN 'selection'
 WHEN 'mineagent.workflow-rd-claim.v1' THEN 'claim'
 WHEN 'mineagent.workflow-oe-claim.v1' THEN 'oe_claim' END"""
WORKFLOW_CHECKS = {
    "revisions": """@SCHEMA@.mineagent_workflow_raw(inputs_canonical,inputs_sha256,'inputs') IS TRUE
 AND @SCHEMA@.mineagent_analysis_raw_commitment(inputs_canonical,inputs_canonical::jsonb,inputs_sha256,32768) IS TRUE""",
    "checkpoints": """@SCHEMA@.mineagent_analysis_raw_commitment(terminal_canonical,terminal_canonical::jsonb,terminal_sha256,1048576) IS TRUE""",
    "stages": """@SCHEMA@.mineagent_workflow_raw(definition_canonical,definition_sha256,CASE kind
 WHEN 'external_normalization' THEN 'external_stage'
 WHEN 'experiment_feedback_projection' THEN 'feedback_stage'
 WHEN 'rd_factor_generation' THEN 'rd_stage'
 WHEN 'structured_factor_execution' THEN 'oe_stage' END) IS TRUE
 AND (kind<>'rd_factor_generation' OR (
 @SCHEMA@.mineagent_analysis_raw_commitment(definition_canonical,definition_canonical::jsonb,definition_sha256,32768) IS TRUE
 AND @SCHEMA@.mineagent_analysis_raw_commitment(allocation_canonical,allocation_canonical::jsonb,allocation_sha256,8192) IS TRUE))""",
    "commands": f"""@SCHEMA@.mineagent_workflow_raw(command_canonical,command_sha256,{COMMAND_KIND}) IS TRUE
 AND @SCHEMA@.mineagent_workflow_payload(CASE {COMMAND_KIND}
 WHEN 'claim' THEN 'claim_receipt' WHEN 'oe_claim' THEN 'oe_claim_receipt'
 ELSE 'command_receipt' END,result_canonical::jsonb) IS TRUE
 AND @SCHEMA@.mineagent_rd_canonical_json(result_canonical::jsonb,true) IS NOT DISTINCT FROM result_canonical""",
}


def workflow_functions():
    # Pin the validators on which the new root CHECK relies. The remaining
    # helpers (OE shape, RD schema/config and canonical JSON) are pinned by OE.
    raw = rd.prior.VERSIONS / "022_factor_analysis.py"
    (commitments,) = (
        ast.literal_eval(n.value)
        for n in ast.parse(raw.read_text()).body
        if isinstance(n, ast.Assign) and n.targets[0].id == "RAW_SQL"
    )
    if hashlib.sha256(commitments.encode()).hexdigest() != (
        "003d6a9aca6f2c5185e21a7695374e7ecafa2f7d2b58c54d13c8849e25c83464"
    ):
        raise ValueError("Analysis commitment source differs")
    functions = {}
    for sql, names in (
        (
            commitments,
            ("mineagent_analysis_raw_json", "mineagent_analysis_raw_commitment"),
        ),
        (
            rd.prior.literal("028_oe_structured_search.py"),
            (OE_APPLICATION,),
        ),
        (
            rd.prior.literal("029_research_workflow.py"),
            ("mineagent_workflow_raw", "mineagent_workflow_before"),
        ),
        (
            rd.prior.literal("031_workflow_structured_stage.py"),
            (
                "mineagent_workflow_payload_before_oe",
                "mineagent_workflow_payload",
                ROOT_READER,
                OE_CONSUMPTION,
            ),
        ),
        (rd.prior.literal("032e_rd_workflow_cost.py"), (OE_PROVIDER,)),
    ):
        sql = sql.replace("CREATE FUNCTION ", "CREATE OR REPLACE FUNCTION ")
        for name in names:
            marker = f"CREATE OR REPLACE FUNCTION @SCHEMA@.{name}("
            if sql.count(marker) != 1:
                raise ValueError("Exact workflow source required: " + name)
            start = sql.index(marker)
            functions[name] = sql[start : sql.index("$$;", start) + 3]
    return functions


def prompt_messages(alias):
    # The iteration contract binds the entire five-field RenderedPrompt,
    # including references and candidate/artifact digests. The workflow
    # evidence validator takes only the exact pair sent to the provider.
    raw = f"{alias}.rendered_canonical::jsonb"
    return f"jsonb_build_object('system',{raw}->'system','user',{raw}->'user')"


def prompt_readers():
    sources = workflow_functions()
    return {
        name: oe.base.replace_once(
            sources[name],
            f"->'workflow_context',{alias}.rendered_canonical::jsonb)",
            f"->'workflow_context',{prompt_messages(alias)})",
        )
        for name, alias in ((OE_PROVIDER, "i"), (OE_CONSUMPTION, "iteration"))
    }


def application_reader():
    # '-' binds more tightly than '->'. Group both JSON lookups before
    # removing the one permitted bookkeeping change on rejection or error.
    return oe.base.replace_once(
        workflow_functions()[OE_APPLICATION],
        "after_state->'metadata'-'last_iteration' IS DISTINCT FROM "
        "before_state->'metadata'-'last_iteration'",
        UNCHANGED_METADATA,
    )


def root_reader():
    sql = workflow_functions()[ROOT_READER]
    # Only immutable row-local predicates move. Stage order, references,
    # receipt identity and the revision window still depend on the live graph.
    for predicate in (
        " OR mineagent_rd_canonical_json(result,true) IS DISTINCT FROM root.creation_result_canonical OR mineagent_workflow_payload('created',result) IS NOT TRUE",
        " OR mineagent_workflow_raw(rev.inputs_canonical,rev.inputs_sha256,'inputs') IS NOT TRUE",
        "    OR mineagent_workflow_raw(s.definition_canonical,s.definition_sha256,'oe_stage') IS NOT TRUE\n",
        "mineagent_workflow_raw(cmd.command_canonical,cmd.command_sha256,expected_kind) IS NOT TRUE OR ",
        " OR mineagent_workflow_payload(CASE WHEN expected_kind='claim' THEN 'claim_receipt' WHEN expected_kind='oe_claim' THEN 'oe_claim_receipt' ELSE 'command_receipt' END,result) IS NOT TRUE",
        " OR mineagent_rd_canonical_json(result,true) IS DISTINCT FROM cmd.result_canonical",
        *(
            f"mineagent_workflow_raw(s.definition_canonical,s.definition_sha256,'{kind}_stage') IS NOT TRUE OR "
            for kind in ("external", "feedback", "rd")
        ),
    ):
        sql = oe.base.replace_once(sql, predicate, "")
    sql = oe.base.replace_once(
        sql,
        " IF mineagent_workflow_raw(root.plan_canonical,root.plan_sha256,'plan') IS NOT TRUE OR mineagent_workflow_raw(root.creation_canonical,root.creation_sha256,'create') IS NOT TRUE THEN RETURN false; END IF;\n",
        "",
    )
    return oe.base.replace_once(
        sql, " OR mineagent_rd_provider_config(p->'research_template') IS NOT TRUE", ""
    )


# The submission compares four separate commitments to this exact run hash.
# Prove its value on the run itself before using it for the other comparisons.
RD_EXPRESSION = oe.base.replace_once(
    rd.EXPRESSION,
    "THEN @SCHEMA@.mineagent_rd_workflow_config(config) IS TRUE",
    """THEN @SCHEMA@.mineagent_rd_workflow_config(config) IS TRUE
 AND request_sha256 IS NOT DISTINCT FROM @SCHEMA@.mineagent_execution_metadata_sha(config)""",
)


def rd_reader(name):
    sql = rd.candidate(name)
    if name == "mineagent_rd_provider_graph":
        # Both wire encodings and the UTF-8 digest are properties of op alone.
        # Retain all comparisons against the live run and its fixed byte limit.
        for before, after in (
            ("request_digest text; request_utf8 text; request_ascii text; ", ""),
            ("request_digest:=NULL; ", ""),
            (
                (
                    "   IF binding_valid IS TRUE\n   AND mineagent_rd_provider_payload(op.request->>'kind',op.request) IS TRUE THEN\n"
                    "    request_utf8:=mineagent_rd_canonical_json(op.request,false);\n"
                    "    request_ascii:=mineagent_rd_canonical_json(op.request,true);"
                ),
                "   IF binding_valid IS TRUE THEN",
            ),
            (
                "      AND octet_length(request_utf8)<=262144\n      AND octet_length(request_ascii)<=(binding->>'max_request_bytes')::bigint",
                "      AND (binding->>'max_request_bytes')::bigint=262144",
            ),
            (
                "    IF request_valid IS TRUE THEN\n     request_digest:=encode(sha256(convert_to(request_utf8,'UTF8')),'hex');\n    END IF;\n",
                "",
            ),
            (
                "request_valid:=false; request_digest:=NULL;\n",
                "request_valid:=false;\n",
            ),
            ("  OR op.request_sha256 IS DISTINCT FROM request_digest\n", ""),
        ):
            sql = oe.base.replace_once(sql, before, after)
    if name == "mineagent_rd_workflow_submission_check":
        # The CHECKs validate the original bytes, including hashes and bounds.
        # Keep cross-row allocation equality and the narrower predecessor limit.
        for before, after in (
            (
                " OR mineagent_analysis_raw_commitment(rev.inputs_canonical,sel,rev.inputs_sha256,32768) IS NOT TRUE\n",
                "",
            ),
            (
                " OR mineagent_analysis_raw_commitment(st.definition_canonical,def,st.definition_sha256,32768) IS NOT TRUE\n",
                "",
            ),
            (
                " OR mineagent_analysis_raw_commitment(st.allocation_canonical,cfg->'budget',st.allocation_sha256,8192) IS NOT TRUE",
                " OR st.allocation_canonical::jsonb IS DISTINCT FROM cfg->'budget'",
            ),
            (
                " OR mineagent_analysis_raw_commitment(root.budget_canonical,plan->'budget_ceiling',root.budget_sha256,8192) IS NOT TRUE\n",
                "",
            ),
            *(
                (
                    f"mineagent_analysis_raw_commitment({row}.terminal_canonical,{row}.terminal_canonical::jsonb,{row}.terminal_sha256,65536) IS NOT TRUE",
                    f"octet_length({row}.terminal_canonical)>65536",
                )
                for row in ("fc", "rc")
            ),
        ):
            sql = oe.base.replace_once(sql, before, after)
        # These are fixed, literal ASCII field names of the constructed request.
        sql = oe.base.replace_once(
            sql,
            "mineagent_rd_canonical_json(to_jsonb(key),true)",
            "pg_catalog.to_json(key)::text",
        )
        # workflow_raw('plan') includes this exact raw commitment.
        sql = oe.base.replace_once(
            sql,
            " OR mineagent_analysis_raw_commitment(root.plan_canonical,plan,root.plan_sha256,1048576) IS NOT TRUE\n",
            "",
        )
        sql = oe.base.replace_once(
            sql,
            "cfg_sha:=mineagent_execution_metadata_sha(cfg);",
            "cfg_sha:=CASE WHEN "
            + rd.prior.run_guard("r", "cfg", workflow_only=True)
            + " THEN r.request_sha256 ELSE mineagent_execution_metadata_sha(cfg) END;",
        )
    return sql


def controller_manifest_sha():
    # The controller signs its installed Config, whose floating-point tokens
    # must survive unchanged. Splice only the typed fields set by the host.
    source = TARGET.parents[2] / "app" / "oe_structured_config_manifest.py"
    (captured,) = (
        ast.literal_eval(n.value)
        for n in ast.parse(source.read_text()).body
        if isinstance(n, ast.Assign) and n.targets[0].id == "_CAPTURED"
    )
    if hashlib.sha256(captured).hexdigest() != (
        "0d3581eba3f3571ea66136e66f6b15ba60bbe3a24e3dd1cbe455690f409c7c8c"
    ):
        raise ValueError("Controller Config template changed")
    marker = "$manifest$"
    raw = marker + captured.decode("ascii") + marker
    for key, default, path, count in (
        ("max_iterations", "1", "search,maximum_mutation_slots", 1),
        ("max_tokens", "4096", "model_binding,max_output_tokens", 3),
        ("name", '"chosen-model"', "model_binding,model", 2),
    ):
        field = f'"{key}":'
        if raw.count(field + default) != count:
            raise ValueError("Controller Config field differs: " + key)
        raw = raw.replace(
            field + default,
            field + marker + f"||(s.config#>'{{{path}}}')::text||" + marker,
        )
    return f"encode(sha256(convert_to({raw},'UTF8')),'hex')"


def bootstrap_rule():
    # Keep the original standalone JSON schema verbatim. The workflow version
    # has a separate schema and must still match the owning spec at commit.
    _, rule = oe.candidate(OE_EPOCH).split("rule jsonb:=")
    rule, _ = rule.split(";\nBEGIN", 1)
    if not rule.startswith("'{") or not rule.endswith("}'::jsonb"):
        raise ValueError("Expected one frozen bootstrap rule")
    return rule


def bootstrap_expression():
    rule = bootstrap_rule()
    return f"""(CASE bootstrap_canonical::jsonb->>'schema_version'
 WHEN 'mineagent.oe-structured-bootstrap.v3' THEN @SCHEMA@.mineagent_oe_workflow_shape('bootstrap',bootstrap_canonical::jsonb)
 WHEN 'mineagent.oe-structured-bootstrap.v2' THEN @SCHEMA@.mineagent_rd_schema(bootstrap_canonical::jsonb,{rule},coalesce({rule}->'$defs','{{}}'::jsonb),0)
 ELSE false END) IS TRUE"""


def oe_readers():
    # The graph checks its declaration first, then visits every epoch,
    # candidate, execution and outcome. Nested spec checks still require
    # the exact attachment row. Traverse its entire RD predecessor graph
    # once at the graph boundary, not once per descendant.
    attachment = (
        "  PERFORM @SCHEMA@.mineagent_oe_workflow_attachment(q.id) "
        "FROM @SCHEMA@.oe_workflow_submissions q WHERE q.run_id=rid;\n"
    )
    spec = oe.base.replace_once(oe.candidate(OE_SPEC), attachment, "")
    spec = oe.base.replace_once(
        spec,
        " OR @SCHEMA@.mineagent_structured_raw_commitment(v.program_canonical,v.program,v.program_sha256,65536) IS NOT TRUE\n",
        " OR v.id IS NULL\n",
    )
    call = " PERFORM @SCHEMA@.mineagent_oes_spec_check(rid);\n"
    graph = oe.base.replace_once(oe.original(OE_GRAPH), call, call + attachment)
    # The plan bytes are already proved against this exact immutable root.
    binding = oe.base.replace_once(
        oe.candidate(OE_ATTACHMENT),
        " IF mineagent_workflow_raw(root.plan_canonical,root.plan_sha256,'plan') IS NOT TRUE\n OR p->>'schema_version'",
        " IF p->>'schema_version'",
    )
    # RD metadata only allows integer number tokens. The structured objective
    # and weights contain floats. Extract their original canonical JSON bytes
    # from the validated plan, as the existing structured spec reader does.
    binding = oe.base.replace_once(
        binding,
        "mineagent_execution_metadata_sha(p->'structured_template')",
        TEMPLATE_SHA,
    )
    for predicate in (
        " OR mineagent_workflow_raw(st.definition_canonical,st.definition_sha256,'oe_stage') IS NOT TRUE\n",
        " OR mineagent_workflow_raw(rev.inputs_canonical,rev.inputs_sha256,'inputs') IS NOT TRUE\n",
    ):
        binding = oe.base.replace_once(binding, predicate, "")
    epoch = oe.base.replace_once(
        oe.candidate(OE_EPOCH),
        "j->>'config_sha256' IS DISTINCT FROM s.config_sha256",
        "j->>'config_sha256' IS DISTINCT FROM " + controller_manifest_sha(),
    )
    epoch = oe.base.replace_once(epoch, " rule jsonb:=" + bootstrap_rule() + ";", "")
    epoch = oe.base.replace_once(
        epoch,
        "IF (CASE WHEN s.config->>'schema_version'='mineagent.oe-structured-provider-run.v2' THEN @SCHEMA@.mineagent_oe_workflow_shape('bootstrap',j) ELSE @SCHEMA@.mineagent_rd_schema(j,rule,coalesce(rule->'$defs','{}'::jsonb),0) END) IS NOT TRUE",
        "IF j->>'schema_version' IS DISTINCT FROM (CASE WHEN s.config->>'schema_version'='mineagent.oe-structured-provider-run.v2' THEN 'mineagent.oe-structured-bootstrap.v3' ELSE 'mineagent.oe-structured-bootstrap.v2' END)",
    )
    return {OE_SPEC: spec, OE_GRAPH: graph, OE_ATTACHMENT: binding, OE_EPOCH: epoch}


def preflight(direction):
    # The OE probe already pins the entire shared function closure, including
    # the three RD readers. Check both sets before replacing either one.
    sql = oe.render_preflight_sql(direction)
    functions = workflow_functions()
    if direction == "downgrade":
        functions[ROOT_READER] = root_reader()
        functions[OE_APPLICATION] = application_reader()
        functions.update(prompt_readers())
    sql += "\nDO $root$ BEGIN\n" + "\n".join(
        oe.base.function_assertion(body) for body in functions.values()
    )
    sql += f"""
IF NOT EXISTS(SELECT 1 FROM pg_trigger
 WHERE tgrelid='@SCHEMA@.research_workflows'::regclass AND tgname='workflow_before'
 AND tgfoid='@SCHEMA@.mineagent_workflow_before()'::regprocedure
 AND tgenabled IN ('O','A') AND tgtype=31 AND NOT tgisinternal
 AND tgnargs=0 AND tgqual IS NULL AND tgattr::text='')
 THEN RAISE EXCEPTION 'Workflow immutability trigger differs'; END IF;
IF {"NOT " if direction == "downgrade" else ""}EXISTS(SELECT 1 FROM pg_constraint
 WHERE conrelid='@SCHEMA@.research_workflows'::regclass AND conname='{ROOT_CHECK}'
 AND contype='c' AND convalidated AND NOT condeferrable)
 THEN RAISE EXCEPTION 'Workflow root invariant differs'; END IF;
END $root$;"""
    for name in rd.prior.SOURCES:
        if rd.original(name) != oe.original(name):
            raise ValueError("Predecessor definitions disagree: " + name)
    if direction == "downgrade":
        for name, reader in oe_readers().items():
            previous = oe.original(name) if name == OE_GRAPH else oe.candidate(name)
            sql = oe.base.replace_once(
                sql,
                oe.base.function_assertion(previous),
                oe.base.function_assertion(reader),
            )
        for name in rd.CHANGED:
            sql = oe.base.replace_once(
                sql,
                oe.base.function_assertion(rd.original(name)),
                oe.base.function_assertion(rd_reader(name)),
            )
        sql = oe.base.replace_once(
            sql, "ARRAY['" + rd.PREDECESSOR + "']", "ARRAY['" + REVISION + "']"
        )
    # Retain the pinned run immutability body, binding and constraint checks.
    marker = "IF NOT EXISTS(SELECT 1 FROM pg_trigger\n WHERE tgrelid='@SCHEMA@.research_runs'"
    tail = rd.render_preflight_sql(direction)
    if tail.count(marker) != 1:
        raise ValueError("Missing RD immutability guard")
    sql += "\nDO $rd_probe$ BEGIN\n" + tail[tail.index(marker) :]
    return sql.replace(rd.CONSTRAINT_NAME, RD_CHECK).replace(
        "Exact032g candidate", "Exact provider row check"
    )


def run_config_check():
    sql = rd.prior.literal("028_oe_structured_search.py")
    marker = f"ADD CONSTRAINT {RUN_CHECK} CHECK "
    if sql.count(marker) != 1:
        raise ValueError("Exact 028 run check required")
    return sql.split(marker)[1].split(";", 1)[0]


def workflow_admission(direction):
    # 031 introduced the v2 graph and contract but the table still only
    # accepted the original user-submitted v1 discriminator from 028.
    old = run_config_check()
    new = oe.base.replace_once(
        old,
        "config->>'schema_version'='mineagent.oe-structured-provider-run.v1'",
        "config->>'schema_version' IN ('mineagent.oe-structured-provider-run.v1','mineagent.oe-structured-provider-run.v2')",
    )
    guard = ""
    if direction == "downgrade":
        old, new = new, old
        guard = """DO $guard$ BEGIN
 IF EXISTS(SELECT 1 FROM @SCHEMA@.research_runs
 WHERE config->>'schema_version'='mineagent.oe-structured-provider-run.v2')
 THEN RAISE EXCEPTION 'Retained workflow OE runs prevent downgrade'; END IF;
END $guard$;"""
    # Compare the server's parsed CHECKs, including the installed bindings,
    # before replacing anything. PostgreSQL validates both on retained rows.
    return f"""{guard}
ALTER TABLE @SCHEMA@.research_runs ADD CONSTRAINT ck_032h_expected CHECK {old};
DO $original$ BEGIN
 IF NOT EXISTS(SELECT 1 FROM pg_constraint a JOIN pg_constraint b
 ON b.conrelid=a.conrelid AND b.conname='ck_032h_expected'
 WHERE a.conrelid='@SCHEMA@.research_runs'::regclass AND a.conname='{RUN_CHECK}'
 AND a.contype='c' AND a.convalidated AND NOT a.condeferrable
 AND pg_get_constraintdef(a.oid)=pg_get_constraintdef(b.oid))
 THEN RAISE EXCEPTION 'Unexpected research run configuration constraint'; END IF;
END $original$;
ALTER TABLE @SCHEMA@.research_runs DROP CONSTRAINT ck_032h_expected,
 DROP CONSTRAINT {RUN_CHECK}, ADD CONSTRAINT {RUN_CHECK} CHECK {new};"""


def payload(direction):
    if direction == "upgrade":
        readers = oe_readers()
        oe_sql = oe.render_upgrade_sql()
        for name in (OE_SPEC, OE_ATTACHMENT, OE_EPOCH):
            oe_sql = oe.base.replace_once(oe_sql, oe.candidate(name), readers[name])
        statements = [
            f"ALTER TABLE @SCHEMA@.research_workflows ADD CONSTRAINT {ROOT_CHECK} CHECK ({ROOT_EXPRESSION});",
            *(
                f"ALTER TABLE @SCHEMA@.research_workflow_{table} ADD CONSTRAINT ck_workflow_{table}_payload CHECK ({expression});"
                for table, expression in WORKFLOW_CHECKS.items()
            ),
            root_reader(),
            f"ALTER TABLE @SCHEMA@.research_runs ADD CONSTRAINT {RD_CHECK} CHECK ({RD_EXPRESSION});",
            f"ALTER TABLE @SCHEMA@.research_model_operations ADD CONSTRAINT {REQUEST_CHECK} CHECK ({REQUEST_EXPRESSION});",
            f"ALTER TABLE @SCHEMA@.oe_structured_epochs ADD CONSTRAINT {OE_BOOTSTRAP} CHECK ({bootstrap_expression()});",
            f"ALTER TABLE @SCHEMA@.structured_strategy_versions ADD CONSTRAINT {OE_PROGRAM} CHECK ({PROGRAM_EXPRESSION});",
            oe_sql,
            readers[OE_GRAPH],
            application_reader(),
            *prompt_readers().values(),
            *(rd_reader(n) for n in rd.CHANGED),
        ]
    else:
        statements = [
            *(rd.original(n) for n in rd.CHANGED),
            oe.original(OE_GRAPH),
            workflow_functions()[OE_APPLICATION],
            workflow_functions()[OE_PROVIDER],
            workflow_functions()[OE_CONSUMPTION],
            workflow_functions()[ROOT_READER],
            *(
                f"ALTER TABLE @SCHEMA@.research_workflow_{table} DROP CONSTRAINT ck_workflow_{table}_payload;"
                for table in WORKFLOW_CHECKS
            ),
            f"ALTER TABLE @SCHEMA@.research_workflows DROP CONSTRAINT {ROOT_CHECK};",
            oe.render_downgrade_sql(),
            f"ALTER TABLE @SCHEMA@.oe_structured_epochs DROP CONSTRAINT {OE_BOOTSTRAP};",
            f"ALTER TABLE @SCHEMA@.structured_strategy_versions DROP CONSTRAINT {OE_PROGRAM};",
            f"ALTER TABLE @SCHEMA@.research_model_operations DROP CONSTRAINT {REQUEST_CHECK};",
            f"ALTER TABLE @SCHEMA@.research_runs DROP CONSTRAINT {RD_CHECK};",
        ]
    return "\n".join([workflow_admission(direction), *statements])


def document():
    header = '''"""Validate immutable RD workflow and structured OE content on write."""

import re

from alembic import op

revision = "032h_provider_row_checks"
down_revision = "032g_schema_keyset_cost"
branch_labels = None
depends_on = None

# fmt: off
'''
    for name, sql in (
        ("MAINTENANCE", oe.base.render_maintenance_sql()),
        ("UPGRADE_SQL", preflight("upgrade") + "\n" + payload("upgrade")),
        ("DOWNGRADE_SQL", preflight("downgrade") + "\n" + payload("downgrade")),
    ):
        header += "\n" + name + " = " + repr(sql) + "\n"
    return (
        header
        + """

# fmt: on


def _apply(sql):
    connection = op.get_bind()
    schema = connection.exec_driver_sql("SELECT current_schema()").scalar_one()
    if not isinstance(schema, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,62}", schema):
        raise RuntimeError("Exact installation schema required")
    path = connection.exec_driver_sql("SHOW search_path").scalar_one()
    for batch in (MAINTENANCE, sql):
        connection.exec_driver_sql(
            batch.replace("@SCHEMA@", '"' + schema + '"'),
            execution_options={"no_parameters": True},
        )
    connection.exec_driver_sql(
        "SELECT pg_catalog.set_config('search_path',%s,true)", (path,)
    )


def upgrade():
    _apply(UPGRADE_SQL)


def downgrade():
    _apply(DOWNGRADE_SQL)
"""
    )


if __name__ == "__main__":
    TARGET.write_text(document(), encoding="utf-8", newline="\n")
