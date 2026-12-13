"""SQLite 数据库连接与会话管理（开启 WAL 模式提升并发读稳定性）。"""

from datetime import datetime, timedelta, timezone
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
    """平滑兼容旧版 SQLite 数据库：自动补齐新增可选列并平滑升级默认配置，保持 11 张核心表结构零破坏升级。"""
    with engine.begin() as conn:
        cols = {row[1] for row in conn.execute(text("PRAGMA table_info(projects)")).fetchall()}
        if cols:
            if "health_check_path" not in cols:
                conn.execute(text("ALTER TABLE projects ADD COLUMN health_check_path VARCHAR(255) NOT NULL DEFAULT ''"))
            if "test_account_user" not in cols:
                conn.execute(text("ALTER TABLE projects ADD COLUMN test_account_user VARCHAR(128) NOT NULL DEFAULT ''"))
            if "test_account_password" not in cols:
                conn.execute(text("ALTER TABLE projects ADD COLUMN test_account_password VARCHAR(256) NOT NULL DEFAULT ''"))

        has_settings = conn.execute(
            text("SELECT 1 FROM sqlite_master WHERE type='table' AND name='system_settings'")
        ).fetchone()
        if has_settings:
            migrated = conn.execute(
                text("SELECT value FROM system_settings WHERE key='v39_log_retention_migrated'")
            ).fetchone()
            if migrated is None:
                row = conn.execute(
                    text("SELECT value FROM system_settings WHERE key='max_log_retention'")
                ).fetchone()
                if row is not None:
                    if str(row[0]).strip() == "50":
                        conn.execute(
                            text(
                                "UPDATE system_settings "
                                "SET value='300', description='测试日志最大保存条数上限（支持 5~1000 自定义）' "
                                "WHERE key='max_log_retention' AND value='50'"
                            )
                        )
                    bj_now = datetime.now(timezone(timedelta(hours=8))).replace(tzinfo=None)
                    conn.execute(
                        text(
                            "INSERT OR IGNORE INTO system_settings (key, value, description, updated_at) "
                            "VALUES (:k, :v, :d, :u)"
                        ),
                        {
                            "k": "v39_log_retention_migrated",
                            "v": "1",
                            "d": "内部一次性迁移标记：V3.9 默认日志上限迁移",
                            "u": bj_now,
                        },
                    )


# 导入即幂等迁移，确保任何独立脚本或单测访问 SessionLocal 时列结构始终最新
ensure_schema_migrations()


def get_db() -> Generator[Session, None, None]:
    """FastAPI 依赖注入：提供请求级数据库会话并确保安全关闭。"""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
