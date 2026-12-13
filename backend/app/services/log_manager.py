"""测试运行日志管理服务：默认 300 条上限（5~1000 可自定义）滚动淘汰 + 末尾结构化五维归因报告生成。"""

from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Optional
from sqlalchemy.orm import Session

from ..config import LOGS_DIR, ensure_directories
from ..models import TestLog, TestRun, HealingLog
from ..core_utils import get_setting_int

BJ_TZ = timezone(timedelta(hours=8))


def _ts() -> str:
    from ..core_utils import now_bj_str
    return now_bj_str()


def create_run_log(db: Session, run: TestRun) -> TestLog:
    """为指定执行记录创建物理 .log 文件并自动触发超限滚动淘汰。"""
    ensure_directories()
    log_path = LOGS_DIR / f"{run.run_code}.log"
    header = (
        "========================================================================\n"
        f"【自动化测试运行详细日志】运行编号：{run.run_code}\n"
        f"开始时间（北京时间）：{_ts()}\n"
        f"批次号：{run.batch_id or '单条独立执行'} ｜ 速度模式 slow_mo={run.slow_mo_ms}ms ｜ 自愈开关={'开启' if run.healing_enabled else '关闭'}\n"
        "========================================================================\n"
    )
    log_path.write_text(header, encoding="utf-8")

    entry = db.query(TestLog).filter(TestLog.test_run_id == run.id).first()
    if not entry:
        entry = TestLog(
            test_run_id=run.id,
            file_path=str(log_path),
            file_size_bytes=log_path.stat().st_size,
            file_exists=True,
            cleanup_reason="active",
        )
        db.add(entry)
    else:
        entry.file_path = str(log_path)
        entry.file_size_bytes = log_path.stat().st_size
        entry.file_exists = True
        entry.cleanup_reason = "active"
    db.commit()
    db.refresh(entry)

    enforce_log_retention(db)
    return entry


def append_log_line(log_path_str: str, message: str) -> None:
    """实时追加一行带时间戳的中文日志（供 SSE 流式推送读取）。"""
    p = Path(log_path_str)
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a", encoding="utf-8") as f:
        f.write(f"[{_ts()}] {message}\n")


def append_structured_diagnosis_footer(
    db: Session,
    run: TestRun,
    log_entry: TestLog,
    healing_log: Optional[HealingLog] = None,
    source_doc_name: str = "",
    source_row_no: Optional[int] = None,
) -> None:
    """
    第 35 / 38 项决策：
    在本次测试日志文件末尾自动生成结构化【错误归因与文档修订建议报告】，
    清晰写明用户上传用例/定位文档的错误原因，或 AI 自愈代为完成测试目标的全过程，
    并再次声明绝不擅自修改用户上传的任何原始文档。
    """
    status_override_label = {
        "cancelled": "已强制终止（用户主动或急救中止，不计入通过/失败）",
        "paused": "已安全暂停（支持一键断点续跑，不计入通过/失败）",
        "interrupted": "执行意外中断（支持一键断点续跑）",
        "blocked": "环境/网关安全验证拦截（blocked，不计入业务失败）",
    }
    if run.status in status_override_label:
        category_label = status_override_label[run.status]
    else:
        category_label = {
            "none": "正常通过（无错误）" if run.status == "passed" else "未归类",
            "env_blocked": "环境/网关安全验证拦截（blocked，不计入业务失败）",
            "healed_passed": "AI 自愈代为完成测试目标（原定位已失效）",
            "locator_doc_error": "定位元素文档错误或页面元素已失效",
            "case_doc_error": "测试用例编写或脚本校验错误（步骤/前置/API 异常）",
            "site_bug": "被测网站真实功能缺陷（Bug）",
            "env_error": "网络/环境/超时/外部接口限流异常",
        }.get(run.failure_category, run.failure_category)

    lines = [
        "",
        "========================================================================",
        "【本次测试最终诊断与用户文档修订建议报告】",
        f"结束时间（北京时间）：{_ts()}",
        f"最终执行状态：{run.status} ｜ 耗时：{run.duration_sec:.2f}s",
        f"五维错误归因分类：{category_label}",
    ]
    if source_doc_name:
        row_hint = f"（第 {source_row_no} 行）" if source_row_no else ""
        lines.append(f"关联上传原文档：{source_doc_name}{row_hint}【100% 只读保护，平台未改动原文件】")

    if healing_log and healing_log.is_success:
        lines.extend(
            [
                "",
                "--- [AI 自愈透明留痕说明] ---",
                f"原失效定位器：{healing_log.failed_locator or '未识别'}",
                f"AI 自愈替代定位器：{healing_log.suggested_locator or '见下方补丁脚本'}",
                f"AI 自愈处理过程：{healing_log.heal_reason}",
                f"原文档手工修订建议：{healing_log.doc_revision_advice}",
                "说明：AI 仅在本次执行副本中完成自愈目标，绝未篡改您上传的任何原始文档；如需更新可照此日志自行修订或去平台下载“修订建议版副本”。",
            ]
        )

    if run.ai_diagnosis:
        lines.extend(["", "--- [根因诊断详情] ---", run.ai_diagnosis])
    if run.doc_revision_advice:
        lines.extend(["", "--- [用户文档/缺陷处理建议] ---", run.doc_revision_advice])

    lines.append("========================================================================")

    p = Path(log_entry.file_path)
    if p.exists():
        with p.open("a", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
        log_entry.file_size_bytes = p.stat().st_size
        db.commit()


def enforce_log_retention(db: Session) -> int:
    """
    第 18 项决策 & V3.9 扩展：按 system_settings.max_log_retention（默认 300，自定义范围 5~1000，底层兼容下限 1）自动滚动淘汰最旧 .log 文件，
    仅删最旧 .log 物理文件并置 file_exists=False，绝不误删 Allure 报告与历史统计数据。
    """
    max_keep = max(1, min(1000, get_setting_int(db, "max_log_retention", 300)))
    active_logs = (
        db.query(TestLog)
        .filter(TestLog.file_exists == True)
        .order_by(TestLog.created_at.desc(), TestLog.id.desc())
        .all()
    )
    removed = 0
    for old_log in active_logs[max_keep:]:
        p = Path(old_log.file_path)
        if p.exists():
            try:
                p.unlink()
            except Exception:
                pass
        old_log.file_exists = False
        old_log.file_size_bytes = 0
        old_log.cleanup_reason = "auto_rotated"
        removed += 1
    if removed:
        db.commit()
    return removed
