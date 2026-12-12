"""第 37 项决策 & P0-3 升级：零平台依赖纯独立可运行 .py 测试脚本导出器（带 AST 可运行性自检与真实文件名渲染）。"""

import ast
import re
from typing import Dict, Any, List, Optional
from ..models import TestCase, TestRun, Project, HealingLog
from .page_guard import CONFTEST_PAGE_GUARD_SNIPPET


def inspect_script_code(code: str) -> Dict[str, Any]:
    """P0-3 / P2-8：通过 AST 静态解析统计测试函数数（def test_*）与断言数（assert / expect）。"""
    if not code or not code.strip():
        return {"valid_syntax": False, "test_func_count": 0, "test_functions": [], "assert_count": 0}
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return {"valid_syntax": False, "test_func_count": 0, "test_functions": [], "assert_count": 0}

    test_funcs: List[str] = []
    assert_count = 0
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name.startswith("test_"):
            test_funcs.append(node.name)
        elif isinstance(node, ast.Assert):
            assert_count += 1
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "expect":
            assert_count += 1

    return {
        "valid_syntax": True,
        "test_func_count": len(test_funcs),
        "test_functions": test_funcs,
        "assert_count": assert_count,
    }


def build_standalone_script(
    case: TestCase,
    project: Optional[Project] = None,
    run: Optional[TestRun] = None,
    healing_log: Optional[HealingLog] = None,
    output_filename: Optional[str] = None,
    allow_empty: bool = False,
) -> str:
    """
    将平台内测脚本封装为零平台外部依赖的纯独立可运行 pytest + Playwright 脚本：
    - 严禁为无测试主体（0 个 def test_*）的 blocked/cancelled 记录导出空壳脚本（除非 allow_empty=True）
    - docstring 严格渲染真实输出文件名，避免引用不存在的文件名
    - 自动内联最小 browser/page/target_base_url 与 assert_page_not_blocked 夹具
    """
    base_url = project.base_url if project else "http://127.0.0.1:8000/mall"
    timeout_ms = (project.timeout_sec if project else 30) * 1000
    vp_w = project.viewport_width if project else 1280
    vp_h = project.viewport_height if project else 720
    slow_mo = run.slow_mo_ms if run else 200
    raw_code = (run.executed_script_code if (run and run.executed_script_code) else case.script_code) or ""

    meta_check = inspect_script_code(raw_code)
    if (not allow_empty) and (not meta_check["valid_syntax"] or meta_check["test_func_count"] == 0):
        raise ValueError("该记录尚未生成有效测试脚本（test_* 函数数为 0），禁止导出空壳 .py 文件")

    safe_filename = re.sub(r"[^a-zA-Z0-9_\u4e00-\u9fa5]+", "_", case.title)[:32].strip("_") or f"case_{case.id}"
    real_filename = (output_filename or f"test_{safe_filename}.py").strip()
    status_line = f"最近执行编号：{run.run_code} ｜ 状态：{run.status} ｜ 归因：{run.failure_category}" if run else "状态：尚未执行（静态导出）"
    heal_lines = []
    if healing_log and healing_log.is_success:
        heal_lines = [
            "# 【AI 自愈留痕说明】（平台绝未篡改您的原始上传文档）",
            f"# - 失效原定位器：{healing_log.failed_locator}",
            f"# - AI 自愈新定位器：{healing_log.suggested_locator}",
            f"# - 自愈原因：{healing_log.heal_reason}",
            f"# - 原文档修订建议：{healing_log.doc_revision_advice}",
        ]

    header = [
        "# -*- coding: utf-8 -*-",
        '"""',
        "========================================================================",
        "【独立可运行自动化测试脚本 — 由 AI 辅助 Web 自动化测试平台导出】",
        f"所属项目：{project.name if project else '未指定项目'}",
        f"功能模块：{case.module_name}",
        f"用例标题：{case.title}",
        f"被测地址：{base_url}",
        f"{status_line}",
        f"脚本自检：测试函数 {meta_check['test_func_count']} 个 ｜ 断言数 {meta_check['assert_count']} 条",
        "",
        "本地独立运行方式（无需依赖本平台任何私有模块）：",
        "  1. 确保本地已安装：pip install pytest playwright allure-pytest",
        f"  2. 直接运行分析：pytest -p no:playwright {real_filename} -v -s",
        f"  3. 如需生成 Allure：pytest -p no:playwright {real_filename} --alluredir=./allure_results",
        "========================================================================",
        '"""',
        *heal_lines,
        "",
        "import os",
        "import pytest",
        "import allure",
        "from playwright.sync_api import sync_playwright, Page, expect",
        "",
        f'DEFAULT_TARGET_URL = os.environ.get("TARGET_BASE_URL", "{base_url}")',
        f"DEFAULT_SLOW_MO_MS = {slow_mo}",
        f"DEFAULT_TIMEOUT_MS = {timeout_ms}",
        "DEFAULT_VIEWPORT = {\"width\": " + str(vp_w) + ", \"height\": " + str(vp_h) + "}",
        CONFTEST_PAGE_GUARD_SNIPPET,
        "",
        '@pytest.fixture(scope="function")',
        "def target_base_url() -> str:",
        '    """被测目标根地址夹具（已内联，脱离平台可直接运行）。"""',
        "    return DEFAULT_TARGET_URL",
        "",
        "",
        '@pytest.fixture(scope="function")',
        "def page() -> Page:",
        '    """独立隔离的 Playwright Chromium 页面夹具（每次测试全新 BrowserContext）。"""',
        "    headless = os.environ.get('HEADLESS', '0') == '1'",
        "    with sync_playwright() as p:",
        "        browser = p.chromium.launch(",
        "            headless=headless,",
        "            slow_mo=DEFAULT_SLOW_MO_MS,",
        '            args=["--proxy-bypass-list=localhost;127.0.0.1;<-loopback>"],',
        "        )",
        "        context = browser.new_context(viewport=DEFAULT_VIEWPORT, ignore_https_errors=True)",
        "        pg = context.new_page()",
        "        pg.set_default_timeout(DEFAULT_TIMEOUT_MS)",
        "        try:",
        "            yield pg",
        "        finally:",
        "            context.close()",
        "            browser.close()",
        "",
        "",
        "# ==================== 以下为本次实际执行的测试主体代码 ====================",
    ]

    # 去除正文里重复的顶层 import 行，保持文件干净易读
    cleaned_body_lines = []
    for line in raw_code.splitlines():
        stripped = line.strip()
        if stripped in {
            "import allure",
            "import pytest",
            "from playwright.sync_api import Page, expect",
            "from playwright.sync_api import expect, Page",
            "from test_helpers import assert_page_not_blocked",
            "from test_helpers import is_blocked_page_live, assert_page_not_blocked",
        }:
            continue
        cleaned_body_lines.append(line)

    return "\n".join(header) + "\n" + "\n".join(cleaned_body_lines).lstrip("\n") + "\n"
