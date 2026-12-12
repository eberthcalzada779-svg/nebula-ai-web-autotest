"""Allure 双版本报告生成服务：在线标准多文件版 + 离线 --single-file 单文件双击可看版。"""

import json
import platform
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Dict, Any, Optional

from ..config import ALLURE_REPORTS_DIR, ALLURE_OFFLINE_DIR, ensure_directories
from ..core_utils import now_bj_str


def write_allure_metadata(
    results_dir: Path,
    project_name: str,
    base_url: str,
    health_check_path: str = "",
    has_storage_state: bool = False,
    preflight_check: bool = True,
    slow_mo_ms: int = 200,
    headless: bool = True,
    batch_id: str = "",
) -> None:
    """P1-9：向 Allure results 目录写入 environment.properties 与 executor.json，便于离线报告直接查阅运行上下文。"""
    results_dir.mkdir(parents=True, exist_ok=True)
    env_lines = [
        f"Project={project_name}",
        f"Base_URL={base_url}",
        f"Health_Check_Entry={health_check_path or '(默认根地址)'}",
        f"Session_Mode={'storage_state' if has_storage_state else 'blank_context(无登录态)'}",
        f"Preflight_Gate={'enabled' if preflight_check else 'disabled'}",
        f"Slow_Mo_Ms={slow_mo_ms}",
        f"Headless={headless}",
        f"Batch_ID={batch_id or 'single_run'}",
        f"Python={sys.version.split()[0]}",
        f"Platform={platform.system()} {platform.release()}",
        f"Browser=Playwright Chromium",
        f"Generated_At_BJ={now_bj_str()}",
    ]
    (results_dir / "environment.properties").write_text("\n".join(env_lines) + "\n", encoding="utf-8")

    executor = {
        "name": "智测星云 AI Web 自动化测试平台 (v3.5)",
        "type": "local",
        "buildName": batch_id or "单条执行",
        "reportName": f"Allure 报告 · {project_name}",
    }
    (results_dir / "executor.json").write_text(json.dumps(executor, ensure_ascii=False, indent=2), encoding="utf-8")


def _find_allure_cmd() -> Optional[str]:
    """兼容 Windows 与 Unix 查找 allure 可执行命令。"""
    for candidate in ("allure.bat", "allure.cmd", "allure"):
        found = shutil.which(candidate)
        if found:
            return found
    return None


def generate_online_allure_report(results_dir: Path, report_name: str) -> Optional[Path]:
    """
    生成供测试平台 iframe 内嵌在线浏览的标准多文件 Allure HTML 报告。
    """
    ensure_directories()
    if not results_dir.exists() or not any(results_dir.iterdir()):
        return None
    allure_cmd = _find_allure_cmd()
    if not allure_cmd:
        return None

    target_dir = ALLURE_REPORTS_DIR / report_name
    if target_dir.exists():
        shutil.rmtree(target_dir, ignore_errors=True)
    target_dir.mkdir(parents=True, exist_ok=True)

    proc = subprocess.run(
        [allure_cmd, "generate", str(results_dir), "-o", str(target_dir), "--clean"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="ignore",
        timeout=90,
    )
    if proc.returncode == 0 and (target_dir / "index.html").exists():
        return target_dir
    return None


def generate_offline_single_file_report(results_dir: Path, report_name: str) -> Optional[Path]:
    """
    第 15 项决策：按需动态调用 `allure generate --single-file`，
    产出单文件自包含离线 HTML（断网任意电脑双击直接查看，彻底解决 file:// 跨域白屏）。
    """
    ensure_directories()
    if not results_dir.exists() or not any(results_dir.iterdir()):
        return None
    allure_cmd = _find_allure_cmd()
    if not allure_cmd:
        return None

    tmp_out = ALLURE_OFFLINE_DIR / f"_tmp_{report_name}"
    if tmp_out.exists():
        shutil.rmtree(tmp_out, ignore_errors=True)
    tmp_out.mkdir(parents=True, exist_ok=True)

    proc = subprocess.run(
        [allure_cmd, "generate", str(results_dir), "-o", str(tmp_out), "--clean", "--single-file"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="ignore",
        timeout=90,
    )
    src_html = tmp_out / "index.html"
    if proc.returncode == 0 and src_html.exists():
        final_html = ALLURE_OFFLINE_DIR / f"Allure离线报告_{report_name}.html"
        shutil.move(str(src_html), str(final_html))
        shutil.rmtree(tmp_out, ignore_errors=True)
        return final_html

    shutil.rmtree(tmp_out, ignore_errors=True)
    return None
