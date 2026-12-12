"""8 大存储目录空间实时统计与强一致清理服务（确保清理后磁盘、数据库、Allure报告中心三端零偏差）。"""

import json
import shutil
from pathlib import Path
from typing import Dict, Any, List, Set
from sqlalchemy.orm import Session

from ..config import (
    ALLURE_OFFLINE_DIR,
    ALLURE_REPORTS_DIR,
    ALLURE_RESULTS_DIR,
    GENERATED_TESTS_DIR,
    LOGS_DIR,
    SCREENSHOTS_DIR,
    STORAGE_REGISTRY,
    ensure_directories,
)
from ..models import TestCase, TestRun, TestLog, UploadedDocument
from ..core_utils import format_bytes


def _dir_stats(target_dir: Path) -> tuple[int, int, int]:
    """返回 (文件总数, 子目录数, 总字节数)。"""
    if not target_dir.exists():
        return 0, 0, 0
    file_count = 0
    dir_count = 0
    total_bytes = 0
    for item in target_dir.rglob("*"):
        try:
            if item.is_file():
                file_count += 1
                total_bytes += item.stat().st_size
            elif item.is_dir():
                dir_count += 1
        except Exception:
            pass
    return file_count, dir_count, total_bytes


def get_storage_summary(db: Session) -> Dict[str, Any]:
    """实时遍历 8 大受控存储目录，返回网页可视化磁盘占用表格数据。"""
    ensure_directories()
    rows: List[Dict[str, Any]] = []
    grand_total_bytes = 0
    grand_total_files = 0

    for key, meta in STORAGE_REGISTRY.items():
        path: Path = meta["path"]
        f_cnt, d_cnt, sz = _dir_stats(path)
        grand_total_bytes += sz
        grand_total_files += f_cnt
        rows.append(
            {
                "key": key,
                "name": meta["name"],
                "relative_path": path.name if path.parent.name != "artifacts" else f"artifacts/{path.name}",
                "description": meta["description"],
                "file_count": f_cnt,
                "dir_count": d_cnt,
                "size_bytes": sz,
                "size_human": format_bytes(sz),
            }
        )

    return {
        "total_bytes": grand_total_bytes,
        "total_human": format_bytes(grand_total_bytes),
        "total_files": grand_total_files,
        "directories": rows,
    }


def _empty_directory(target_dir: Path) -> int:
    """清空目录下所有子文件与子文件夹，保留根目录本身，返回清理项计数。"""
    removed = 0
    if not target_dir.exists():
        return 0
    for child in list(target_dir.iterdir()):
        try:
            if child.is_dir():
                shutil.rmtree(child, ignore_errors=True)
            else:
                child.unlink()
            removed += 1
        except Exception:
            pass
    return removed


def clean_storage_category(db: Session, category_key: str) -> Dict[str, Any]:
    """
    第 19 项强一致清理核心：
    先物理删除目标目录文件，再立刻同步更新 SQLite 物理存在标志，
    确保“Allure 报告中心”瞬间移除已清理项，“实时执行表格”同步隐藏已清理的报告/日志按钮。
    """
    if category_key == "all_temp":
        targets = ["allure_reports", "allure_offline", "allure_results", "logs", "screenshots", "exports", "generated_tests"]
        total_removed = 0
        for tk in targets:
            res = clean_storage_category(db, tk)
            total_removed += res["removed_entries"]
        return {"category": "all_temp", "removed_entries": total_removed, "summary": get_storage_summary(db)}

    meta = STORAGE_REGISTRY.get(category_key)
    if not meta:
        raise ValueError(f"未知的存储清理目录类别：{category_key}")

    removed = _empty_directory(meta["path"])
    sync_kind = meta["db_sync"]

    if sync_kind == "allure_reports":
        db.query(TestRun).update({TestRun.allure_exists: False, TestRun.allure_report_dir: ""})
    elif sync_kind == "allure_offline":
        db.query(TestRun).update({TestRun.allure_single_exists: False, TestRun.allure_single_file_path: ""})
    elif sync_kind == "allure_results":
        db.query(TestRun).update({TestRun.allure_results_dir: ""})
    elif sync_kind == "logs":
        db.query(TestLog).update({TestLog.file_exists: False, TestLog.file_size_bytes: 0, TestLog.cleanup_reason: "manual_cleaned"})
    elif sync_kind == "screenshots":
        db.query(TestRun).update({TestRun.screenshots_exist: False, TestRun.screenshots_json: "[]"})
    elif sync_kind == "uploads_readonly":
        db.query(UploadedDocument).update({UploadedDocument.file_exists: False})

    db.commit()
    return {
        "category": category_key,
        "removed_entries": removed,
        "summary": get_storage_summary(db),
    }


def clean_single_run_artifacts(db: Session, run_id: int, target: str = "allure") -> Dict[str, Any]:
    """按单次执行记录精准清理 Allure 报告、测试日志或全部关联物理产物，并强一致同步数据库。"""
    run = db.query(TestRun).filter(TestRun.id == run_id).first()
    if not run:
        raise ValueError("执行记录不存在")

    def _safe_rm(p_str: str) -> None:
        if not p_str:
            return
        p = Path(p_str)
        if p.exists():
            if p.is_dir():
                shutil.rmtree(p, ignore_errors=True)
            else:
                try:
                    p.unlink()
                except Exception:
                    pass

    if target in ("allure", "all"):
        old_rep_dir = run.allure_report_dir
        _safe_rm(run.allure_report_dir)
        _safe_rm(run.allure_single_file_path)
        # 若为批量共享的套件级报告，同步把同批次共享该目录的记录都置为不存在
        if old_rep_dir:
            db.query(TestRun).filter(TestRun.allure_report_dir == old_rep_dir).update(
                {TestRun.allure_exists: False, TestRun.allure_report_dir: ""}
            )
        run.allure_exists = False
        run.allure_report_dir = ""
        run.allure_single_exists = False
        run.allure_single_file_path = ""

    if target in ("log", "all") and run.log_entry:
        _safe_rm(run.log_entry.file_path)
        run.log_entry.file_exists = False
        run.log_entry.file_size_bytes = 0
        run.log_entry.cleanup_reason = "manual_cleaned"

    if target in ("screenshots", "all"):
        try:
            for sp in json.loads(run.screenshots_json or "[]"):
                _safe_rm(sp)
        except Exception:
            pass
        _safe_rm(str(SCREENSHOTS_DIR / run.run_code))
        run.screenshots_exist = False
        run.screenshots_json = "[]"

    if target == "all":
        _safe_rm(str(GENERATED_TESTS_DIR / run.run_code))
        if run.allure_results_dir and Path(run.allure_results_dir).name == run.run_code:
            _safe_rm(run.allure_results_dir)
            run.allure_results_dir = ""

    db.commit()
    return {"run_id": run_id, "target": target, "summary": get_storage_summary(db)}


def _safe_remove_path(p: Path) -> int:
    """安全物理删除文件或目录，成功删除返回 1，不存在返回 0。"""
    if not p or not p.exists():
        return 0
    try:
        if p.is_dir():
            shutil.rmtree(p, ignore_errors=True)
        else:
            p.unlink()
        return 1
    except Exception:
        return 0


def purge_runs_completely(db: Session, run_ids: List[int]) -> Dict[str, Any]:
    """
    彻底删除一条或多条执行记录（DB 级联 + 物理磁盘产物全清理）：
    1. 若存在运行中子进程，先强杀释放句柄；
    2. 彻底清除每条记录的 .log 日志、screenshots/<run_code>、generated_tests/<run_code>、独享 Allure 目录与离线 HTML；
    3. 对于批次共享套件级 Allure 目录/结果/离线包：仅当该批次下不再有任何剩余 TestRun 引用时一并物理清除，绝不误删存活记录的报告，也不留孤儿垃圾；
    4. 删除数据库 TestRun（ORM 级联清除 TestLog 与 HealingLog）。
    """
    unique_ids: List[int] = []
    seen: Set[int] = set()
    for rid in run_ids or []:
        try:
            ival = int(rid)
        except Exception:
            continue
        if ival not in seen:
            seen.add(ival)
            unique_ids.append(ival)

    if not unique_ids:
        return {"deleted_count": 0, "deleted_ids": [], "removed_artifacts": 0}

    runs = db.query(TestRun).filter(TestRun.id.in_(unique_ids)).all()
    if not runs:
        return {"deleted_count": 0, "deleted_ids": [], "removed_artifacts": 0}

    from .test_runner import execution_coordinator

    target_id_set = {r.id for r in runs}
    removed_artifacts = 0
    shared_rep_dirs: Set[str] = set()
    shared_res_dirs: Set[str] = set()
    shared_single_files: Set[str] = set()
    touched_batches: Set[str] = set()

    for r in runs:
        # 1. 先停掉可能活跃的子进程树释放文件锁
        execution_coordinator.kill_run_if_active(r.id)

        # 2. 清理独享物理日志
        if r.log_entry and r.log_entry.file_path:
            removed_artifacts += _safe_remove_path(Path(r.log_entry.file_path))
        default_log = LOGS_DIR / f"{r.run_code}.log"
        if default_log.exists():
            removed_artifacts += _safe_remove_path(default_log)

        # 3. 清理截图文件与整个 screenshots/<run_code> 目录
        try:
            for sp in json.loads(r.screenshots_json or "[]"):
                if sp:
                    removed_artifacts += _safe_remove_path(Path(sp))
        except Exception:
            pass
        removed_artifacts += _safe_remove_path(SCREENSHOTS_DIR / r.run_code)

        # 4. 清理临时测试脚本目录 generated_tests/<run_code>
        removed_artifacts += _safe_remove_path(GENERATED_TESTS_DIR / r.run_code)

        # 5. 区分独享 Allure 与批次共享 Allure
        if r.batch_id:
            touched_batches.add(r.batch_id)

        if r.allure_report_dir:
            rep_p = Path(r.allure_report_dir)
            if rep_p.name == r.run_code:
                removed_artifacts += _safe_remove_path(rep_p)
            else:
                shared_rep_dirs.add(r.allure_report_dir)

        if r.allure_results_dir:
            res_p = Path(r.allure_results_dir)
            if res_p.name == r.run_code:
                removed_artifacts += _safe_remove_path(res_p)
            else:
                shared_res_dirs.add(r.allure_results_dir)

        if r.allure_single_file_path:
            sf_p = Path(r.allure_single_file_path)
            if r.run_code in sf_p.name:
                removed_artifacts += _safe_remove_path(sf_p)
            else:
                shared_single_files.add(r.allure_single_file_path)

        # 兜底清理按 run_code 命名的默认 Allure 目录与离线文件
        removed_artifacts += _safe_remove_path(ALLURE_REPORTS_DIR / r.run_code)
        removed_artifacts += _safe_remove_path(ALLURE_RESULTS_DIR / r.run_code)
        removed_artifacts += _safe_remove_path(ALLURE_OFFLINE_DIR / f"Allure离线报告_{r.run_code}.html")

    # 6. 删除数据库记录（级联删除 TestLog / HealingLog）
    deleted_ids = [r.id for r in runs]
    for r in runs:
        db.delete(r)
    db.flush()

    # 7. 检查共享型批次 Allure 目录/文件是否已无其他 TestRun 引用，成为空批次则彻底物理清除
    for rep_dir in shared_rep_dirs:
        still_used = db.query(TestRun).filter(TestRun.allure_report_dir == rep_dir, ~TestRun.id.in_(target_id_set)).count()
        if still_used == 0:
            removed_artifacts += _safe_remove_path(Path(rep_dir))

    for res_dir in shared_res_dirs:
        still_used = db.query(TestRun).filter(TestRun.allure_results_dir == res_dir, ~TestRun.id.in_(target_id_set)).count()
        if still_used == 0:
            removed_artifacts += _safe_remove_path(Path(res_dir))

    for sf in shared_single_files:
        still_used = db.query(TestRun).filter(TestRun.allure_single_file_path == sf, ~TestRun.id.in_(target_id_set)).count()
        if still_used == 0:
            removed_artifacts += _safe_remove_path(Path(sf))

    for bid in touched_batches:
        still_in_batch = db.query(TestRun).filter(TestRun.batch_id == bid).count()
        if still_in_batch == 0:
            removed_artifacts += _safe_remove_path(ALLURE_REPORTS_DIR / bid)
            removed_artifacts += _safe_remove_path(ALLURE_RESULTS_DIR / bid)
            removed_artifacts += _safe_remove_path(ALLURE_OFFLINE_DIR / f"Allure离线报告_{bid}.html")

    db.commit()
    return {
        "deleted_count": len(deleted_ids),
        "deleted_ids": deleted_ids,
        "removed_artifacts": removed_artifacts,
    }


def purge_cases_completely(db: Session, case_ids: List[int]) -> Dict[str, Any]:
    """
    彻底删除一条或多条测试用例（级联清理其全部关联执行记录与磁盘物理产物，严守原始上传文档 100% 只读不被误删）：
    1. 查出目标用例下属的全部 TestRun 并先调用 purge_runs_completely 彻底清除磁盘产物与运行记录；
    2. 删除数据库 TestCase（ORM 级联清除 ScriptVersion）；
    3. 原始上传文档区 uploads_readonly/ 保持 100% 只读不动。
    """
    unique_ids: List[int] = []
    seen: Set[int] = set()
    for cid in case_ids or []:
        try:
            ival = int(cid)
        except Exception:
            continue
        if ival not in seen:
            seen.add(ival)
            unique_ids.append(ival)

    if not unique_ids:
        return {"deleted_case_count": 0, "deleted_run_count": 0, "removed_artifacts": 0, "deleted_case_ids": []}

    cases = db.query(TestCase).filter(TestCase.id.in_(unique_ids)).all()
    if not cases:
        return {"deleted_case_count": 0, "deleted_run_count": 0, "removed_artifacts": 0, "deleted_case_ids": []}

    case_id_list = [c.id for c in cases]
    related_run_ids = [
        row[0] for row in db.query(TestRun.id).filter(TestRun.test_case_id.in_(case_id_list)).all()
    ]
    run_purge_res = purge_runs_completely(db, related_run_ids) if related_run_ids else {
        "deleted_count": 0,
        "removed_artifacts": 0,
    }

    # 重新查询并删除 TestCase（级联删除 ScriptVersion）
    cases_to_del = db.query(TestCase).filter(TestCase.id.in_(case_id_list)).all()
    for c in cases_to_del:
        db.delete(c)
    db.commit()

    return {
        "deleted_case_count": len(cases_to_del),
        "deleted_run_count": run_purge_res.get("deleted_count", 0),
        "removed_artifacts": run_purge_res.get("removed_artifacts", 0),
        "deleted_case_ids": [c.id for c in cases_to_del],
    }
