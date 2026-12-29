"""项目约定只从迁移后的用户声明产生，不从旧对话回填。"""

import sqlalchemy as sa
from alembic import op

revision = "81afc0b3d720"
down_revision = "21c7cacc5183"
branch_labels = None
depends_on = None


def upgrade() -> None:
    gate = op.create_table(
        "memory_gate",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
    )
    op.bulk_insert(gate, [{"id": 1, "enabled": True, "version": 0}])
    op.add_column(
        "projects",
        sa.Column("memory_enabled", sa.Boolean(), server_default=sa.true(), nullable=False),
    )
    op.add_column(
        "projects", sa.Column("memory_version", sa.Integer(), server_default="0", nullable=False)
    )
    op.add_column(
        "sessions", sa.Column("memory_epoch", sa.Integer(), server_default="0", nullable=False)
    )
    op.add_column(
        "messages",
        sa.Column("memory_excluded", sa.Boolean(), server_default=sa.false(), nullable=False),
    )
    op.create_table(
        "project_agreements",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column(
            "project_id",
            sa.String(32),
            sa.ForeignKey("projects.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("key", sa.String(32), nullable=False),
        sa.Column("value", sa.String(32), nullable=False),
        sa.Column("confirmed", sa.Boolean(), nullable=False),
        sa.Column("session_id", sa.String(32), sa.ForeignKey("sessions.id", ondelete="CASCADE")),
        sa.Column("message_id", sa.String(32), sa.ForeignKey("messages.id", ondelete="CASCADE")),
        sa.Column("file_id", sa.String(32), sa.ForeignKey("files.id", ondelete="CASCADE")),
        sa.Column("file_revision", sa.Integer()),
        sa.Column("file_hash", sa.String(64)),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_project_agreements_project_id", "project_agreements", ["project_id"])


def downgrade() -> None:
    op.drop_table("project_agreements")
    op.drop_column("messages", "memory_excluded")
    op.drop_column("sessions", "memory_epoch")
    op.drop_column("projects", "memory_version")
    op.drop_column("projects", "memory_enabled")
    op.drop_table("memory_gate")
