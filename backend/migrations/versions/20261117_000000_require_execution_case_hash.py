"""Require a nonblank case hash for each execution."""

import sqlalchemy as sa
from alembic import op

revision = "20261117_000000"
down_revision = "20261116_000000"
branch_labels = None
depends_on = None


NONBLANK = "case_hash ~ '[^[:space:]]'"


def upgrade() -> None:
    # Hold the DDL lock through the preflight so no old writer can race it.
    op.execute("LOCK TABLE executions IN ACCESS EXCLUSIVE MODE")
    invalid = (
        op.get_bind()
        .execute(
            sa.text(
                f"SELECT EXISTS (SELECT 1 FROM executions WHERE ({NONBLANK}) IS NOT TRUE)"
            )
        )
        .scalar_one()
    )
    if invalid:
        raise RuntimeError(
            "Cannot require executions.case_hash: resolve null or blank CASE_HASH values before upgrading."
        )

    op.alter_column(
        "executions", "case_hash", existing_type=sa.String(64), nullable=False
    )
    op.create_check_constraint("case_hash_nonblank", "executions", NONBLANK)


def downgrade() -> None:
    op.drop_constraint("case_hash_nonblank", "executions", type_="check")
    op.alter_column(
        "executions", "case_hash", existing_type=sa.String(64), nullable=True
    )
