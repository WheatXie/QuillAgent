"""ORM 基类与约束命名约定。"""

from sqlalchemy import MetaData
from sqlalchemy.orm import DeclarativeBase

# 约束命名约定，Alembic 靠它给索引和外键起稳定名字，迁移才能按名字改
NAMING_CONVENTION = {
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    """所有表模型的基类。"""

    metadata = MetaData(naming_convention=NAMING_CONVENTION)
