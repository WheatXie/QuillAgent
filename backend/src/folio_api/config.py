"""运行期路径配置。

所有落盘位置都从这里取，测试或换机器时只改 FOLIO_DATA_DIR 一个环境变量，
业务代码里不出现任何硬编码路径。
"""

import os
from pathlib import Path

# 仓库根目录（folio/）。本文件在 backend/src/folio_api/ 下，
# 往上数三层正好到仓库根，data、backend、frontend 是平级目录。
ROOT_DIR = Path(__file__).resolve().parents[3]

# 数据目录。默认仓库根的 data/，可用环境变量覆盖：
# 跑测试时指到临时目录，就不会污染开发库里已有的项目与论文
DATA_DIR = Path(os.environ.get("FOLIO_DATA_DIR", ROOT_DIR / "data")).resolve()

# 论文原文件按 <doc_id>.pdf 命名放在这里，数据库只记路径和元数据
PDF_DIR = DATA_DIR / "pdfs"

# 单文件 SQLite 库，与 pdfs 同级，整个 data 目录可整体搬走
DB_PATH = DATA_DIR / "folio.db"
