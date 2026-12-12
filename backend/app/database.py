"""SQLite 数据库连接与会话管理（开启 WAL 模式提升并发读稳定性）。"""

from typing import Generator
from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import sessionmaker, declarative_base, Session

from .config import SQLITE_DB_PATH, ensure_directories

ensure_directories()

DATABASE_URL = f"sqlite:///{SQLITE_DB_PATH.as_posix()}"

engine = create_engine(
    DATABASE_URL,
    connect_args={"check_same_thread": False, "timeout": 30},
    future=True,
)


@event.listens_for(engine, "connect")
def _set_sqlite_pragma(dbapi_connection, connection_record) -> None:
    """启用外键约束与 WAL 日志模式，避免轮询与写入锁冲突。"""
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA journal_mode=WAL;")
    cursor.execute("PRAGMA foreign_keys=ON;")
    cursor.execute("PRAGMA synchronous=NORMAL;")
    cursor.close()


SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine, future=True)
Base = declarative_base()


def ensure_schema_migrations() -> None:
    """平滑兼容旧版 SQLite 数据库：自动补齐新增可选列，保持 11 张核心表结构零破坏升级。"""
    with engine.begin() as conn:
        cols = {row[1] for row in conn.execute(text("PRAGMA table_info(projects)")).fetchall()}
        if cols and "health_check_path" not in cols:
            conn.execute(text("ALTER TABLE projects ADD COLUMN health_check_path VARCHAR(255) NOT NULL DEFAULT ''"))


# 导入即幂等迁移，确保任何独立脚本或单测访问 SessionLocal 时列结构始终最新
ensure_schema_migrations()


def get_db() -> Generator[Session, None, None]:
    """FastAPI 依赖注入：提供请求级数据库会话并确保安全关闭。"""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
