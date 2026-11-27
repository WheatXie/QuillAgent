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

# 项目根目录，一个项目一个子目录，里面是用户可见的文件与文件夹
PROJECTS_DIR = Path(os.environ.get("FOLIO_PROJECTS_DIR") or DATA_DIR / "projects").resolve()

# 解析产物，按 <file_id> 分目录，用户看不见
DERIVED_DIR = DATA_DIR / "derived"

# 删除待确认的文件挪到这里，撤回窗口过后才真删
TRASH_DIR = DATA_DIR / "trash"

# 解析服务地址，MinerU 原生进程默认跑在 8010
PARSER_URL = os.environ.get("FOLIO_PARSER_URL") or "http://127.0.0.1:8010"

# 数据库地址，留空即回退到数据目录下的 SQLite 文件；填 postgresql+asyncpg:// 才走 PostgreSQL
DATABASE_URL = os.environ.get("FOLIO_DATABASE_URL") or (
    f"sqlite+aiosqlite:///{DATA_DIR / 'folio.db'}"
)

# SQLite 独有的连接级 PRAGMA 只在它上面执行，PostgreSQL 不认识这些语句
DATABASE_IS_SQLITE = DATABASE_URL.startswith("sqlite")
