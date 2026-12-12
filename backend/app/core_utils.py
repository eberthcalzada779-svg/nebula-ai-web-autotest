"""平台通用安全工具、统一 API 响应封装、无状态 JWT 认证与全局异常定义。"""

import hashlib
import hmac
import secrets
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from typing import Any, Optional, Dict
import urllib.request

import jwt
from fastapi import Depends, Header
from sqlalchemy.orm import Session

from .database import get_db
from .models import User, SystemSetting

BJ_TZ = timezone(timedelta(hours=8))
JWT_ALGORITHM = "HS256"
JWT_EXPIRE_HOURS = 24 * 7

# 网络权威北京时间与本机系统时钟的校准偏移秒数（解决本机时钟偏差 8 小时问题）
_BJ_OFFSET_SEC: float = 0.0


def sync_network_bj_offset() -> float:
    """启动时尝试通过网络授时接口校准东八区北京时间偏移量（断网则自动保持 0 偏移）。"""
    global _BJ_OFFSET_SEC
    for url in ("https://www.baidu.com", "https://www.qq.com"):
        try:
            req = urllib.request.Request(url, method="HEAD")
            with urllib.request.urlopen(req, timeout=2.5) as resp:
                date_hdr = resp.headers.get("Date")
                if date_hdr:
                    net_utc = parsedate_to_datetime(date_hdr)
                    local_utc = datetime.now(timezone.utc)
                    diff = (net_utc - local_utc).total_seconds()
                    # 仅当偏差大于 10 秒时启用网络偏移校准
                    _BJ_OFFSET_SEC = diff if abs(diff) > 10 else 0.0
                    return _BJ_OFFSET_SEC
        except Exception:
            continue
    return _BJ_OFFSET_SEC


def now_bj_datetime() -> datetime:
    """返回经过网络授时校准后的东八区北京时间（无 tzinfo，兼容 SQLite）。"""
    calibrated_utc = datetime.now(timezone.utc) + timedelta(seconds=_BJ_OFFSET_SEC)
    return calibrated_utc.astimezone(BJ_TZ).replace(tzinfo=None)


def now_bj_str(fmt: str = "%Y-%m-%d %H:%M:%S") -> str:
    """返回经过网络授时校准后的北京时间格式化字符串。"""
    return now_bj_datetime().strftime(fmt)


class AppError(Exception):
    """业务统一异常，由全局异常处理器转换为标准 {code, message, data} 响应。"""

    def __init__(self, message: str, code: int = 400, http_status: int = 200, data: Any = None):
        super().__init__(message)
        self.message = message
        self.code = code
        self.http_status = http_status
        self.data = data


def ok_response(data: Any = None, message: str = "操作成功") -> Dict[str, Any]:
    """统一成功响应格式。"""
    return {"code": 0, "message": message, "data": data}


def err_response(message: str, code: int = 400, data: Any = None) -> Dict[str, Any]:
    """统一失败响应格式。"""
    return {"code": code, "message": message, "data": data}


def hash_password(raw_password: str) -> str:
    """使用 PBKDF2-HMAC-SHA256 加随机盐哈希密码。"""
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", raw_password.encode("utf-8"), salt.encode("utf-8"), 120000).hex()
    return f"pbkdf2_sha256${salt}${digest}"


def verify_password(raw_password: str, stored_hash: str) -> bool:
    """校验用户明文密码与哈希值。"""
    try:
        scheme, salt, expected = stored_hash.split("$", 2)
        if scheme != "pbkdf2_sha256":
            return False
        actual = hashlib.pbkdf2_hmac("sha256", raw_password.encode("utf-8"), salt.encode("utf-8"), 120000).hex()
        return hmac.compare_digest(actual, expected)
    except Exception:
        return False


def mask_api_key(api_key: Optional[str]) -> str:
    """对大模型 API Key 进行界面脱敏，防止明文泄露。"""
    if not api_key:
        return ""
    s = api_key.strip()
    if len(s) <= 8:
        return "*" * len(s)
    return f"{s[:4]}{'*' * min(12, len(s) - 8)}{s[-4:]}"


def get_or_create_jwt_secret(db: Session) -> str:
    """从 SQLite system_settings 读取持久化 JWT 密钥，确保后端重启登录态不失效。"""
    row = db.query(SystemSetting).filter(SystemSetting.key == "jwt_secret").first()
    if row and row.value:
        return row.value
    secret = secrets.token_urlsafe(48)
    row = SystemSetting(key="jwt_secret", value=secret, description="平台 JWT 无状态认证持久化签名密钥")
    db.add(row)
    db.commit()
    return secret


def create_access_token(db: Session, user: User) -> str:
    """签发无状态 JWT Token。"""
    secret = get_or_create_jwt_secret(db)
    now_utc = datetime.now(timezone.utc)
    payload = {
        "sub": str(user.id),
        "username": user.username,
        "role": user.role,
        "iat": int(now_utc.timestamp()),
        "exp": int((now_utc + timedelta(hours=JWT_EXPIRE_HOURS)).timestamp()),
    }
    return jwt.encode(payload, secret, algorithm=JWT_ALGORITHM)


def get_current_user(
    authorization: Optional[str] = Header(default=None),
    token: Optional[str] = None,
    db: Session = Depends(get_db),
) -> User:
    """FastAPI 鉴权依赖：优先解析 Authorization: Bearer，兼容 SSE/下载链接 query token。"""
    raw_token = None
    if authorization and authorization.lower().startswith("bearer "):
        raw_token = authorization.split(" ", 1)[1].strip()
    elif token:
        raw_token = token.strip()

    if not raw_token:
        raise AppError("未登录或登录令牌缺失，请先登录平台", code=401, http_status=401)

    secret = get_or_create_jwt_secret(db)
    try:
        payload = jwt.decode(raw_token, secret, algorithms=[JWT_ALGORITHM])
        user_id = int(payload.get("sub", 0))
    except jwt.ExpiredSignatureError:
        raise AppError("登录令牌已过期，请重新登录", code=401, http_status=401)
    except Exception:
        raise AppError("无效的登录令牌，请重新登录", code=401, http_status=401)

    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        raise AppError("用户不存在或已被移除", code=401, http_status=401)
    return user


def get_setting_int(db: Session, key: str, default: int) -> int:
    """安全读取整数系统参数。"""
    row = db.query(SystemSetting).filter(SystemSetting.key == key).first()
    if not row:
        return default
    try:
        return int(float(row.value))
    except Exception:
        return default


def get_setting_float(db: Session, key: str, default: float) -> float:
    """安全读取浮点系统参数。"""
    row = db.query(SystemSetting).filter(SystemSetting.key == key).first()
    if not row:
        return default
    try:
        return float(row.value)
    except Exception:
        return default


def get_setting_bool(db: Session, key: str, default: bool) -> bool:
    """安全读取布尔系统参数。"""
    row = db.query(SystemSetting).filter(SystemSetting.key == key).first()
    if not row:
        return default
    return str(row.value).strip().lower() in {"1", "true", "yes", "on"}


def format_bytes(size_bytes: int) -> str:
    """将字节数转换为可读中文/国际单位字符串。"""
    if size_bytes < 1024:
        return f"{size_bytes} B"
    if size_bytes < 1024 * 1024:
        return f"{size_bytes / 1024:.2f} KB"
    if size_bytes < 1024 * 1024 * 1024:
        return f"{size_bytes / (1024 * 1024):.2f} MB"
    return f"{size_bytes / (1024 * 1024 * 1024):.2f} GB"


def format_bj_str(dt: Optional[datetime]) -> str:
    """统一格式化时间为 YYYY-MM-DD HH:MM:SS 字符串。"""
    if not dt:
        return ""
    return dt.strftime("%Y-%m-%d %H:%M:%S")
