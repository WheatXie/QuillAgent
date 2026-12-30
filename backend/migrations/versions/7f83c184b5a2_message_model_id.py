"""保留回答使用的请求模型，旧消息的模型未知。"""

import sqlalchemy as sa
from alembic import op

revision = "7f83c184b5a2"
down_revision = "14e63a5f28c1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("messages", sa.Column("model_id", sa.String(200), nullable=True))


def downgrade() -> None:
    op.drop_column("messages", "model_id")
