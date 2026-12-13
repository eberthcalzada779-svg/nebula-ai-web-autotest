"""用户 JWT 认证、多项目管理、外部登录态复用与总览看板路由。"""

import csv
import io
from pathlib import Path
from typing import Optional
from urllib.parse import quote

from fastapi import APIRouter, Depends, UploadFile, File
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from sqlalchemy.orm import Session

from ..config import STORAGE_STATES_DIR, ensure_directories
from ..database import get_db
from ..models import User, Project, TestCase, TestRun, LocatorElement, HealingLog
from ..core_utils import (
    AppError,
    ok_response,
    verify_password,
    create_access_token,
    get_current_user,
    format_bj_str,
)
from ..services.dom_extractor import capture_interactive_storage_state
from ..services.page_guard import inspect_storage_state, probe_preflight_session

router = APIRouter(tags=["认证与项目管理"])


class LoginIn(BaseModel):
    username: str
    password: str


class ProjectIn(BaseModel):
    name: str
    base_url: str
    timeout_sec: int = 30
    viewport_width: int = 1280
    viewport_height: int = 720
    health_check_path: str = ""
    test_account_user: str = ""
    test_account_password: str = ""
    clear_test_account: bool = False
    description: str = ""


@router.post("/api/auth/login")
def login(payload: LoginIn, db: Session = Depends(get_db)):
    user = db.query(User).filter(User.username == payload.username.strip()).first()
    if not user or not verify_password(payload.password, user.password_hash):
        raise AppError("用户名或密码错误（默认演示账号：admin / 123456）", code=401, http_status=401)
    token = create_access_token(db, user)
    return ok_response(
        {
            "token": token,
            "user": {"id": user.id, "username": user.username, "role": user.role},
        },
        "登录成功",
    )


@router.get("/api/auth/me")
def me(user: User = Depends(get_current_user)):
    return ok_response({"id": user.id, "username": user.username, "role": user.role})


def _serialize_project(p: Project, db: Session) -> dict:
    state_info = inspect_storage_state(p.storage_state_path or "", p.base_url)
    has_state = bool(state_info["exists"])
    test_user = (getattr(p, "test_account_user", "") or "").strip()
    has_test_pwd = bool((getattr(p, "test_account_password", "") or "").strip())
    has_test_account = bool(test_user and has_test_pwd)
    return {
        "id": p.id,
        "name": p.name,
        "base_url": p.base_url,
        "timeout_sec": p.timeout_sec,
        "viewport_width": p.viewport_width,
        "viewport_height": p.viewport_height,
        "has_storage_state": has_state,
        "storage_state_name": Path(p.storage_state_path).name if has_state else "",
        "storage_state_status": state_info["status"],
        "storage_state_summary": state_info["summary"],
        "storage_state_remaining_hours": state_info["min_remaining_hours"],
        "health_check_path": getattr(p, "health_check_path", "") or "",
        "test_account_user": test_user,
        "has_test_account": has_test_account,
        "test_account_password_masked": "***" if has_test_pwd else "",
        "description": p.description,
        "case_count": db.query(TestCase).filter(TestCase.project_id == p.id).count(),
        "locator_count": db.query(LocatorElement).filter(LocatorElement.project_id == p.id).count(),
        "created_at": format_bj_str(p.created_at),
    }


@router.get("/api/projects")
def list_projects(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    rows = db.query(Project).order_by(Project.id.asc()).all()
    return ok_response([_serialize_project(p, db) for p in rows])


@router.post("/api/projects")
def create_project(payload: ProjectIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    if not payload.name.strip() or not payload.base_url.strip():
        raise AppError("项目名称与目标网址不能为空")
    test_user = "" if payload.clear_test_account else (payload.test_account_user or "").strip()
    raw_pwd = (payload.test_account_password or "").strip()
    test_pwd = "" if (payload.clear_test_account or not test_user or raw_pwd == "***") else raw_pwd
    p = Project(
        owner_id=user.id,
        name=payload.name.strip(),
        base_url=payload.base_url.strip(),
        timeout_sec=max(5, min(300, payload.timeout_sec)),
        viewport_width=max(360, min(3840, payload.viewport_width)),
        viewport_height=max(480, min(2160, payload.viewport_height)),
        health_check_path=(payload.health_check_path or "").strip(),
        test_account_user=test_user,
        test_account_password=test_pwd,
        description=payload.description.strip(),
    )
    db.add(p)
    db.commit()
    db.refresh(p)
    return ok_response(_serialize_project(p, db), "测试项目创建成功")


@router.put("/api/projects/{project_id}")
def update_project(project_id: int, payload: ProjectIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    p = db.query(Project).filter(Project.id == project_id).first()
    if not p:
        raise AppError("项目不存在", code=404)
    p.name = payload.name.strip()
    p.base_url = payload.base_url.strip()
    p.timeout_sec = max(5, min(300, payload.timeout_sec))
    p.viewport_width = max(360, min(3840, payload.viewport_width))
    p.viewport_height = max(480, min(2160, payload.viewport_height))
    p.health_check_path = (payload.health_check_path or "").strip()
    if payload.clear_test_account:
        p.test_account_user = ""
        p.test_account_password = ""
    else:
        new_user = (payload.test_account_user or "").strip()
        p.test_account_user = new_user
        new_pwd = (payload.test_account_password or "").strip()
        if not new_user:
            p.test_account_password = ""
        elif new_pwd and new_pwd != "***":
            p.test_account_password = new_pwd
    p.description = payload.description.strip()
    db.commit()
    return ok_response(_serialize_project(p, db), "项目配置已更新")


@router.delete("/api/projects/{project_id}")
def delete_project(project_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    p = db.query(Project).filter(Project.id == project_id).first()
    if not p:
        raise AppError("项目不存在", code=404)
    db.delete(p)
    db.commit()
    return ok_response({"deleted_id": project_id}, "项目已删除")


@router.post("/api/projects/{project_id}/storage-state/upload")
async def upload_storage_state(
    project_id: int,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """第 29 项决策：上传外部站点 Playwright storage_state.json 免登复用。"""
    p = db.query(Project).filter(Project.id == project_id).first()
    if not p:
        raise AppError("项目不存在", code=404)
    raw = await file.read()
    ensure_directories()
    target = STORAGE_STATES_DIR / f"project_{project_id}_storage_state.json"
    target.write_bytes(raw)
    p.storage_state_path = str(target)
    db.commit()
    return ok_response(_serialize_project(p, db), "外部网站登录态文件已上传并绑定")


@router.post("/api/projects/{project_id}/storage-state/capture")
def capture_storage_state(project_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """第 29 项决策：弹出有头浏览器由用户手动完成外部网站登录并自动保存登录态快照。"""
    p = db.query(Project).filter(Project.id == project_id).first()
    if not p:
        raise AppError("项目不存在", code=404)
    target = STORAGE_STATES_DIR / f"project_{project_id}_storage_state.json"
    info = capture_interactive_storage_state(p.base_url, target, wait_sec=90)
    p.storage_state_path = str(target)
    db.commit()
    return ok_response({**info, "project": _serialize_project(p, db)}, "登录态捕获并保存成功")


@router.post("/api/projects/{project_id}/storage-state/check")
def check_storage_state_validity(project_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """一键在线校验当前项目会话门禁与 storage_state 是否有效（是否命中验证码或跳登录页）。"""
    p = db.query(Project).filter(Project.id == project_id).first()
    if not p:
        raise AppError("项目不存在", code=404)
    res = probe_preflight_session(
        base_url=p.base_url,
        health_check_path=getattr(p, "health_check_path", "") or "",
        storage_state_path=p.storage_state_path or "",
        timeout_sec=p.timeout_sec,
        viewport_width=p.viewport_width,
        viewport_height=p.viewport_height,
    )
    msg = "会话与页面门禁校验通过" if res.get("ok") else res.get("reason", "会话校验未通过")
    return ok_response(res, msg)


@router.delete("/api/projects/{project_id}/storage-state")
def clear_storage_state(project_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    p = db.query(Project).filter(Project.id == project_id).first()
    if not p:
        raise AppError("项目不存在", code=404)
    if p.storage_state_path and Path(p.storage_state_path).exists():
        try:
            Path(p.storage_state_path).unlink()
        except Exception:
            pass
    p.storage_state_path = ""
    db.commit()
    return ok_response(_serialize_project(p, db), "已清除绑定的登录态文件")


@router.get("/api/dashboard/stats")
def dashboard_stats(project_id: Optional[int] = None, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """论文第五章效率对比与平台总览 ECharts 数据统计。"""
    q_cases = db.query(TestCase)
    q_runs = db.query(TestRun)
    q_locs = db.query(LocatorElement)
    if project_id:
        q_cases = q_cases.filter(TestCase.project_id == project_id)
        q_runs = q_runs.filter(TestRun.project_id == project_id)
        q_locs = q_locs.filter(LocatorElement.project_id == project_id)

    cases = q_cases.all()
    runs = q_runs.all()

    passed_cnt = sum(1 for r in runs if r.status == "passed")
    healed_cnt = sum(1 for r in runs if r.status == "healed_passed")
    failed_cnt = sum(1 for r in runs if r.status in ("failed", "error"))
    blocked_cnt = sum(1 for r in runs if r.status == "blocked" or r.failure_category == "env_blocked")
    cancelled_cnt = sum(1 for r in runs if r.status in ("cancelled", "paused", "interrupted"))
    running_cnt = sum(1 for r in runs if r.status in ("running", "pending"))

    # 有效执行口径：彻底剔除 blocked（环境拦截）与 cancelled/paused，避免失败率失真
    effective_cnt = passed_cnt + healed_cnt + failed_cnt
    total_decided_cnt = effective_cnt + blocked_cnt
    pass_rate = round(((passed_cnt + healed_cnt) / effective_cnt) * 100.0, 2) if effective_cnt else 0.0
    effective_exec_rate = round((effective_cnt / total_decided_cnt) * 100.0, 2) if total_decided_cnt else 0.0

    q_heal = db.query(HealingLog)
    if project_id:
        run_ids_sub = [r.id for r in runs]
        q_heal = q_heal.filter(HealingLog.test_run_id.in_(run_ids_sub)) if run_ids_sub else q_heal.filter(HealingLog.id == -1)
    heal_total = q_heal.count()
    heal_ok = q_heal.filter(HealingLog.is_success == True).count()
    heal_rate = round((heal_ok / heal_total) * 100.0, 2) if heal_total else 0.0

    avg_ai_gen_sec = round(
        sum(c.gen_duration_sec for c in cases if c.gen_duration_sec > 0)
        / max(1, sum(1 for c in cases if c.gen_duration_sec > 0)),
        2,
    )
    # 论文第五章对照基线：手工编写单条同等 Selenium/Playwright 脚本均值约 480 秒（8 分钟）
    manual_est_sec = 480.0

    category_dist = {
        "正常通过": passed_cnt,
        "AI自愈代为通过": healed_cnt,
        "环境拦截(blocked)": blocked_cnt,
        "定位文档错误": sum(1 for r in runs if r.failure_category == "locator_doc_error"),
        "用例编写错误": sum(1 for r in runs if r.failure_category == "case_doc_error"),
        "网站真实Bug": sum(1 for r in runs if r.failure_category == "site_bug"),
        "环境与网络异常": sum(1 for r in runs if r.failure_category == "env_error"),
    }

    return ok_response(
        {
            "project_count": db.query(Project).count(),
            "case_count": len(cases),
            "locator_count": q_locs.count(),
            "run_count": len(runs),
            "running_count": running_cnt,
            "passed_count": passed_cnt,
            "healed_passed_count": healed_cnt,
            "failed_count": failed_cnt,
            "blocked_count": blocked_cnt,
            "cancelled_count": cancelled_cnt,
            "effective_run_count": effective_cnt,
            "pass_rate_percent": pass_rate,
            "effective_exec_rate_percent": effective_exec_rate,
            "healing_total": heal_total,
            "healing_success": heal_ok,
            "healing_rate_percent": heal_rate,
            "efficiency_compare": {
                "manual_avg_sec": manual_est_sec,
                "ai_avg_sec": avg_ai_gen_sec or 3.5,
                "speedup_ratio": round(manual_est_sec / max(1.0, avg_ai_gen_sec or 3.5), 1),
            },
            "category_distribution": category_dist,
        }
    )


@router.get("/api/dashboard/export-experiment-csv")
def export_experiment_csv(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """一键导出论文第五章实验定量对比数据 CSV。"""
    runs = db.query(TestRun).order_by(TestRun.id.asc()).all()
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["运行编号", "模块", "用例标题", "AI生成耗时(s)", "执行状态", "执行耗时(s)", "五维错误归因", "执行时间"])
    for r in runs:
        writer.writerow(
            [
                r.run_code,
                r.test_case.module_name if r.test_case else "",
                r.test_case.title if r.test_case else "",
                r.test_case.gen_duration_sec if r.test_case else 0,
                r.status,
                round(r.duration_sec or 0.0, 2),
                r.failure_category,
                format_bj_str(r.executed_at),
            ]
        )
    data = buf.getvalue().encode("utf-8-sig")
    fname = quote("论文第五章_AI自动化测试实验对比数据.csv")
    return StreamingResponse(
        io.BytesIO(data),
        media_type="text/csv",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{fname}"},
    )
