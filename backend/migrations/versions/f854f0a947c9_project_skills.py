"""项目内可选的研究、批注与编辑指引。"""

import sqlalchemy as sa
from alembic import op

revision = "f854f0a947c9"
down_revision = "d7832d9bd232"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """仅存储用户决定启用的配置；旧项目不新增默认指令。"""
    op.create_table(
        "project_skills",
        sa.Column(
            "project_id",
            sa.String(32),
            sa.ForeignKey("projects.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("items", sa.JSON(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )


def downgrade() -> None:
    """移除配置表，保留已生成的历史答复与文稿。"""
    op.drop_table("project_skills")
