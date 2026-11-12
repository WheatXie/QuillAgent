"""运行期路径配置。

落盘位置都从这里取，换机器或跑测试时用 FOLIO_DATA_DIR 覆盖数据目录。
"""

import os
from pathlib import Path

# 仓库根目录 folio/（本文件在 backend/src/folio_api/ 下）
ROOT_DIR = Path(__file__).resolve().parents[3]

# 数据目录，默认仓库根的 data/
DATA_DIR = Path(os.environ.get("FOLIO_DATA_DIR", ROOT_DIR / "data")).resolve()

# 论文原文件，按 <doc_id>.pdf 存放
PDF_DIR = DATA_DIR / "pdfs"

# SQLite 库文件
DB_PATH = DATA_DIR / "folio.db"
