"""The app processes that run AI sessions, and which one runs each session
(M1-270).

``app_processes`` holds one row per app process that runs AI sessions: its
id, its kind, when it started and when it was last seen, written with the
database's clock every few seconds. ``sessions.runner_id`` holds the id of
the process that runs the session. A starting process then stops only the
sessions whose process is gone, instead of every active session.

The upgrade creates the table and adds the nullable column, without a
default, so every existing session has none recorded and is treated as
before. It changes no row. On PostgreSQL adding a nullable column without a
default changes only the catalog, not the rows, but it takes the sessions
table's ACCESS EXCLUSIVE lock until the upgrade commits, which is right
after: it waits for transactions already using the table to end, and
statements on the table that arrive meanwhile wait behind it. No index is
built, so no statement reads the table: the release reads the sessions of
one workspace in the two live statuses through the existing
``ix_sessions_org_status_queued`` (org_id, status, queued_at).

The downgrade drops the column, the same way, and then the table.

Revision ID: 09b7b422d190
Revises: 66f330764b86
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "09b7b422d190"
down_revision: Union[str, Sequence[str], None] = "66f330764b86"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "app_processes",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.String(length=20), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.add_column("sessions", sa.Column("runner_id", sa.Uuid(), nullable=True))


def downgrade() -> None:
    op.drop_column("sessions", "runner_id")
    op.drop_table("app_processes")
