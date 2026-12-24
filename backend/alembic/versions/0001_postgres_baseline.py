"""PostgreSQL baseline

Creates the full schema, legacy tables included, as it stood at MySQL revision
194da953f1d2. The MySQL migrations are kept in alembic/legacy_mysql/ for
reference and are not run.

Revision ID: 0001_postgres_baseline
Revises:
"""
from pathlib import Path
from typing import Sequence, Union

from alembic import op

revision: str = "0001_postgres_baseline"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    sql = (Path(__file__).parent.parent / "baseline.sql").read_text(encoding="utf-8")
    op.get_bind().exec_driver_sql(sql)


def downgrade() -> None:
    raise NotImplementedError("The baseline cannot be downgraded; drop the database instead.")
