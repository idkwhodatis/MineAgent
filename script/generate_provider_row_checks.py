"""Freeze the 032h provider checks from the pinned 032g SQL sources."""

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
    if name == "mineagent_rd_workflow_submission_check":
        sql = oe.base.replace_once(
            sql,
            "cfg_sha:=mineagent_execution_metadata_sha(cfg);",
            "cfg_sha:=CASE WHEN "
            + rd.prior.run_guard("r", "cfg", workflow_only=True)
            + " THEN r.request_sha256 ELSE mineagent_execution_metadata_sha(cfg) END;",
        )
    return sql


def preflight(direction):
    # The OE probe already pins the entire shared function closure, including
    # the three RD readers. Check both sets before replacing either one.
    sql = oe.render_preflight_sql(direction)
    for name in rd.prior.SOURCES:
        if rd.original(name) != oe.original(name):
            raise ValueError("Predecessor definitions disagree: " + name)
    if direction == "downgrade":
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


def payload(direction):
    if direction == "upgrade":
        statements = [
            f"ALTER TABLE @SCHEMA@.research_runs ADD CONSTRAINT {RD_CHECK} CHECK ({RD_EXPRESSION});",
            oe.render_upgrade_sql(),
            *(rd_reader(n) for n in rd.CHANGED),
        ]
    else:
        statements = [
            *(rd.original(n) for n in rd.CHANGED),
            oe.render_downgrade_sql(),
            f"ALTER TABLE @SCHEMA@.research_runs DROP CONSTRAINT {RD_CHECK};",
        ]
    return "\n".join(statements)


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
