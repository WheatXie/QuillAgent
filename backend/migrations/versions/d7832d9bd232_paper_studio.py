"""原件、批注和可重排论文稿隔离存储。"""

import sqlalchemy as sa
from alembic import op

revision = "d7832d9bd232"
down_revision = "c62418ecb779"
branch_labels = None
depends_on = None


def _document() -> sa.Column[str]:
    return sa.Column(
        "file_id", sa.String(32), sa.ForeignKey("files.id", ondelete="CASCADE"), primary_key=True
    )


def upgrade() -> None:
    """按需创建工作副本，迁移时不加载现有 PDF。"""
    op.create_table(
        "paper_layers",
        _document(),
        sa.Column("kind", sa.String(16), primary_key=True),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("source_revision", sa.Integer(), nullable=False),
        sa.Column("source_hash", sa.String(64), nullable=False),
        sa.Column("page_count", sa.Integer(), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("changed_by", sa.String(16), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("lease", sa.String(64)),
        sa.Column("lease_until", sa.DateTime()),
        sa.Column("proposal", sa.JSON()),
    )
    op.create_table(
        "paper_history",
        _document(),
        sa.Column("kind", sa.String(16), primary_key=True),
        sa.Column("version", sa.Integer(), primary_key=True),
        sa.Column("changed_by", sa.String(16), nullable=False),
        sa.Column("snapshot", sa.LargeBinary(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    op.create_table(
        "draft_vectors",
        _document(),
        sa.Column("fingerprint", sa.String(64), primary_key=True),
        sa.Column("vector", sa.LargeBinary(), nullable=False),
    )


def downgrade() -> None:
    """只移除新建的三个表。"""
    op.drop_table("draft_vectors")
    op.drop_table("paper_history")
    op.drop_table("paper_layers")
