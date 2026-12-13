"""8大存储目录磁盘统计与强一致清理、测试日志管理、系统全局参数与大模型配置路由。"""

from pathlib import Path
from typing import Dict, Any, Optional

from fastapi import APIRouter, Depends
import httpx
from pydantic import BaseModel
from sqlalchemy.orm import Session

from ..database import get_db
from ..models import User, SystemSetting, LLMConfig, TestLog
from ..core_utils import AppError, ok_response, get_current_user, mask_api_key, format_bj_str, format_bytes
from ..services.storage_cleaner import get_storage_summary, clean_storage_category, clean_single_run_artifacts
from ..services.log_manager import enforce_log_retention

router = APIRouter(tags=["存储清理、日志与系统设置"])


class CleanCategoryIn(BaseModel):
    category: str  # allure_reports / allure_offline / allure_results / logs / screenshots / exports / generated_tests / uploads_readonly / all_temp


class SettingsUpdateIn(BaseModel):
    settings: Dict[str, Any]


class LLMConfigIn(BaseModel):
    name: str
    provider_mode: str = "openai_compat"
    base_url: str = ""
    api_key: Optional[str] = None
    model_name: str = ""
    is_active: bool = False


@router.get("/api/storage/summary")
def storage_summary(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    return ok_response(get_storage_summary(db))


@router.post("/api/storage/clean")
def storage_clean(payload: CleanCategoryIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    try:
        res = clean_storage_category(db, payload.category)
        return ok_response(res, f"已清理 {res['removed_entries']} 个文件/目录，磁盘统计与报告列表已同步刷新")
    except Exception as exc:
        raise AppError(str(exc), code=400)


@router.post("/api/storage/clean-run/{run_id}")
def storage_clean_single_run(
    run_id: int,
    target: str = "allure",
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    try:
        res = clean_single_run_artifacts(db, run_id, target=target)
        return ok_response(res, "目标产物已清理并同步刷新页面状态")
    except Exception as exc:
        raise AppError(str(exc), code=400)


@router.get("/api/logs")
def list_test_logs(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    rows = db.query(TestLog).order_by(TestLog.id.desc()).limit(200).all()
    items = []
    dirty = False
    for lg in rows:
        exists_now = bool(lg.file_exists and Path(lg.file_path).exists())
        if lg.file_exists != exists_now:
            lg.file_exists = exists_now
            dirty = True
        items.append(
            {
                "id": lg.id,
                "test_run_id": lg.test_run_id,
                "run_code": lg.test_run.run_code if lg.test_run else "",
                "case_title": lg.test_run.test_case.title if (lg.test_run and lg.test_run.test_case) else "",
                "status": lg.test_run.status if lg.test_run else "",
                "failure_category": lg.test_run.failure_category if lg.test_run else "none",
                "file_name": Path(lg.file_path).name,
                "file_size_bytes": lg.file_size_bytes if exists_now else 0,
                "file_size_human": format_bytes(lg.file_size_bytes) if exists_now else "0 B",
                "file_exists": exists_now,
                "cleanup_reason": lg.cleanup_reason,
                "created_at": format_bj_str(lg.created_at),
            }
        )
    if dirty:
        db.commit()
    return ok_response(items)


@router.get("/api/settings")
def get_settings(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    rows = (
        db.query(SystemSetting)
        .filter(~SystemSetting.key.in_(["jwt_secret", "v39_log_retention_migrated"]))
        .all()
    )
    return ok_response({r.key: {"value": r.value, "description": r.description} for r in rows})


@router.put("/api/settings")
def update_settings(payload: SettingsUpdateIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    allowed_keys = {
        "max_log_retention",
        "llm_min_interval_sec",
        "llm_max_retries",
        "llm_auto_fallback_offline",
        "single_case_timeout_sec",
        "default_slow_mo_ms",
        "default_cooldown_sec",
    }
    rotated = 0
    for k, v in payload.settings.items():
        if k not in allowed_keys:
            continue
        if k == "max_log_retention":
            val_int = max(5, min(1000, int(v)))
            v = str(val_int)
        row = db.query(SystemSetting).filter(SystemSetting.key == k).first()
        if row:
            row.value = str(v)
        else:
            db.add(SystemSetting(key=k, value=str(v)))
    db.commit()
    if "max_log_retention" in payload.settings:
        rotated = enforce_log_retention(db)
    return ok_response({"rotated_logs": rotated}, f"系统设置已保存（自动滚动清理超限日志 {rotated} 条）")


def _serialize_llm(c: LLMConfig) -> dict:
    return {
        "id": c.id,
        "name": c.name,
        "provider_mode": c.provider_mode,
        "base_url": c.base_url,
        "api_key_masked": mask_api_key(c.api_key),
        "has_api_key": bool((c.api_key or "").strip()),
        "model_name": c.model_name,
        "is_active": c.is_active,
        "updated_at": format_bj_str(c.updated_at),
    }


@router.get("/api/llm-configs")
def list_llm_configs(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    rows = db.query(LLMConfig).order_by(LLMConfig.id.asc()).all()
    return ok_response([_serialize_llm(c) for c in rows])


@router.post("/api/llm-configs")
def create_llm_config(payload: LLMConfigIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    if payload.is_active:
        db.query(LLMConfig).update({LLMConfig.is_active: False})
    cfg = LLMConfig(
        name=payload.name.strip(),
        provider_mode=payload.provider_mode,
        base_url=payload.base_url.strip(),
        api_key=(payload.api_key or "").strip(),
        model_name=payload.model_name.strip(),
        is_active=payload.is_active,
    )
    db.add(cfg)
    db.commit()
    db.refresh(cfg)
    return ok_response(_serialize_llm(cfg), "大模型配置已创建")


@router.put("/api/llm-configs/{cfg_id}")
def update_llm_config(cfg_id: int, payload: LLMConfigIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    cfg = db.query(LLMConfig).filter(LLMConfig.id == cfg_id).first()
    if not cfg:
        raise AppError("大模型配置不存在", code=404)
    if payload.is_active:
        db.query(LLMConfig).update({LLMConfig.is_active: False})
    cfg.name = payload.name.strip()
    cfg.provider_mode = payload.provider_mode
    cfg.base_url = payload.base_url.strip()
    # 仅在前端显式传入非空新 Key 时覆盖（防止脱敏星号覆盖真实密钥）
    if payload.api_key is not None and payload.api_key.strip() and "****" not in payload.api_key:
        cfg.api_key = payload.api_key.strip()
    cfg.model_name = payload.model_name.strip()
    cfg.is_active = payload.is_active
    db.commit()
    db.refresh(cfg)
    return ok_response(_serialize_llm(cfg), "大模型配置已更新")


@router.post("/api/llm-configs/{cfg_id}/activate")
def activate_llm_config(cfg_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    cfg = db.query(LLMConfig).filter(LLMConfig.id == cfg_id).first()
    if not cfg:
        raise AppError("大模型配置不存在", code=404)
    db.query(LLMConfig).update({LLMConfig.is_active: False})
    cfg.is_active = True
    db.commit()
    return ok_response(_serialize_llm(cfg), f"已切换激活模型：{cfg.name}")


@router.post("/api/llm-configs/{cfg_id}/test")
def test_llm_connectivity(cfg_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    cfg = db.query(LLMConfig).filter(LLMConfig.id == cfg_id).first()
    if not cfg:
        raise AppError("大模型配置不存在", code=404)
    if cfg.provider_mode == "mock_offline":
        return ok_response({"latency_ms": 5, "reply": "内置离线智能演示引擎就绪"}, "离线演示引擎连通正常")
    if not cfg.api_key or not cfg.base_url:
        raise AppError("请先填写有效的 Base URL 与 API Key 再测试连通性")
    try:
        import time
        t0 = time.perf_counter()
        endpoint = cfg.base_url.rstrip("/") + "/chat/completions"
        with httpx.Client(timeout=25.0) as http_cli:
            resp = http_cli.post(
                endpoint,
                headers={
                    "Authorization": f"Bearer {cfg.api_key}",
                    "Content-Type": "application/json",
                    "Accept-Encoding": "identity",
                },
                json={
                    "model": cfg.model_name,
                    "messages": [{"role": "user", "content": "请仅回复：OK"}],
                    "max_tokens": 16,
                },
            )
        ms = int((time.perf_counter() - t0) * 1000)
        if resp.status_code >= 400:
            raise RuntimeError(f"HTTP {resp.status_code}：{resp.text[:260]}")
        reply = (resp.json()["choices"][0]["message"]["content"] or "").strip()
        return ok_response({"latency_ms": ms, "reply": reply}, f"模型连通性验证通过（耗时 {ms}ms，返回：{reply}）")
    except Exception as exc:
        raise AppError(f"模型连通性测试失败：{exc}", code=400)
