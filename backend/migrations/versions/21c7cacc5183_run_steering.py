"""运行中追加的用户输入独立存储，旧运行没有待投递内容。"""

import sqlalchemy as sa
from alembic import op

revision = "21c7cacc5183"
down_revision = "fbed5419078d"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "run_steering",
        sa.Column("run_id", sa.String(32), primary_key=True),
        sa.Column("sequence", sa.Integer(), primary_key=True),
        sa.Column(
            "session_id",
            sa.String(32),
            sa.ForeignKey("sessions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "pause_id",
            sa.String(32),
            sa.ForeignKey("research_pauses.id", ondelete="SET NULL", onupdate="CASCADE"),
        ),
        sa.Column("client_id", sa.String(64), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("step", sa.Integer()),
        sa.Column("applied_at", sa.DateTime()),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("run_id", "client_id"),
    )
    op.create_index("ix_run_steering_pause_id", "run_steering", ["pause_id"])


def downgrade() -> None:
    op.drop_table("run_steering")
