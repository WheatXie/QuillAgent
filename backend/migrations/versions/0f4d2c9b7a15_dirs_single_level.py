"""文件夹去掉层级与软删，只留项目下一层

Revision ID: 0f4d2c9b7a15
Revises: de9682e1ecf4
Create Date: 2026-11-25 12:05:00.000000

接口早就只支持一层：parent_id 永远为空，dir_parts 的逐级拼接是死代码。
文件夹也没有撤回入口，deleted_at 只让行永久留在表里，所以两列一起删。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0f4d2c9b7a15"
down_revision: str | Sequence[str] | None = "de9682e1ecf4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """删掉 dirs.parent_id 与其索引，再删 dirs.deleted_at。"""
    with op.batch_alter_table("dirs", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_dirs_parent_id"))
        batch_op.drop_column("parent_id")
        batch_op.drop_column("deleted_at")


def downgrade() -> None:
    """把两列加回去，重建父目录索引。已删的文件夹层级恢复不了。"""
    with op.batch_alter_table("dirs", schema=None) as batch_op:
        batch_op.add_column(sa.Column("deleted_at", sa.DateTime(), nullable=True))
        batch_op.add_column(sa.Column("parent_id", sa.String(length=32), nullable=True))
        batch_op.create_index(batch_op.f("ix_dirs_parent_id"), ["parent_id"], unique=False)
        batch_op.create_foreign_key(
            batch_op.f("fk_dirs_parent_id_dirs"),
            "dirs",
            ["parent_id"],
            ["id"],
            ondelete="CASCADE",
        )
