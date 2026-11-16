"""运行期配置：读取 .env 与环境变量。

落盘位置和数据库地址都从这里取，换机器或跑测试时改环境变量即可。
"""

import os
from pathlib import Path

from dotenv import load_dotenv

# 仓库根目录 folio/（本文件在 backend/src/folio_api/ 下）
ROOT_DIR = Path(__file__).resolve().parents[3]

# 先加载 .env，后面的 os.environ 才读得到文件里的值
load_dotenv(ROOT_DIR / ".env")

# 数据目录，默认仓库根的 data/
DATA_DIR = Path(os.environ.get("FOLIO_DATA_DIR") or ROOT_DIR / "data").resolve()

# 论文原文件，按 <doc_id>.pdf 存放
PDF_DIR = DATA_DIR / "pdfs"

# 数据库地址，默认用数据目录下的 SQLite 文件
DATABASE_URL = os.environ.get("FOLIO_DATABASE_URL") or (
    f"sqlite+aiosqlite:///{DATA_DIR / 'folio.db'}"
)
