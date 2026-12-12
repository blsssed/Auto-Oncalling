"""add absolute expiry to auth sessions

Revision ID: 202612120001
Revises: 202610290001
Create Date: 2026-12-12 00:00:00.000000

已有会话按 30 天绝对有效期回填。迁移不读取运行时配置：历史数据只能使用
一个确定值，当前配置中的 ``auth.session.absoluteDays`` 只影响新会话。
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision = "202612120001"
down_revision: str | None = "202610290001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_BACKFILL_ABSOLUTE_DAYS = 30


def upgrade() -> None:
    with op.batch_alter_table("auth_sessions") as batch_op:
        batch_op.add_column(
            sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True)
        )
    op.execute(
        "UPDATE auth_sessions "
        f"SET expires_at = datetime(created_at, '+{_BACKFILL_ABSOLUTE_DAYS} days') "
        "WHERE expires_at IS NULL"
    )
    # 旧数据没有可比较的空闲基准，统一按创建时间回填，保证迁移结果确定。
    op.execute("UPDATE auth_sessions SET last_seen_at = created_at")
    with op.batch_alter_table("auth_sessions") as batch_op:
        batch_op.alter_column(
            "expires_at",
            existing_type=sa.DateTime(timezone=True),
            nullable=False,
        )


def downgrade() -> None:
    with op.batch_alter_table("auth_sessions") as batch_op:
        batch_op.drop_column("expires_at")
