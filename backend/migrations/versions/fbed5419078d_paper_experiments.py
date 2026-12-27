"""独立存储可复查的论文指标复算与小样本验证。"""

import sqlalchemy as sa
from alembic import op

revision = "fbed5419078d"
down_revision = "71cb8ed1f4a6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """实验随原文永久删除，重解析保留记录以便核对旧版本。"""
    op.create_table(
        "paper_experiments",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column(
            "file_id", sa.String(32), sa.ForeignKey("files.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column("snapshot", sa.JSON(), nullable=False),
        sa.Column("result", sa.JSON(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("approved_at", sa.DateTime(), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    op.create_index(
        "ix_paper_experiments_file_created", "paper_experiments", ["file_id", "created_at"]
    )


def downgrade() -> None:
    """只移除实验表及索引，保留文件、对话与运行记录。"""
    op.drop_table("paper_experiments")
