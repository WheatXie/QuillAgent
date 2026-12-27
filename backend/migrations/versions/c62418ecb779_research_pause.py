"""保存未结束研究的稳定步骤。"""

import sqlalchemy as sa
from alembic import op

revision = "c62418ecb779"
down_revision = "badc9423a60d"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """旧数据无需回填。"""
    op.create_table(
        "research_pauses",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column(
            "session_id",
            sa.String(32),
            sa.ForeignKey("sessions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("file_id", sa.String(32), sa.ForeignKey("files.id", ondelete="CASCADE")),
        sa.Column("question", sa.Text(), nullable=False),
        sa.Column("effort", sa.String(16), nullable=False),
        sa.Column("stamp", sa.String(64), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_research_pauses_session_id", "research_pauses", ["session_id"])


def downgrade() -> None:
    """移除中断点，已提交的问答不受影响。"""
    op.drop_table("research_pauses")
