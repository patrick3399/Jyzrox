"""subscriptions: a Pixiv author subscription stores its account as ``user:{id}``

Revision ID: 0040
Revises: 0039
Create Date: 2026-12-04

The author-collection gallery is keyed ``user:{id}``; subscriptions stored the
bare id (author page, or written back by a sync) or nothing (added by URL), so
an account lookup never matched them. Data only: no schema change, so
db/init.sql is unaffected.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0040"
down_revision: str | None = "0039"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Same pattern as plugins.builtin.pixiv.source._PIXIV_USER_RE. op.execute wraps
# the string in text(), where ":name" is a bind parameter: no "(?:" here.
_AUTHOR_URL = r"pixiv\.net/(en/)?users/[0-9]+"
# Only applied to URLs matching _AUTHOR_URL, so the first "users/<digits>" is the author.
_AUTHOR_ID = r"users/([0-9]+)"


def upgrade() -> None:
    op.execute(
        "UPDATE subscriptions "
        f"SET source_id = 'user:' || substring(url from '{_AUTHOR_ID}') "
        "WHERE source = 'pixiv' "
        f"AND url ~ '{_AUTHOR_URL}' "
        "AND (source_id IS NULL OR source_id ~ '^[0-9]+$')"
    )


def downgrade() -> None:
    op.execute(
        "UPDATE subscriptions SET source_id = substring(source_id from 6) "
        "WHERE source = 'pixiv' AND source_id LIKE 'user:%'"
    )
