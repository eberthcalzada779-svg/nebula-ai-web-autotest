"""实时执行控制、双模式停止/断点续跑、SSE流式日志、Allure报告中心（强一致）与自定义7类ZIP打包路由。"""

import asyncio
import io
import json
from pathlib import Path
from typing import List, Optional
from urllib.parse import quote

from fastapi import APIRouter, Depends, Query
from fastapi.responses import StreamingResponse, FileResponse
from pydantic import BaseModel
from sqlalchemy.orm import Session

from ..database import get_db
from ..models import User, TestRun, TestCase, LocatorElement, HealingLog
from ..core_utils import AppError, ok_response, get_current_user, format_bj_str
from ..services.test_runner import execution_coordinator
from ..services.allure_service import generate_offline_single_file_report
from ..services.script_exporter import build_standalone_script
from ..services.script_generator import save_script_version
from ..services.export_packager import export_runs_table_bytes, build_feedback_zip
from ..services.storage_cleaner import clean_single_run_artifacts, purge_runs_completely

router = APIRouter(tags=["实时执行、日志SSE与Allure报告"])


class StartRunIn(BaseModel):
    project_id: int
    case_ids: List[int]
    slow_mo_ms: int = 200
    cooldown_sec: float = 0.5
    headless: bool = True
    healing_enabled: bool = True
    auto_reset_mall: bool = False
    preflight_check: bool = True
    concurrency: int = 3


class StopRunIn(BaseModel):
    batch_id: str
    mode: str = "graceful"  # graceful / force


class ResumeBatchIn(BaseModel):
    batch_id: str


class ApplyHealingIn(BaseModel):
    apply_to_case: bool = True
    apply_to_locator: bool = False


class BatchDeleteRunsIn(BaseModel):
    run_ids: List[int]


class FeedbackZipIn(BaseModel):
    run_ids: List[int]
    pack_mode: str = "selected"  # selected / full_batch
    strict_reconcile: bool = False
    include_allure_offline: bool = True
    include_test_log: bool = True
    include_screenshots: bool = True
    include_test_cases: bool = False
    include_standalone_scripts: bool = True
    include_scripts_diff: bool = True
    include_summary_table: bool = True


def _sync_and_serialize_run(r: TestRun, db: Session) -> dict:
    """二次核验物理磁盘存在性，确保页面按钮与真实文件 100% 一致，彻底杜绝幽灵记录与 404。"""
    dirty = False
    allure_ok = bool(r.allure_exists and r.allure_report_dir and (Path(r.allure_report_dir) / "index.html").exists())
    if r.allure_exists != allure_ok:
        r.allure_exists = allure_ok
        dirty = True

    single_ok = bool(r.allure_single_exists and r.allure_single_file_path and Path(r.allure_single_file_path).exists())
    if r.allure_single_exists != single_ok:
        r.allure_single_exists = single_ok
        dirty = True

    log_ok = False
    log_size = 0
    if r.log_entry:
        log_ok = bool(r.log_entry.file_exists and Path(r.log_entry.file_path).exists())
        if r.log_entry.file_exists != log_ok:
            r.log_entry.file_exists = log_ok
            dirty = True
        log_size = r.log_entry.file_size_bytes if log_ok else 0

    if dirty:
        db.commit()

    allure_url = ""
    if allure_ok:
        rep_folder = Path(r.allure_report_dir).name
        allure_url = f"/static-allure/{rep_folder}/index.html"

    hlogs = db.query(HealingLog).filter(HealingLog.test_run_id == r.id).order_by(HealingLog.id.desc()).all()
    latest_heal = hlogs[0] if hlogs else None

    return {
        "id": r.id,
        "project_id": r.project_id,
        "project_name": r.project.name if r.project else "",
        "test_case_id": r.test_case_id,
        "module_name": r.test_case.module_name if r.test_case else "",
        "case_title": r.test_case.title if r.test_case else "",
        "batch_id": r.batch_id,
        "run_code": r.run_code,
        "status": r.status,
        "progress_percent": r.progress_percent,
        "current_step": r.current_step,
        "slow_mo_ms": r.slow_mo_ms,
        "cooldown_sec": r.cooldown_sec,
        "headless": r.headless,
        "healing_enabled": r.healing_enabled,
        "duration_sec": round(r.duration_sec or 0.0, 2),
        "failure_category": r.failure_category,
        "ai_diagnosis": r.ai_diagnosis,
        "doc_revision_advice": r.doc_revision_advice,
        "allure_exists": allure_ok,
        "allure_url": allure_url,
        "allure_single_exists": single_ok,
        "can_generate_offline_allure": bool(r.allure_results_dir and Path(r.allure_results_dir).exists()),
        "log_exists": log_ok,
        "log_size_bytes": log_size,
        "screenshots_exist": r.screenshots_exist,
        "has_standalone_script": bool((r.executed_script_code or (r.test_case.script_code if r.test_case else "")).strip()),
        "healing": (
            {
                "id": latest_heal.id,
                "is_success": latest_heal.is_success,
                "failed_locator": latest_heal.failed_locator,
                "suggested_locator": latest_heal.suggested_locator,
                "heal_reason": latest_heal.heal_reason,
                "doc_revision_advice": latest_heal.doc_revision_advice,
                "old_script": latest_heal.old_script,
                "patched_script": latest_heal.patched_script,
                "applied_to_case": latest_heal.applied_to_case,
                "applied_to_locator": latest_heal.applied_to_locator,
            }
            if latest_heal
            else None
        ),
        "executed_at": format_bj_str(r.executed_at),
    }


@router.post("/api/runs/start")
def start_runs(payload: StartRunIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    try:
        res = execution_coordinator.start_cases(
            db=db,
            project_id=payload.project_id,
            case_ids=payload.case_ids,
            slow_mo_ms=payload.slow_mo_ms,
            cooldown_sec=payload.cooldown_sec,
            headless=payload.headless,
            healing_enabled=payload.healing_enabled,
            auto_reset_mall=payload.auto_reset_mall,
            preflight_check=payload.preflight_check,
            concurrency=payload.concurrency,
        )
        c_val = res.get("concurrency", 1)
        mode_desc = f"智能读写分离调度（只读 {c_val} 并发 / 写操作串行）" if c_val > 1 else "顺序串行执行"
        return ok_response(res, f"已启动 {res['count']} 条测试用例（{mode_desc}）")
    except Exception as exc:
        raise AppError(str(exc), code=400)


@router.post("/api/runs/stop")
def stop_runs(payload: StopRunIn, user: User = Depends(get_current_user)):
    res = execution_coordinator.request_stop(payload.batch_id, payload.mode)
    tip = "已发出优雅停止信号，跑完当前用例后将自动保存进度与部分报告" if payload.mode == "graceful" else "已执行强制立即终止并清理子进程树"
    return ok_response(res, tip)


@router.post("/api/runs/resume")
def resume_runs(payload: ResumeBatchIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    try:
        res = execution_coordinator.resume_batch(db, payload.batch_id)
        return ok_response(res, f"断点续跑已启动，剩余 {res['count']} 条用例继续执行")
    except Exception as exc:
        raise AppError(str(exc), code=400)


@router.post("/api/runs/emergency-abort")
def emergency_abort(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """第 32 项决策：页面急救按钮——紧急中止全部任务并强清残留子进程树。"""
    res = execution_coordinator.emergency_abort_all(db)
    return ok_response(res, f"已紧急中止 {res['cancelled_runs']} 条任务并强清 {res['killed_subprocesses']} 个残留进程树")


@router.get("/api/runs")
def list_runs(
    project_id: Optional[int] = None,
    status: str = "",
    limit: int = 200,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    q = db.query(TestRun)
    if project_id:
        q = q.filter(TestRun.project_id == project_id)
    if status and status != "全部":
        q = q.filter(TestRun.status == status)
    eff_limit = max(1, min(500, limit))
    rows = q.order_by(TestRun.id.desc()).limit(eff_limit).all()

    # 智能排序：running 永远置顶 -> 最新已完成结果（按 ID 倒序）-> 待执行 pending（按正序显示下一批要跑的）
    def _sort_key(r: TestRun):
        if r.status == "running":
            return (0, r.id)
        if r.status == "pending":
            return (2, r.id)
        return (1, -r.id)

    rows.sort(key=_sort_key)
    items = [_sync_and_serialize_run(r, db) for r in rows]
    has_active = any(it["status"] in ("running", "pending") for it in items)

    # 聚合当前活跃批次（或最近批次）总进度看板数据，彻底杜绝 120 条“假卡死”盲区
    active_batch_summary = None
    target_bid = ""
    for it in items:
        if it["status"] in ("running", "pending") and it.get("batch_id"):
            target_bid = it["batch_id"]
            break
    if not target_bid:
        for it in items:
            if it.get("batch_id"):
                target_bid = it["batch_id"]
                break

    if target_bid:
        b_rows = db.query(TestRun).filter(TestRun.batch_id == target_bid).order_by(TestRun.id.asc()).all()
        if b_rows:
            total = len(b_rows)
            cnt_passed = sum(1 for x in b_rows if x.status == "passed")
            cnt_healed = sum(1 for x in b_rows if x.status == "healed_passed")
            cnt_failed = sum(1 for x in b_rows if x.status in ("failed", "error"))
            cnt_blocked = sum(1 for x in b_rows if x.status == "blocked")
            cnt_cancelled = sum(1 for x in b_rows if x.status in ("cancelled", "paused", "interrupted"))
            cnt_running = sum(1 for x in b_rows if x.status == "running")
            cnt_pending = sum(1 for x in b_rows if x.status == "pending")
            completed = total - cnt_running - cnt_pending

            cur_running = next((x for x in b_rows if x.status == "running"), None)
            phase_info = execution_coordinator.get_batch_phase(target_bid)
            phase = phase_info.get("phase") or ("running" if (cnt_running or cnt_pending) else "finished")
            gen_total = int(phase_info.get("gen_total") or 0)
            gen_done = int(phase_info.get("gen_done") or 0)

            durs = [float(x.duration_sec or 0.0) for x in b_rows if x.status in ("passed", "healed_passed", "failed", "error") and (x.duration_sec or 0) > 0]
            avg_sec = round(sum(durs) / len(durs), 1) if durs else 0.0
            remaining_cnt = cnt_running + cnt_pending
            eta_sec = int(round(remaining_cnt * avg_sec)) if (avg_sec > 0 and remaining_cnt > 0) else 0

            if phase == "generating" and gen_total > 0:
                pct = int(round((gen_done / gen_total) * 100))
                phase_label = f"阶段 1/2：AI 并发预生成脚本 ({gen_done}/{gen_total})"
            elif remaining_cnt > 0:
                pct = int(round((completed / total) * 100))
                phase_label = f"阶段 2/2：浏览器执行中 ({completed}/{total})"
            else:
                pct = 100
                phase_label = f"批次已全部完成 ({completed}/{total})"

            allure_ready = next((x for x in b_rows if x.allure_exists and x.allure_report_dir and (Path(x.allure_report_dir) / "index.html").exists()), None)
            active_batch_summary = {
                "batch_id": target_bid,
                "phase": phase,
                "phase_label": phase_label,
                "total": total,
                "completed": completed,
                "running": cnt_running,
                "pending": cnt_pending,
                "passed": cnt_passed,
                "healed_passed": cnt_healed,
                "failed": cnt_failed,
                "blocked": cnt_blocked,
                "cancelled": cnt_cancelled,
                "gen_total": gen_total,
                "gen_done": gen_done,
                "percent": max(0, min(100, pct)),
                "current_run_code": cur_running.run_code if cur_running else "",
                "current_case_title": (cur_running.test_case.title if (cur_running and cur_running.test_case) else ""),
                "avg_sec_per_case": avg_sec,
                "eta_seconds": eta_sec,
                "batch_run_ids": [x.id for x in b_rows],
                "allure_url": f"/static-allure/{Path(allure_ready.allure_report_dir).name}/index.html" if allure_ready else "",
            }

    return ok_response({"items": items, "has_active": has_active, "active_batch_summary": active_batch_summary})


@router.delete("/api/runs/{run_id}")
def delete_run_record(run_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """彻底删除单条历史执行记录及其关联磁盘文件（日志/截图/临时脚本/独享或空批次Allure）。"""
    r = db.query(TestRun).filter(TestRun.id == run_id).first()
    if not r:
        raise AppError("执行记录不存在", code=404)
    res = purge_runs_completely(db, [run_id])
    return ok_response(
        {"deleted_id": run_id, "removed_artifacts": res["removed_artifacts"]},
        f"执行记录及关联文件已彻底删除（清理物理产物 {res['removed_artifacts']} 项）",
    )


@router.post("/api/runs/batch-delete")
def batch_delete_runs(payload: BatchDeleteRunsIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """批量彻底删除勾选的执行记录及全部关联磁盘物理产物（日志/截图/临时脚本/独享或已清空批次的Allure）。"""
    if not payload.run_ids:
        raise AppError("请至少勾选一条待删除的执行记录")
    res = purge_runs_completely(db, payload.run_ids)
    return ok_response(
        res,
        f"已彻底批量删除 {res['deleted_count']} 条执行记录（同步清理物理产物 {res['removed_artifacts']} 项）",
    )


@router.post("/api/runs/{run_id}/healing/apply")
def apply_healing_changes(
    run_id: int,
    payload: ApplyHealingIn,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """第 21 / 35 项决策：经用户人工确认后，仅更新平台内部用例脚本或定位元素库，绝不改动原始上传文档。"""
    run = db.query(TestRun).filter(TestRun.id == run_id).first()
    if not run:
        raise AppError("执行记录不存在", code=404)
    hlog = db.query(HealingLog).filter(HealingLog.test_run_id == run.id, HealingLog.is_success == True).order_by(HealingLog.id.desc()).first()
    if not hlog:
        raise AppError("该次执行不存在成功的 AI 自愈记录")

    updated_msgs = []
    if payload.apply_to_case and run.test_case and hlog.patched_script:
        run.test_case.script_code = hlog.patched_script
        run.test_case.script_stale = False
        save_script_version(db, run.test_case, hlog.patched_script, "self_heal_apply", f"人工确认采纳 {run.run_code} 的自愈补丁")
        hlog.applied_to_case = True
        updated_msgs.append("已更新平台内用例脚本并保存版本快照")

    if payload.apply_to_locator and hlog.failed_locator and hlog.suggested_locator:
        matched = (
            db.query(LocatorElement)
            .filter(LocatorElement.project_id == run.project_id, LocatorElement.locator_value == hlog.failed_locator)
            .all()
        )
        for m in matched:
            m.locator_value = hlog.suggested_locator
        hlog.applied_to_locator = True
        updated_msgs.append(f"已同步更新平台定位库 {len(matched)} 条匹配记录（原始上传文件保持只读未改动）")

    db.commit()
    return ok_response({"messages": updated_msgs}, "；".join(updated_msgs) or "未执行任何更新")


@router.get("/api/runs/{run_id}/standalone-script")
def download_run_standalone_script(run_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """第 37 项决策 & P0-3：测试结束后下载本次实际执行的零平台依赖纯独立可运行 .py 脚本（禁止导出空壳）。"""
    run = db.query(TestRun).filter(TestRun.id == run_id).first()
    if not run or not run.test_case:
        raise AppError("执行记录或关联用例不存在", code=404)
    if run.status in ("blocked", "cancelled"):
        raise AppError(f"该执行记录处于 {run.status} 状态且未产生可执行测试脚本，已禁止导出空壳文件")
    hlog = db.query(HealingLog).filter(HealingLog.test_run_id == run.id).order_by(HealingLog.id.desc()).first()
    fname = f"test_{run.run_code.lower().replace('-', '_')}_独立脚本.py"
    try:
        code = build_standalone_script(run.test_case, run.project, run, hlog, output_filename=fname, allow_empty=False)
    except ValueError as exc:
        raise AppError(str(exc), code=400)
    return StreamingResponse(
        io.BytesIO(code.encode("utf-8")),
        media_type="text/x-python; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(fname)}"},
    )


@router.get("/api/runs/{run_id}/log/content")
def get_run_log_content(run_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    run = db.query(TestRun).filter(TestRun.id == run_id).first()
    if not run or not run.log_entry or not run.log_entry.file_exists or not Path(run.log_entry.file_path).exists():
        raise AppError("该次测试的物理日志文件已被清理或滚动淘汰", code=404)
    content = Path(run.log_entry.file_path).read_text(encoding="utf-8", errors="ignore")
    return ok_response({"run_code": run.run_code, "status": run.status, "content": content})


@router.get("/api/runs/{run_id}/log/download")
def download_run_log(run_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    run = db.query(TestRun).filter(TestRun.id == run_id).first()
    if not run or not run.log_entry or not run.log_entry.file_exists or not Path(run.log_entry.file_path).exists():
        raise AppError("该次测试的物理日志文件已被清理或不存在", code=404)
    fname = f"测试日志_{run.run_code}.log"
    return FileResponse(
        path=run.log_entry.file_path,
        media_type="text/plain; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(fname)}"},
    )


@router.get("/api/runs/{run_id}/log/stream")
async def stream_run_log_sse(run_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """第 27 项决策：SSE（Server-Sent Events）逐行流式推送单次测试实时运行日志。"""
    run = db.query(TestRun).filter(TestRun.id == run_id).first()
    if not run or not run.log_entry:
        raise AppError("未找到测试日志文件", code=404)
    log_path = Path(run.log_entry.file_path)

    async def event_generator():
        pos = 0
        idle_ticks = 0
        while True:
            if log_path.exists():
                text = log_path.read_text(encoding="utf-8", errors="ignore")
                if len(text) > pos:
                    chunk = text[pos:]
                    pos = len(text)
                    idle_ticks = 0
                    for line in chunk.splitlines():
                        payload = json.dumps({"line": line}, ensure_ascii=False)
                        yield f"data: {payload}\n\n"
            # 检查执行状态是否已经结束
            db.expire_all()
            cur = db.query(TestRun).filter(TestRun.id == run_id).first()
            if not cur or cur.status not in ("running", "pending"):
                if log_path.exists():
                    text = log_path.read_text(encoding="utf-8", errors="ignore")
                    if len(text) > pos:
                        for line in text[pos:].splitlines():
                            yield f"data: {json.dumps({'line': line}, ensure_ascii=False)}\n\n"
                yield f"event: done\ndata: {json.dumps({'status': cur.status if cur else 'unknown'}, ensure_ascii=False)}\n\n"
                break
            idle_ticks += 1
            if idle_ticks > 240:
                break
            await asyncio.sleep(0.5)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.get("/api/runs/export-table")
def export_runs_table(
    project_id: Optional[int] = None,
    fmt: str = "xlsx",
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    q = db.query(TestRun)
    if project_id:
        q = q.filter(TestRun.project_id == project_id)
    rows = q.order_by(TestRun.id.desc()).limit(200).all()
    data, fname, mime = export_runs_table_bytes(db, rows, fmt)
    return StreamingResponse(
        io.BytesIO(data),
        media_type=mime,
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(fname)}"},
    )


@router.get("/api/reports/allure")
def list_allure_reports(project_id: Optional[int] = None, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """
    第 19 项强一致核心：Allure 报告中心只返回物理磁盘真实存在的报告，
    在存储中心一经清理立即同步消失，绝不出现幽灵条目或 404！
    """
    q = db.query(TestRun).filter(TestRun.allure_exists == True)
    if project_id:
        q = q.filter(TestRun.project_id == project_id)
    rows = q.order_by(TestRun.id.desc()).all()

    seen_dirs = set()
    reports = []
    for r in rows:
        item = _sync_and_serialize_run(r, db)
        if not item["allure_exists"]:
            continue
        rep_key = r.allure_report_dir
        if rep_key in seen_dirs:
            continue
        seen_dirs.add(rep_key)
        is_suite = bool(r.batch_id and Path(r.allure_report_dir).name == r.batch_id)
        if is_suite:
            batch_rows = db.query(TestRun).filter(TestRun.batch_id == r.batch_id).all()
        else:
            batch_rows = [r]
        b_passed = sum(1 for br in batch_rows if br.status in ("passed", "healed_passed"))
        b_failed = sum(1 for br in batch_rows if br.status in ("failed", "error"))
        b_blocked = sum(1 for br in batch_rows if br.status == "blocked" or br.failure_category == "env_blocked")
        b_eff = b_passed + b_failed
        b_decided = b_eff + b_blocked
        eff_rate = round((b_eff / b_decided) * 100.0, 1) if b_decided else 0.0
        pass_rate = round((b_passed / b_eff) * 100.0, 1) if b_eff else 0.0

        reports.append(
            {
                "run_id": r.id,
                "run_code": r.run_code,
                "batch_id": r.batch_id,
                "report_name": Path(r.allure_report_dir).name,
                "is_suite_report": is_suite,
                "project_name": item["project_name"],
                "case_title": f"套件汇总报告（批次 {r.batch_id}）" if is_suite else item["case_title"],
                "status": r.status,
                "passed_count": b_passed,
                "failed_count": b_failed,
                "blocked_count": b_blocked,
                "effective_exec_rate_percent": eff_rate,
                "pass_rate_percent": pass_rate,
                "allure_url": item["allure_url"],
                "allure_single_exists": item["allure_single_exists"],
                "can_generate_offline_allure": item["can_generate_offline_allure"],
                "executed_at": item["executed_at"],
            }
        )
    return ok_response(reports)


@router.get("/api/reports/allure/{run_id}/offline")
def download_offline_allure(run_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """第 15 项决策：动态生成并下载可断网双击直接查看的 --single-file 单文件离线 Allure HTML。"""
    run = db.query(TestRun).filter(TestRun.id == run_id).first()
    if not run:
        raise AppError("执行记录不存在", code=404)

    single_path = Path(run.allure_single_file_path) if run.allure_single_file_path else None
    if not (single_path and single_path.exists()):
        if not run.allure_results_dir or not Path(run.allure_results_dir).exists():
            raise AppError("该次测试的 Allure 原始结果已被清理，无法生成离线报告", code=404)
        rep_key = run.batch_id if (run.batch_id and Path(run.allure_results_dir).name == run.batch_id) else run.run_code
        single_path = generate_offline_single_file_report(Path(run.allure_results_dir), rep_key)
        if not single_path:
            raise AppError("生成离线单文件 Allure 报告失败，请确认本机 Java 与 Allure CLI 正常", code=500)
        run.allure_single_file_path = str(single_path)
        run.allure_single_exists = True
        db.commit()

    return FileResponse(
        path=str(single_path),
        media_type="text/html; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(single_path.name)}"},
    )


@router.post("/api/exports/feedback-zip")
def download_custom_feedback_zip(payload: FeedbackZipIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """第 19 / 37 项决策：按用户自由勾选的 7 类内容在线动态打包测试反馈压缩包 .zip 并流式下载。"""
    try:
        zip_path = build_feedback_zip(
            db=db,
            run_ids=payload.run_ids,
            options={
                "include_allure_offline": payload.include_allure_offline,
                "include_test_log": payload.include_test_log,
                "include_screenshots": payload.include_screenshots,
                "include_test_cases": payload.include_test_cases,
                "include_standalone_scripts": payload.include_standalone_scripts,
                "include_scripts_diff": payload.include_scripts_diff,
                "include_summary_table": payload.include_summary_table,
            },
            pack_mode=payload.pack_mode,
            strict_reconcile=payload.strict_reconcile,
        )
        return FileResponse(
            path=str(zip_path),
            media_type="application/zip",
            headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(zip_path.name)}"},
        )
    except Exception as exc:
        raise AppError(f"打包测试反馈 ZIP 失败：{exc}", code=400)
