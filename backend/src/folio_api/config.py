"""运行期路径配置。

所有落盘位置都从这里取，测试或换机器时只改 FOLIO_DATA_DIR 一个环境变量。
"""

import os
from pathlib import Path

# 仓库根目录（folio/），data 与 backend、frontend 平级
ROOT_DIR = Path(__file__).resolve().parents[3]
DATA_DIR = Path(os.environ.get("FOLIO_DATA_DIR", ROOT_DIR / "data")).resolve()
PDF_DIR = DATA_DIR / "pdfs"
DB_PATH = DATA_DIR / "folio.db"
