"""Indexes for the incident list (M1-255).

Every incident list request (``GET /incidents``: the dashboard, the
Incidents page) runs two statements over a workspace's incidents: its page,
ordered by ``updated_at`` then ``created_at``, newest first, with a limit,
and one count grouped by status and severity. The table had no index for
either, so both read the whole table. ``ix_incidents_org_updated_created``
gives the rows in the page's order, so the page stops reading once it is
full; ``ix_incidents_org_status_severity`` holds every column the count
reads, so the count reads the index alone.

The upgrade only creates the two indexes and changes no row. On PostgreSQL
the first ``CREATE INDEX`` locks the table against writes (reads go on)
until the upgrade commits, as the earlier index migrations do: both
indexes and the revision are written in one transaction. While the
upgrade waits for that lock, writes that arrive after it wait behind it.

The downgrade drops the two indexes.

Revision ID: 66f330764b86
Revises: 89d04b399d90
"""

from __future__ import annotations

from typing import Sequence, Union

from alembic import op

revision: str = "66f330764b86"
down_revision: Union[str, Sequence[str], None] = "89d04b399d90"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

INDEXES = {
    "ix_incidents_org_updated_created": ["org_id", "updated_at", "created_at"],
    "ix_incidents_org_status_severity": ["org_id", "status", "severity"],
}


def upgrade() -> None:
    for name, columns in INDEXES.items():
        op.create_index(name, "incidents", columns)


def downgrade() -> None:
    for name in reversed(INDEXES):
        op.drop_index(name, table_name="incidents")
