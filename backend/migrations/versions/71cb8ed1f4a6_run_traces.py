"""本机研究运行诊断，删除会话时级联清理。"""

import sqlalchemy as sa
from alembic import op

revision = "71cb8ed1f4a6"
down_revision = "f854f0a947c9"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """独立于历史回答和断点，旧数据无需回填。"""
    op.create_table(
        "run_traces",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column(
            "session_id",
            sa.String(32),
            sa.ForeignKey("sessions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("started_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("summary", sa.JSON(), nullable=False),
        sa.Column("nodes", sa.JSON(), nullable=False),
    )
    op.create_index("ix_run_traces_session_started", "run_traces", ["session_id", "started_at"])
    op.create_index("ix_run_traces_started", "run_traces", ["started_at"])


def downgrade() -> None:
    """删除诊断表及其索引，问答、继续研究均保留。"""
    op.drop_table("run_traces")
