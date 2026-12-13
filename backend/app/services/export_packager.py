"""实时执行结果表格导出（Excel/CSV）与工程级可审计 7 类自定义反馈 ZIP 压缩包在线打包服务（含三方对账、子集 Allure 过滤、00_索引.md 与 reproduce.md）。"""

import csv
import difflib
import hashlib
import io
import json
import platform
import shutil
import sys
import tempfile
import zipfile
from collections import Counter
from datetime import timezone, timedelta
from pathlib import Path
from typing import Dict, Any, List, Optional, Tuple

import openpyxl
from sqlalchemy.orm import Session

from ..config import ALLURE_OFFLINE_DIR, EXPORTS_DIR, ensure_directories
from ..models import TestRun, TestCase, Project, HealingLog
from ..core_utils import format_bj_str, now_bj_str
from .allure_service import generate_offline_single_file_report, write_allure_metadata
from .script_exporter import build_standalone_script, inspect_script_code
from .page_guard import inspect_storage_state

BJ_TZ = timezone(timedelta(hours=8))

_REAL_EXECUTED_STATUSES = {"passed", "healed_passed", "failed", "error"}


def export_runs_table_bytes(db: Session, run_rows: List[TestRun], fmt: str = "xlsx") -> Tuple[bytes, str, str]:
    """第 19 项决策 & P2-8 升级：将实时测试执行表格导出为 Excel (.xlsx) 或 CSV，新增是否真实执行/断言数/自愈轮次，blocked/cancelled 进度标注 N/A。"""
    headers = [
        "运行编号",
        "批次号",
        "所属项目",
        "功能模块",
        "测试用例标题",
        "执行状态",
        "是否真实执行",
        "进度(%)",
        "断言数",
        "自愈轮次",
        "当前阶段",
        "耗时(秒)",
        "五维错误归因",
        "根因诊断摘要",
        "原文档修订建议",
        "执行时间",
    ]
    data_rows = []
    for r in run_rows:
        is_real = r.status in _REAL_EXECUTED_STATUSES
        progress_val: Any = "N/A" if r.status in ("blocked", "cancelled") else r.progress_percent
        script_meta = inspect_script_code(r.executed_script_code or "") if is_real else {"assert_count": 0}
        heal_rounds = db.query(HealingLog).filter(HealingLog.test_run_id == r.id).count()
        data_rows.append(
            [
                r.run_code,
                r.batch_id or "-",
                r.project.name if r.project else "",
                r.test_case.module_name if r.test_case else "",
                r.test_case.title if r.test_case else "",
                r.status,
                "是" if is_real else "否",
                progress_val,
                script_meta.get("assert_count", 0),
                heal_rounds,
                r.current_step,
                round(r.duration_sec or 0.0, 2),
                r.failure_category,
                (r.ai_diagnosis or "")[:300],
                (r.doc_revision_advice or "")[:300],
                format_bj_str(r.executed_at),
            ]
        )

    ts = now_bj_str("%Y%m%d_%H%M%S")
    if fmt.lower() == "csv":
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(headers)
        writer.writerows(data_rows)
        return buf.getvalue().encode("utf-8-sig"), f"测试执行进度表_{ts}.csv", "text/csv"

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "测试执行结果汇总"
    ws.append(headers)
    for row in data_rows:
        ws.append(row)
    out = io.BytesIO()
    wb.save(out)
    return (
        out.getvalue(),
        f"测试执行进度表_{ts}.xlsx",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


def _match_allure_result_to_run(data: Dict[str, Any], runs_by_code: Dict[str, TestRun], runs_by_slug: Dict[str, TestRun]) -> Optional[TestRun]:
    """通过 labels.run_code 或 fullName 精准将 Allure result.json 映射到对应的 TestRun。"""
    for lb in data.get("labels", []):
        if lb.get("name") == "run_code":
            rc = str(lb.get("value") or "")
            if rc in runs_by_code:
                return runs_by_code[rc]
    full_name = str(data.get("fullName") or "")
    low_fn = full_name.lower()
    for code, r_obj in runs_by_code.items():
        if code in full_name:
            return r_obj
    for slug, r_obj in runs_by_slug.items():
        if slug in low_fn:
            return r_obj
    return None


def _collect_subset_allure_results(
    runs: List[TestRun],
    temp_results_dir: Path,
) -> Dict[str, Dict[str, Any]]:
    """
    P0-1 核心：严格按本次入包 runs 子集过滤出对应的 Allure result.json 与附件，
    彻底根治“只选 22 条打包却塞入整批 63 条 Allure 结果”的口径撕裂问题！
    返回 run_code -> {"allure_status": str, "attachments": int, "file": str}
    """
    temp_results_dir.mkdir(parents=True, exist_ok=True)
    runs_by_code = {r.run_code: r for r in runs}
    runs_by_slug = {r.run_code.lower().replace("-", "_"): r for r in runs}
    matched_map: Dict[str, Dict[str, Any]] = {}

    visited_dirs = set()
    copied_meta = False

    for r in runs:
        if not r.allure_results_dir:
            continue
        res_dir = Path(r.allure_results_dir)
        if not res_dir.exists() or str(res_dir) in visited_dirs:
            continue
        visited_dirs.add(str(res_dir))

        if not copied_meta:
            for meta_name in ("environment.properties", "executor.json"):
                mp = res_dir / meta_name
                if mp.exists():
                    try:
                        shutil.copy2(mp, temp_results_dir / meta_name)
                        copied_meta = True
                    except Exception:
                        pass

        for fpath in sorted(res_dir.glob("*-result.json")):
            try:
                data = json.loads(fpath.read_text(encoding="utf-8"))
            except Exception:
                continue
            owner_run = _match_allure_result_to_run(data, runs_by_code, runs_by_slug)
            if not owner_run:
                continue
            # 同一 run 若有重跑旧结果，保留最新一份（按 mtime 或后覆盖）
            shutil.copy2(fpath, temp_results_dir / fpath.name)
            att_cnt = 0
            for att in data.get("attachments", []):
                src_name = att.get("source")
                if src_name and (res_dir / src_name).exists():
                    try:
                        shutil.copy2(res_dir / src_name, temp_results_dir / src_name)
                        att_cnt += 1
                    except Exception:
                        pass
            matched_map[owner_run.run_code] = {
                "allure_status": str(data.get("status") or "unknown"),
                "attachments": att_cnt,
                "file": fpath.name,
            }

    # 若原目录未写环境元数据，补齐一份基础 environment.properties 与 executor.json
    if not (temp_results_dir / "environment.properties").exists() and runs:
        first_r = runs[0]
        proj = first_r.project
        if proj:
            write_allure_metadata(
                results_dir=temp_results_dir,
                project_name=proj.name,
                base_url=proj.base_url,
                health_check_path=getattr(proj, "health_check_path", "") or "",
                has_storage_state=bool(proj.storage_state_path and Path(proj.storage_state_path).exists()),
                preflight_check=True,
                slow_mo_ms=first_r.slow_mo_ms,
                headless=first_r.headless,
                batch_id=first_r.batch_id or first_r.run_code,
            )

    return matched_map


def _build_index_markdown(
    runs: List[TestRun],
    batch_panorama: List[Dict[str, Any]],
    reconcile_rows: List[Dict[str, Any]],
    reconcile_summary: Dict[str, Any],
    pack_mode: str,
) -> str:
    """生成 P0-1 强制要求的 `00_索引.md`（三方对账总表 + 批次全景统计 + 逐条映射表）。"""
    anom_cnt = len(reconcile_summary["anomalies"])
    reconcile_verdict = "一致（0 冲突）" if reconcile_summary["reconcile_ok"] else f"存在 {anom_cnt} 项差异"
    reconcile_note = "全部非取消记录三方口径一致" if reconcile_summary["reconcile_ok"] else "详见下方异常差异清单"
    lines = [
        "# 00_测试反馈包三方对账与资产索引",
        "",
        f"> 生成时间（北京时间）：{now_bj_str()} ｜ 打包模式：`{pack_mode}`（{'整批完整打包' if pack_mode == 'full_batch' else '按所选记录精准打包（Allure 已按子集过滤对齐）'}）",
        "",
    ]
    if reconcile_summary["real_executed_runs"] == 0 and reconcile_summary["blocked_runs"] > 0:
        lines.extend(
            [
                "> [!WARNING]",
                "> **零真实执行警告**：本次入包的全部记录均在前置门禁阶段被拦截跳过（`real_executed_runs = 0`），Allure 报告内均为 `synthetic_blocked` 占位结果而非真实 pytest 执行数据，**不可作为业务功能通过率交付凭证**。请先修复项目登录态（`storage_state.json`）并通过会话校验后重跑。",
                "",
            ]
        )
    lines.extend(
        [
            "## 一、三方口径对账总表",
        "",
        "| 核验项 | 数量 | 说明 |",
        "| :--- | :---: | :--- |",
        f"| 入包执行记录数 (`DB runs`) | {reconcile_summary['in_pack_runs']} | 本次纳入反馈包的 TestRun 总数 |",
        f"| 真实执行数 (`passed/healed/failed/error`) | {reconcile_summary['real_executed_runs']} | 真正进入浏览器执行 pytest 的条数 |",
        f"| 环境拦截跳过数 (`blocked`) | {reconcile_summary['blocked_runs']} | 命中网关/会话门禁，不计入业务失败 |",
        f"| 强制终止/暂停未执行数 (`cancelled/paused`) | {reconcile_summary['cancelled_runs']} | 未执行完成即取消/暂停，按预期无 Allure/脚本 |",
        f"| 入包物理日志数 (`02_测试运行日志`) | {reconcile_summary['packed_logs']} | 对应现存原始 `.log` 文件数 |",
        f"| 策略滚动淘汰日志数 (`auto_rotated`) | {reconcile_summary['auto_rotated_logs']} | 已按保留策略滚动淘汰（非异常丢失）"
        + (
            f"；已生成 {reconcile_summary['packed_fallback_logs']} 份【策略淘汰回溯摘要（由 DB pytest_output 生成，非原始物理日志）】"
            if reconcile_summary.get("packed_fallback_logs", 0) > 0
            else ""
        )
        + " |",
        f"| 真实异常缺失日志数 | {reconcile_summary['missing_logs']} | 非策略滚动淘汰且非取消/暂停却缺少物理 `.log` 的异常缺失条数 |",
        f"| 入包 Allure 结果数 (`01_Allure离线报告`) | {reconcile_summary['packed_allure_results']} | 已严格按入包 `run_code` 过滤后现打单文件 HTML |",
        f"| 入包可执行脚本数 (`05_独立可运行测试脚本`) | {reconcile_summary['packed_scripts']} | 均经 AST 自检确认含 `def test_*` 函数（空壳已拦截） |",
        f"| 入包截图文件数 (`03_页面截图`) | {reconcile_summary['packed_screenshots']} | 含真实执行截图及门禁拦截页证据截图 |",
        f"| 对账一致性结论 | {reconcile_verdict} | {reconcile_note} |",
        "",
        ]
    )

    if reconcile_summary["anomalies"]:
        lines.extend(["### 对账差异明细（真实异常缺失 / 状态冲突）", ""])
        for anom in reconcile_summary["anomalies"]:
            lines.append(f"- {anom}")
        lines.append("")

    if reconcile_summary.get("rotated_notices"):
        lines.extend(["### 策略滚动淘汰日志清单（非异常丢失）", ""])
        for note in reconcile_summary["rotated_notices"]:
            lines.append(f"- {note}")
        lines.append("")

    if batch_panorama:
        lines.extend(
            [
                "## 二、所属批次全景统计（防数据挑选，如实披露全批次分布）",
                "",
                "| 批次号 | 批次总运行数 | 本次入包 | 未入包 | 状态分布（全批次） |",
                "| :--- | :---: | :---: | :---: | :--- |",
            ]
        )
        for bp in batch_panorama:
            dist_str = " / ".join(f"{k}:{v}" for k, v in bp["status_dist"].items())
            lines.append(
                f"| `{bp['batch_id']}` | {bp['total_in_batch']} | {bp['included_in_pack']} | {bp['excluded_from_pack']} | {dist_str} |"
            )
        lines.append("")

    lines.extend(
        [
            "## 三、入包记录逐条对账明细",
            "",
            "| # | 运行编号 | 原文档行 | 用例标题 | DB 状态 | 归因分类 | Allure 状态 | 日志 | 脚本 (`def test_*`) | 截图 |",
            "| :---: | :--- | :---: | :--- | :--- | :--- | :--- | :---: | :---: | :---: |",
        ]
    )
    for idx, row in enumerate(reconcile_rows, start=1):
        lines.append(
            f"| {idx} | `{row['run_code']}` | {row['source_row_no']} | {row['title']} | `{row['db_status']}` | `{row['failure_category']}` | `{row['allure_status']}` | {row['log_flag']} | {row['script_flag']} | {row['shot_count']} |"
        )
    lines.append("")
    return "\n".join(lines)


def _build_rotated_log_fallback_summary(r: TestRun) -> str:
    """当物理 .log 已被策略滚动淘汰时，从 DB 既有字段合成透明标注的回溯摘要（绝不伪装成原始物理日志）。"""
    pytest_out = (r.pytest_output or "").strip()
    diag = (r.ai_diagnosis or "").strip()
    advice = (r.doc_revision_advice or "").strip()
    if not (pytest_out or diag or advice):
        return ""
    lines = [
        "【策略淘汰回溯摘要（由 DB pytest_output 生成，非原始物理日志）】",
        "========================================================================",
        f"运行编号：{r.run_code}",
        f"批次号：{r.batch_id or '-'}",
        f"DB 终态：{r.status} ｜ 五维归因：{r.failure_category} ｜ 耗时：{round(r.duration_sec or 0.0, 2)}s",
        f"执行时间（北京时间）：{format_bj_str(r.executed_at)}",
        "淘汰说明：原始物理 .log 文件已按系统滚动保留策略（cleanup_reason=auto_rotated）自动清理，本文件仅根据数据库持久化记录汇总生成，供审计回溯参考。",
        "========================================================================",
    ]
    if diag:
        lines.extend(["", "--- [DB 持久化根因诊断详情] ---", diag])
    if advice:
        lines.extend(["", "--- [DB 持久化修订/处理建议] ---", advice])
    if pytest_out:
        lines.extend(["", "--- [DB 持久化 pytest_output 节选] ---", pytest_out])
    lines.append("")
    return "\n".join(lines)


def _build_reproduce_markdown(
    runs: List[TestRun],
    exported_script_files: List[str],
) -> str:
    """生成 P2-11 `reproduce.md` 复现闭环手册。"""
    proj = runs[0].project if runs else None
    base_url = proj.base_url if proj else "(未指定)"
    proj_name = proj.name if proj else "(未指定)"
    hp = (getattr(proj, "health_check_path", "") or "(默认根地址)") if proj else "(默认根地址)"
    state_info = inspect_storage_state(proj.storage_state_path or "", base_url) if proj else {"summary": "未绑定"}

    lines = [
        "# 测试反馈包复现指南（reproduce.md）",
        "",
        "## 1. 运行环境基线",
        f"- **所属项目**：{proj_name}",
        f"- **被测根地址 (`Base URL`)**：`{base_url}`",
        f"- **会话校验入口**：`{hp}`",
        f"- **打包时会话绑定与有效性状态**：`{state_info['summary']}`",
        f"- **Python 版本**：`{sys.version.split()[0]}`（{platform.system()} {platform.release()}）",
        "- **核心依赖**：`pytest >= 8.0`、`playwright >= 1.50`、`allure-pytest >= 2.13`",
        "",
        "## 2. 本地环境准备",
        "```bash",
        "pip install pytest playwright allure-pytest",
        "playwright install chromium",
        "```",
        "",
        "## 3. 登录态（storage_state）获取说明",
        "若被测站点存在网关安全验证或图形验证码登录限制（严禁编写绕过/破解验证码脚本）：",
        "1. 启动测试平台（`start.bat` 选 `1`），进入【被测项目与靶场】页面；",
        "2. 点击对应项目行的 **“捕获登录态”**，在弹出浏览器中人工完成验证码与登录，关闭窗口自动落盘 `storage_state.json`；",
        "3. 点击 **“校验会话”** 确认门禁通过后再重新执行回归。",
        "",
        "## 4. 独立脚本本地复现命令",
    ]
    if exported_script_files:
        sample_file = exported_script_files[0]
        lines.extend(
            [
                f"本反馈包共导出 **{len(exported_script_files)}** 个经 AST 自检通过的可执行脚本（位于 `05_独立可运行测试脚本/`）：",
                "```bash",
                "cd 05_独立可运行测试脚本",
                f"pytest -p no:playwright {sample_file} -v -s",
                "# 批量运行本目录全部脚本并输出 Allure 原始结果：",
                "pytest -p no:playwright . -v -s --alluredir=./allure_results",
                "```",
            ]
        )
    else:
        lines.extend(
            [
                "**本批次未产生可执行独立脚本**（所有入包记录均因前置门禁拦截 `blocked` 或强制终止 `cancelled` 未进入实际执行阶段，平台已主动拦截空壳 `.py` 导出）。",
                "请先按第 3 节完成登录态捕获并校验通过后，在平台重新执行回归即可获得完整可运行脚本。",
            ]
        )
    lines.append("")
    return "\n".join(lines)


def build_feedback_zip(
    db: Session,
    run_ids: List[int],
    options: Dict[str, bool],
    pack_mode: str = "selected",
    strict_reconcile: bool = False,
) -> Path:
    """
    第 15 / 19 / 37 项决策 & 2026-12-08 P0/P1/P2 全量加固版反馈包打包器：
    - 支持 `selected`（精准子集，Allure 严格按入包 run_code 过滤现打）与 `full_batch`（自动扩展整批）双模式；
    - 强制三方对账并生成 `00_索引.md` 与 `reproduce.md`；
    - 严禁导出 0 个 `def test_*` 函数的空壳脚本；
    - README 100% 由实际导出事实动态生成，覆盖 00~07 全部目录项且如实披露全批次 cancelled/failed/blocked 分布。
    """
    ensure_directories()
    selected_runs = db.query(TestRun).filter(TestRun.id.in_(run_ids)).order_by(TestRun.id.asc()).all()
    if not selected_runs:
        raise ValueError("未找到需要打包的测试执行记录")

    mode = "full_batch" if pack_mode == "full_batch" else "selected"
    if mode == "full_batch":
        batch_ids = sorted({r.batch_id for r in selected_runs if r.batch_id})
        if batch_ids:
            runs = (
                db.query(TestRun)
                .filter((TestRun.id.in_(run_ids)) | (TestRun.batch_id.in_(batch_ids)))
                .order_by(TestRun.id.asc())
                .all()
            )
        else:
            runs = selected_runs
    else:
        runs = selected_runs

    # 统计所属批次全景分布（防止数据挑选质疑）
    included_id_set = {r.id for r in runs}
    batch_panorama: List[Dict[str, Any]] = []
    seen_batches = sorted({r.batch_id for r in runs if r.batch_id})
    for bid in seen_batches:
        all_b = db.query(TestRun).filter(TestRun.batch_id == bid).all()
        dist = Counter(x.status for x in all_b)
        inc_cnt = sum(1 for x in all_b if x.id in included_id_set)
        batch_panorama.append(
            {
                "batch_id": bid,
                "total_in_batch": len(all_b),
                "included_in_pack": inc_cnt,
                "excluded_from_pack": len(all_b) - inc_cnt,
                "status_dist": dict(dist),
            }
        )

    ts = now_bj_str("%Y%m%d_%H%M%S")
    batch_tag = seen_batches[0] if len(seen_batches) == 1 else (f"multi{len(seen_batches)}b" if seen_batches else "single")
    zip_path = EXPORTS_DIR / f"测试反馈包_{batch_tag}_{len(runs)}条_{ts}.zip"
    section_status: Dict[str, str] = {}
    included_notes: List[str] = []
    skipped_notes: List[str] = []
    exported_script_files: List[str] = []

    temp_root = Path(tempfile.mkdtemp(prefix=f"fb_allure_{ts}_"))
    temp_filtered_results = temp_root / "results"
    temp_offline_html: Optional[Path] = None

    try:
        # 预先按入包 runs 子集精准过滤 Allure 结果（同时用于 01 报告与 00_索引.md 对账）
        matched_allure_map = _collect_subset_allure_results(runs, temp_filtered_results)

        # 预先扫描日志、截图与可执行脚本状态，用于对账校验与逐条索引
        reconcile_rows: List[Dict[str, Any]] = []
        anomalies: List[str] = []
        rotated_notices: List[str] = []
        packed_logs_cnt = 0
        packed_fallback_cnt = 0
        auto_rotated_logs_cnt = 0
        missing_logs_cnt = 0
        packed_shots_cnt = 0
        packed_scripts_cnt = 0

        valid_scripts_cache: Dict[int, Tuple[str, str, int]] = {}  # run_id -> (fname, code, test_cnt)
        rotated_fallback_cache: Dict[int, Tuple[str, str]] = {}  # run_id -> (fname, content)
        valid_shots_cache: Dict[int, List[Path]] = {}

        for r in runs:
            log_entry = r.log_entry
            log_ok = bool(log_entry and log_entry.file_exists and Path(log_entry.file_path).exists())
            cleanup_reason = (log_entry.cleanup_reason if log_entry else "") or ""
            is_auto_rotated = bool((not log_ok) and cleanup_reason == "auto_rotated")
            is_manual_cleaned = bool((not log_ok) and cleanup_reason == "manual_cleaned")

            if options.get("include_test_log", True) and is_auto_rotated:
                fb_text = _build_rotated_log_fallback_summary(r)
                if fb_text:
                    rotated_fallback_cache[r.id] = (f"{r.run_code}_策略淘汰回溯摘要.txt", fb_text)

            al_info = matched_allure_map.get(r.run_code)
            al_status = al_info["allure_status"] if al_info else "无"

            shots: List[Path] = []
            try:
                for sp in json.loads(r.screenshots_json or "[]"):
                    if sp and Path(sp).exists():
                        shots.append(Path(sp))
            except Exception:
                pass
            valid_shots_cache[r.id] = shots

            # 脚本自检：blocked / cancelled 或 0 个 def test_* 一律不导出空壳
            script_flag = "跳过（未执行）"
            if r.status not in ("blocked", "cancelled") and r.test_case:
                raw_code = (r.executed_script_code or r.test_case.script_code or "").strip()
                insp = inspect_script_code(raw_code)
                if insp["valid_syntax"] and insp["test_func_count"] >= 1:
                    fname = f"test_{r.run_code.lower().replace('-', '_')}.py"
                    hlog = (
                        db.query(HealingLog)
                        .filter(HealingLog.test_run_id == r.id)
                        .order_by(HealingLog.id.desc())
                        .first()
                    )
                    full_code = build_standalone_script(
                        r.test_case,
                        r.project,
                        r,
                        hlog,
                        output_filename=fname,
                        allow_empty=False,
                    )
                    valid_scripts_cache[r.id] = (fname, full_code, insp["test_func_count"])
                    script_flag = f"可运行（{insp['test_func_count']} 个 test）"
                else:
                    script_flag = "跳过（0 个 test 函数）"

            # 一致性对账异常判定（cancelled/paused/pending 按预期可无日志和 Allure；auto_rotated 为策略滚动淘汰，不作为异常丢失告警）
            if r.status not in ("cancelled", "paused", "pending"):
                if options.get("include_test_log", True) and not log_ok:
                    if is_auto_rotated:
                        auto_rotated_logs_cnt += 1
                        if r.id in rotated_fallback_cache:
                            rotated_notices.append(
                                f"`{r.run_code}`（DB={r.status}）：物理 `.log` 已按策略滚动淘汰（`auto_rotated`，非异常丢失）；已生成 `{rotated_fallback_cache[r.id][0]}` —— 【策略淘汰回溯摘要（由 DB pytest_output 生成，非原始物理日志）】"
                            )
                        else:
                            rotated_notices.append(
                                f"`{r.run_code}`（DB={r.status}）：物理 `.log` 已按策略滚动淘汰（`auto_rotated`，非异常丢失），DB 无可用回溯输出。"
                            )
                    else:
                        missing_logs_cnt += 1
                        reason_tag = "物理日志已被手动清理" if is_manual_cleaned else "物理日志真实异常缺失"
                        anomalies.append(f"`{r.run_code}`（DB={r.status}）{reason_tag}（非策略滚动淘汰）")
                if options.get("include_allure_offline", True) and not al_info:
                    anomalies.append(f"`{r.run_code}`（DB={r.status}）缺少对应的 Allure 结果文件")
                if al_info:
                    # 校验 DB 与 Allure 终态语义无直接冲突
                    if r.status == "passed" and al_status not in ("passed",):
                        anomalies.append(f"`{r.run_code}` 状态冲突：DB=passed 但 Allure={al_status}")
                    elif r.status == "blocked" and al_status not in ("skipped",):
                        anomalies.append(f"`{r.run_code}` 状态冲突：DB=blocked 但 Allure={al_status}")
            elif al_info and al_status in ("passed", "failed", "broken"):
                anomalies.append(f"`{r.run_code}` 状态冲突：DB={r.status} 但 Allure 已记录终态={al_status}")

            if not options.get("include_test_log", True):
                log_flag_val = "未勾选"
            elif log_ok:
                log_flag_val = "已入包（原始 .log）"
            elif is_auto_rotated:
                if r.id in rotated_fallback_cache:
                    log_flag_val = "策略滚动淘汰（非异常丢失）；附【策略淘汰回溯摘要（由 DB pytest_output 生成，非原始物理日志）】"
                else:
                    log_flag_val = "策略滚动淘汰（非异常丢失）"
            elif r.status in ("cancelled", "paused", "pending"):
                log_flag_val = "跳过（未执行）"
            elif is_manual_cleaned:
                log_flag_val = "异常缺失（已手动清理）"
            else:
                log_flag_val = "真实异常缺失"

            reconcile_rows.append(
                {
                    "run_code": r.run_code,
                    "source_row_no": r.test_case.source_row_no if (r.test_case and r.test_case.source_row_no) else "-",
                    "title": (r.test_case.title if r.test_case else "-")[:50],
                    "db_status": r.status,
                    "failure_category": r.failure_category,
                    "allure_status": al_status,
                    "log_flag": log_flag_val,
                    "script_flag": script_flag if options.get("include_standalone_scripts") else "未勾选",
                    "shot_count": len(shots) if options.get("include_screenshots") else 0,
                }
            )

        if strict_reconcile and anomalies:
            raise ValueError("严格三方对账未通过，已拒绝导出反馈包：\n" + "\n".join(anomalies[:10]))

        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            # 1. 离线单文件 Allure 报告（严格基于过滤后的子集结果现打现装）
            if options.get("include_allure_offline"):
                if matched_allure_map:
                    rep_label = f"{seen_batches[0] if len(seen_batches) == 1 else 'CUSTOM'}_{ts}"
                    temp_offline_html = generate_offline_single_file_report(temp_filtered_results, f"_pack_{rep_label}")
                    if temp_offline_html and temp_offline_html.exists():
                        arc = f"01_Allure离线报告/Allure离线报告_{rep_label}.html"
                        zf.write(temp_offline_html, arcname=arc)
                        section_status["01_Allure离线报告"] = (
                            f"已包含 {arc}（严格过滤对齐本包 {len(matched_allure_map)} 条结果，断网双击可打开）"
                        )
                        included_notes.append(f"[已包含] {arc}（对齐 {len(matched_allure_map)} 条入包结果）")
                    else:
                        section_status["01_Allure离线报告"] = "生成离线单文件失败（请确认 Allure CLI / Java 环境）"
                        skipped_notes.append("[已跳过] 01_Allure离线报告（离线单文件生成失败）")
                else:
                    section_status["01_Allure离线报告"] = "本批所选记录无可用 Allure 结果（例如均为未执行的 cancelled 记录或已清理）"
                    skipped_notes.append("[已跳过] 01_Allure离线报告（无匹配的 Allure 结果文件）")
            else:
                section_status["01_Allure离线报告"] = "用户未勾选此项"

            # 2. 详细测试日志 .log（以及被策略滚动淘汰后的 DB 回溯摘要）
            if options.get("include_test_log"):
                for r in runs:
                    if r.log_entry and r.log_entry.file_exists and Path(r.log_entry.file_path).exists():
                        arc = f"02_测试运行日志/{r.run_code}.log"
                        zf.write(r.log_entry.file_path, arcname=arc)
                        packed_logs_cnt += 1
                    elif r.id in rotated_fallback_cache:
                        fb_name, fb_text = rotated_fallback_cache[r.id]
                        arc = f"02_测试运行日志/{fb_name}"
                        zf.writestr(arc, fb_text.encode("utf-8"))
                        packed_fallback_cnt += 1
                        included_notes.append(
                            f"[已包含] {arc} 【策略淘汰回溯摘要（由 DB pytest_output 生成，非原始物理日志）】"
                        )
                    else:
                        if r.status in ("cancelled", "paused", "pending"):
                            reason = "记录已取消或暂停未完成执行"
                        elif r.log_entry and r.log_entry.cleanup_reason == "auto_rotated":
                            reason = "已按策略滚动淘汰（auto_rotated，非异常丢失）且 DB 无可用回溯输出"
                        else:
                            reason = "物理日志缺失或已被手动清理"
                        skipped_notes.append(f"[已跳过] {r.run_code} 的测试日志（{reason}）")
                if packed_logs_cnt or packed_fallback_cnt:
                    parts = []
                    if packed_logs_cnt:
                        parts.append(f"{packed_logs_cnt} 个原始 `.log` 文件")
                        included_notes.append(f"[已包含] 02_测试运行日志（共 {packed_logs_cnt} 个原始 .log）")
                    if packed_fallback_cnt:
                        parts.append(f"{packed_fallback_cnt} 份【策略淘汰回溯摘要（由 DB pytest_output 生成，非原始物理日志）】")
                    section_status["02_测试运行日志"] = "已包含 " + " + ".join(parts)
                else:
                    section_status["02_测试运行日志"] = "本批无现存日志文件"
            else:
                section_status["02_测试运行日志"] = "用户未勾选此项"

            # 3. 步骤与拦截证据截图（G-05：同内容 preflight_blocked.png 按 SHA-256 去重防 ZIP 膨胀）
            if options.get("include_screenshots"):
                seen_blocked_shot_hashes = set()
                dedup_skipped_shots = 0
                for r in runs:
                    shots = valid_shots_cache.get(r.id, [])
                    if shots:
                        for sp in shots:
                            if sp.name == "preflight_blocked.png" and r.status == "blocked":
                                sha = hashlib.sha256(sp.read_bytes()).hexdigest()
                                if sha in seen_blocked_shot_hashes:
                                    dedup_skipped_shots += 1
                                    continue
                                seen_blocked_shot_hashes.add(sha)
                                arc = f"03_页面截图/批次共享_{r.batch_id or r.run_code}_preflight_blocked.png"
                            else:
                                arc = f"03_页面截图/{r.run_code}/{sp.name}"
                            zf.write(sp, arcname=arc)
                            packed_shots_cnt += 1
                    else:
                        reason = "门禁前置拦截共享批次首图或未产生截图" if r.status == "blocked" else "未产生截图或已清理"
                        skipped_notes.append(f"[已跳过] {r.run_code} 的截图（{reason}）")
                if packed_shots_cnt:
                    dedup_note = f"（已自动去重 {dedup_skipped_shots} 张相同门禁截图）" if dedup_skipped_shots else ""
                    section_status["03_页面截图"] = f"已包含 {packed_shots_cnt} 张截图{dedup_note}"
                    included_notes.append(f"[已包含] 03_页面截图（共 {packed_shots_cnt} 张 PNG{dedup_note}）")
                else:
                    section_status["03_页面截图"] = "本批无截图文件（前置拦截未截到图、任务未执行或已被手动清理）"
            else:
                section_status["03_页面截图"] = "用户未勾选此项"

            # 4. 结构化测试用例 Excel + JSON（对外交付默认不勾选）
            if options.get("include_test_cases"):
                cases_data = []
                seen_cid = set()
                for r in runs:
                    if r.test_case and r.test_case.id not in seen_cid:
                        seen_cid.add(r.test_case.id)
                        c = r.test_case
                        cases_data.append(
                            {
                                "id": c.id,
                                "module_name": c.module_name,
                                "title": c.title,
                                "preconditions": c.preconditions,
                                "steps": json.loads(c.structured_steps_json or "[]"),
                                "expected_result": c.expected_result,
                            }
                        )
                zf.writestr("04_测试用例/测试用例明细.json", json.dumps(cases_data, ensure_ascii=False, indent=2))
                wb = openpyxl.Workbook()
                ws = wb.active
                ws.title = "测试用例"
                ws.append(["ID", "模块", "标题", "前置条件", "步骤", "预期结果"])
                for cd in cases_data:
                    st = "\n".join([f"{s.get('step', i+1)}. {s.get('action', '')}" for i, s in enumerate(cd["steps"])])
                    ws.append([cd["id"], cd["module_name"], cd["title"], cd["preconditions"], st, cd["expected_result"]])
                bio = io.BytesIO()
                wb.save(bio)
                zf.writestr("04_测试用例/测试用例明细.xlsx", bio.getvalue())
                section_status["04_测试用例"] = f"已包含 {len(cases_data)} 条结构化用例明细（Excel + JSON）"
                included_notes.append(f"[已包含] 04_测试用例（共 {len(cases_data)} 条 Excel + JSON）")
            else:
                section_status["04_测试用例"] = "未勾选（对外交付默认关闭，避免外发原始用例明细）"

            # 5. 零平台依赖独立可运行 .py 测试脚本（P0-3：严禁导出空壳！）
            if options.get("include_standalone_scripts"):
                for r in runs:
                    if r.id in valid_scripts_cache:
                        fname, full_code, tcnt = valid_scripts_cache[r.id]
                        arc = f"05_独立可运行测试脚本/{fname}"
                        zf.writestr(arc, full_code.encode("utf-8"))
                        exported_script_files.append(fname)
                        packed_scripts_cnt += 1
                        included_notes.append(f"[已包含] {arc}（AST 自检通过：{tcnt} 个 def test_* 函数，可直接本地 pytest 运行）")
                    else:
                        reason = (
                            "前置门禁拦截(blocked)未生成脚本"
                            if r.status == "blocked"
                            else ("已取消(cancelled)未执行" if r.status == "cancelled" else "无有效 test_* 函数")
                        )
                        skipped_notes.append(f"[已跳过] {r.run_code} 的独立脚本（{reason}，已拦截空壳导出）")
                if packed_scripts_cnt:
                    section_status["05_独立可运行测试脚本"] = f"已包含 {packed_scripts_cnt} 个经 AST 自检的可执行 `.py` 脚本"
                else:
                    section_status["05_独立可运行测试脚本"] = "本次未产生可执行脚本（入包记录均为 blocked/cancelled 或无有效 test 函数，已阻止导出空壳）"
            else:
                section_status["05_独立可运行测试脚本"] = "用户未勾选此项"

            # 6. 自愈前后 Diff 与原文档修订建议
            if options.get("include_scripts_diff"):
                diff_sections = []
                for r in runs:
                    hlogs = db.query(HealingLog).filter(HealingLog.test_run_id == r.id).all()
                    for hl in hlogs:
                        udiff = "\n".join(
                            difflib.unified_diff(
                                (hl.old_script or "").splitlines(),
                                (hl.patched_script or "").splitlines(),
                                fromfile=f"{r.run_code}_原脚本.py",
                                tofile=f"{r.run_code}_自愈后脚本.py",
                                lineterm="",
                            )
                        )
                        diff_sections.append(
                            f"=== 运行编号：{r.run_code} | 自愈是否成功：{'是' if hl.is_success else '否'} ===\n"
                            f"原失效定位：{hl.failed_locator}\n"
                            f"自愈新定位：{hl.suggested_locator}\n"
                            f"自愈说明：{hl.heal_reason}\n"
                            f"原文档修订建议：{hl.doc_revision_advice}\n\n"
                            f"{udiff}\n"
                        )
                if diff_sections:
                    zf.writestr("06_AI自愈Diff与文档修订建议/自愈对比与修订清单.txt", "\n\n".join(diff_sections).encode("utf-8"))
                    section_status["06_AI自愈Diff与文档修订建议"] = f"已包含 {len(diff_sections)} 条自愈 Diff 记录"
                    included_notes.append(f"[已包含] 06_AI自愈Diff与文档修订建议（{len(diff_sections)} 条记录）")
                else:
                    section_status["06_AI自愈Diff与文档修订建议"] = "本批未触发 AI 定位自愈"
                    skipped_notes.append("[已跳过] 06_AI自愈Diff（所选运行记录未触发 AI 自愈）")
            else:
                section_status["06_AI自愈Diff与文档修订建议"] = "用户未勾选此项"

            # 7. 执行结果汇总 Excel 表格
            if options.get("include_summary_table"):
                table_bytes, table_name, _ = export_runs_table_bytes(db, runs, fmt="xlsx")
                zf.writestr(f"07_执行结果汇总表/{table_name}", table_bytes)
                section_status["07_执行结果汇总表"] = f"已包含 {table_name}（含是否真实执行/断言数/自愈轮次，blocked 进度标 N/A）"
                included_notes.append(f"[已包含] 07_执行结果汇总表/{table_name}")
            else:
                section_status["07_执行结果汇总表"] = "用户未勾选此项"

            # 写入 00_索引.md 与 reproduce.md
            reconcile_summary = {
                "in_pack_runs": len(runs),
                "real_executed_runs": sum(1 for r in runs if r.status in _REAL_EXECUTED_STATUSES),
                "blocked_runs": sum(1 for r in runs if r.status == "blocked"),
                "cancelled_runs": sum(1 for r in runs if r.status in ("cancelled", "paused", "interrupted")),
                "packed_logs": packed_logs_cnt,
                "packed_fallback_logs": packed_fallback_cnt,
                "auto_rotated_logs": auto_rotated_logs_cnt,
                "missing_logs": missing_logs_cnt,
                "packed_allure_results": len(matched_allure_map) if options.get("include_allure_offline") else 0,
                "packed_scripts": packed_scripts_cnt,
                "packed_screenshots": packed_shots_cnt,
                "reconcile_ok": len(anomalies) == 0,
                "anomalies": anomalies,
                "rotated_notices": rotated_notices,
            }
            zf.writestr(
                "00_索引.md",
                _build_index_markdown(runs, batch_panorama, reconcile_rows, reconcile_summary, mode).encode("utf-8"),
            )
            zf.writestr(
                "reproduce.md",
                _build_reproduce_markdown(runs, exported_script_files).encode("utf-8"),
            )

            # 数据驱动生成 README_反馈包说明.txt（杜绝硬编码虚假承诺）
            script_readme_line = (
                f"  2. 05_独立可运行测试脚本 内含 {packed_scripts_cnt} 个经 AST 自检通过的独立 .py 文件（如 {exported_script_files[0]}），可直接本地执行 `pytest -p no:playwright <文件名> -v -s`。"
                if packed_scripts_cnt > 0
                else "  2. 05_独立可运行测试脚本：本次未产生可执行脚本（入包记录均为门禁拦截 blocked 或已取消 cancelled，平台已阻止导出空壳脚本）。"
            )
            batch_summary_lines = []
            for bp in batch_panorama:
                dist_str = " / ".join(f"{k}={v}" for k, v in bp["status_dist"].items())
                batch_summary_lines.append(
                    f"  - 批次 {bp['batch_id']}：全批次 {bp['total_in_batch']} 条（本次入包 {bp['included_in_pack']} 条，未入包 {bp['excluded_from_pack']} 条）｜状态分布：{dist_str}"
                )

            dir_lines = [
                f"  - 00_索引.md：已包含（三方对账总表 + 批次全景 + {len(runs)} 条逐条映射）",
                "  - reproduce.md：已包含（环境基线、登录态获取指南与复现命令）",
                *[f"  - {k}：{v}" for k, v in section_status.items()],
            ]

            readme = (
                "========================================================================\n"
                "【AI 辅助 Web 自动化测试平台 — 可审计自定义测试反馈压缩包说明】\n"
                f"打包时间（北京时间）：{now_bj_str()}\n"
                f"打包模式：{mode}（{'整批完整打包' if mode == 'full_batch' else '所选子集精准对齐打包'}）\n"
                f"本次入包记录数：{len(runs)} 条（真实执行 {reconcile_summary['real_executed_runs']} / 拦截 blocked {reconcile_summary['blocked_runs']} / 取消或暂停 {reconcile_summary['cancelled_runs']}）\n"
                f"三方对账结论：{'通过（0 异常差异）' if reconcile_summary['reconcile_ok'] else f'发现 {len(anomalies)} 项差异，详见 00_索引.md'}\n"
                "重要说明：\n"
                "  1. 01_Allure离线报告 已严格按本次入包记录子集过滤生成单文件离线版，断网双击即可查阅（含环境与执行器信息）。\n"
                f"{script_readme_line}\n"
                "  3. 平台严格遵循原始文档 100% 只读保护原则，绝不擅自修改用户上传的原始用例或定位文档。\n"
                "========================================================================\n\n"
                "【所属批次全景统计（含未入包与 cancelled/failed 分布）】\n"
                + ("\n".join(batch_summary_lines) if batch_summary_lines else "  - 单条独立执行记录（无批次号）")
                + "\n\n【00 ~ 07 目录资产清单（含缺项明确说明）】\n"
                + "\n".join(dir_lines)
                + "\n\n【已打包明细】\n"
                + ("\n".join(included_notes) if included_notes else "（无）")
                + "\n\n【跳过项与原因说明】\n"
                + ("\n".join(skipped_notes) if skipped_notes else "（无）")
                + "\n"
            )
            zf.writestr("README_反馈包说明.txt", readme.encode("utf-8"))
    finally:
        shutil.rmtree(temp_root, ignore_errors=True)
        if temp_offline_html and temp_offline_html.exists() and "_pack_" in temp_offline_html.name:
            try:
                temp_offline_html.unlink()
            except Exception:
                pass

    return zip_path
