"""步骤实验默认关闭，老消息没有可用于反馈的工具回执。"""

import sqlalchemy as sa
from alembic import op

revision = "14e63a5f28c1"
down_revision = "9ca26f019e41"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("projects", sa.Column("procedures", sa.JSON(none_as_null=True)))
    op.add_column("messages", sa.Column("procedure_receipt", sa.JSON(none_as_null=True)))


def downgrade() -> None:
    op.drop_column("messages", "procedure_receipt")
    op.drop_column("projects", "procedures")
