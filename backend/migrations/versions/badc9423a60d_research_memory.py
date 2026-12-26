"""会话可编辑的研究偏好，以及每轮实际带入的历史记录索引。"""

import sqlalchemy as sa
from alembic import op

revision = "badc9423a60d"
down_revision = "9c3e5f8a2b14"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """旧会话保留原文，空配置按默认行为处理。"""
    op.add_column("sessions", sa.Column("memory", sa.JSON(), nullable=True))
    op.add_column("messages", sa.Column("research_context", sa.JSON(), nullable=True))


def downgrade() -> None:
    """只移除偏好与统计，保留每轮原始问答。"""
    op.drop_column("messages", "research_context")
    op.drop_column("sessions", "memory")
