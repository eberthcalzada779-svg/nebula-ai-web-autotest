"""第 37 项决策 & P0-3 升级：零平台依赖纯独立可运行 .py 测试脚本导出器（带 AST 可运行性自检与真实文件名渲染）。"""

import ast
import re
from typing import Dict, Any, List, Optional, Set, Tuple
from ..models import TestCase, TestRun, Project, HealingLog
from .page_guard import CONFTEST_PAGE_GUARD_SNIPPET

_INLINED_TEST_HELPERS_SYMBOLS: Set[str] = {
    "is_blocked_page_live",
    "assert_page_not_blocked",
    "click_and_follow",
    "visible_first",
    "get_test_credentials",
}

_HEADER_IMPORTED_MODULES: Set[str] = {"os", "pytest", "allure", "test_helpers"}
_HEADER_PLAYWRIGHT_SYMBOLS: Set[str] = {"sync_playwright", "Page", "expect"}
_IMPORT_EXCEPT_NAMES: Set[str] = {"ImportError", "ModuleNotFoundError", "Exception", "BaseException"}


def _is_test_helpers_import_stmt(stmt: ast.stmt) -> bool:
    if isinstance(stmt, ast.ImportFrom):
        return (stmt.module or "").split(".")[0] == "test_helpers"
    if isinstance(stmt, ast.Import):
        return any(a.name.split(".")[0] == "test_helpers" for a in stmt.names)
    return False


def _is_import_except_handler(handler: ast.ExceptHandler) -> bool:
    if handler.type is None:
        return True
    if isinstance(handler.type, ast.Name):
        return handler.type.id in _IMPORT_EXCEPT_NAMES
    if isinstance(handler.type, ast.Tuple):
        return bool(handler.type.elts) and all(
            isinstance(e, ast.Name) and e.id in _IMPORT_EXCEPT_NAMES for e in handler.type.elts
        )
    return False


def _is_empty_or_pass_block(stmts: List[ast.stmt]) -> bool:
    return all(isinstance(s, ast.Pass) for s in stmts)


def _rewrite_import_stmt(stmt: ast.stmt) -> Tuple[bool, List[str]]:
    """
    判定语句是否为可剥离/可重写导入语句，返回 (是否命中处理, 替换后的代码行列表[无缩进])。
    - 对 test_helpers 全部导入精准剥离，并为别名生成绑定赋值（消除 NameError）
    - 对头部已提供标准模块/Playwright 符号安全去重或保留未内联符号
    """
    if isinstance(stmt, ast.ImportFrom) and (stmt.module or "").split(".")[0] == "test_helpers":
        repls: List[str] = []
        for alias in stmt.names:
            if alias.name == "*":
                continue
            target_sym = (
                alias.name
                if alias.name in _INLINED_TEST_HELPERS_SYMBOLS
                else f"getattr(test_helpers, {alias.name!r})"
            )
            if alias.asname and alias.asname != alias.name:
                repls.append(f"{alias.asname} = {target_sym}")
            elif alias.name not in _INLINED_TEST_HELPERS_SYMBOLS:
                repls.append(f"{alias.name} = {target_sym}")
        return True, repls

    if isinstance(stmt, ast.ImportFrom) and stmt.module == "playwright.sync_api" and stmt.level == 0:
        kept_aliases: List[str] = []
        repls = []
        for alias in stmt.names:
            if alias.name in _HEADER_PLAYWRIGHT_SYMBOLS:
                if alias.asname and alias.asname != alias.name:
                    repls.append(f"{alias.asname} = {alias.name}")
            else:
                kept_aliases.append(f"{alias.name} as {alias.asname}" if alias.asname else alias.name)
        if kept_aliases:
            repls.insert(0, f"from playwright.sync_api import {', '.join(kept_aliases)}")
        return True, repls

    if isinstance(stmt, ast.Import):
        has_target = any(a.name in _HEADER_IMPORTED_MODULES for a in stmt.names)
        if not has_target:
            return False, []
        kept_mods: List[str] = []
        repls = []
        for alias in stmt.names:
            if alias.name in _HEADER_IMPORTED_MODULES:
                if alias.asname and alias.asname != alias.name:
                    repls.append(f"{alias.asname} = {alias.name}")
            else:
                kept_mods.append(f"{alias.name} as {alias.asname}" if alias.asname else alias.name)
        if kept_mods:
            repls.insert(0, f"import {', '.join(kept_mods)}")
        return True, repls

    return False, []


def _strip_and_rewrite_body(raw_code: str) -> str:
    """使用 AST 精确剥离/重写 test_helpers 及头部重复导入（支持多行括号、别名、try/except 与空块补 pass）。"""
    if not raw_code or not raw_code.strip():
        return ""
    tree = ast.parse(raw_code)
    lines = raw_code.splitlines()

    # 记录语句级替换：Tuple[start_line(1-based), end_line(1-based), replacement_lines(含缩进)]
    edits: List[Tuple[int, int, List[str]]] = []

    def _get_indent(lineno: int) -> str:
        if 1 <= lineno <= len(lines):
            m = re.match(r"^[ \t]*", lines[lineno - 1])
            return m.group(0) if m else ""
        return ""

    def _process_stmt_list(stmts: List[ast.stmt], ensure_non_empty: bool) -> None:
        if not stmts:
            return
        removed_indices: Set[int] = set()
        produced_content = False

        for idx, stmt in enumerate(stmts):
            if isinstance(stmt, ast.Try):
                body_has_th = any(_is_test_helpers_import_stmt(s) for s in stmt.body)
                all_body_th_or_pass = bool(stmt.body) and all(
                    _is_test_helpers_import_stmt(s) or isinstance(s, ast.Pass) for s in stmt.body
                )
                all_handlers_import = bool(stmt.handlers) and all(_is_import_except_handler(h) for h in stmt.handlers)
                if (
                    body_has_th
                    and all_body_th_or_pass
                    and all_handlers_import
                    and _is_empty_or_pass_block(stmt.orelse)
                    and _is_empty_or_pass_block(stmt.finalbody)
                ):
                    indent = _get_indent(stmt.lineno)
                    try_repls: List[str] = []
                    for inner in stmt.body:
                        if _is_test_helpers_import_stmt(inner):
                            _, inner_repls = _rewrite_import_stmt(inner)
                            try_repls.extend(f"{indent}{r}" for r in inner_repls)
                    edits.append((stmt.lineno, stmt.end_lineno or stmt.lineno, try_repls))
                    removed_indices.add(idx)
                    if try_repls:
                        produced_content = True
                    continue

            handled, repls = _rewrite_import_stmt(stmt)
            if handled:
                indent = _get_indent(stmt.lineno)
                indented_repls = [f"{indent}{r}" for r in repls]
                edits.append((stmt.lineno, stmt.end_lineno or stmt.lineno, indented_repls))
                removed_indices.add(idx)
                if indented_repls:
                    produced_content = True
                continue

            produced_content = True
            # 递归处理复合语句子块
            for child_attr in ("body", "orelse", "finalbody"):
                sub = getattr(stmt, child_attr, None)
                if isinstance(sub, list) and sub:
                    _process_stmt_list(sub, ensure_non_empty=True)
            if isinstance(stmt, ast.Try):
                for h in stmt.handlers:
                    if h.body:
                        _process_stmt_list(h.body, ensure_non_empty=True)
            elif hasattr(stmt, "cases") and isinstance(getattr(stmt, "cases"), list):
                for case_node in getattr(stmt, "cases"):
                    if getattr(case_node, "body", None):
                        _process_stmt_list(case_node.body, ensure_non_empty=True)

        if ensure_non_empty and len(removed_indices) == len(stmts) and not produced_content:
            first_stmt = stmts[0]
            indent = _get_indent(first_stmt.lineno)
            # 找到第一条语句对应的编辑，把第一条替换改为保留 pass
            for i in range(len(edits) - 1, -1, -1):
                if edits[i][0] == first_stmt.lineno:
                    edits[i] = (edits[i][0], edits[i][1], [f"{indent}pass"])
                    break

    _process_stmt_list(tree.body, ensure_non_empty=False)

    if not edits:
        return raw_code

    # 按行号逆序应用行区间替换
    edits_sorted = sorted(edits, key=lambda x: (x[0], x[1]), reverse=True)
    result_lines = list(lines)
    for start_ln, end_ln, repl_lines in edits_sorted:
        result_lines[start_ln - 1 : end_ln] = repl_lines

    return "\n".join(result_lines)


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
    base_url = (project.base_url if project and project.base_url else "http://127.0.0.1:8000/mall")
    timeout_ms = ((project.timeout_sec if project else None) or 30) * 1000
    vp_w = (project.viewport_width if project else None) or 1280
    vp_h = (project.viewport_height if project else None) or 720
    slow_mo = (run.slow_mo_ms if (run and run.slow_mo_ms is not None) else 200)
    raw_code = (run.executed_script_code if (run and run.executed_script_code) else case.script_code) or ""

    meta_check = inspect_script_code(raw_code)
    if (not allow_empty) and (not meta_check["valid_syntax"] or meta_check["test_func_count"] == 0):
        raise ValueError("该记录尚未生成有效测试脚本（test_* 函数数为 0），禁止导出空壳 .py 文件")

    safe_filename = re.sub(r"[^a-zA-Z0-9_\u4e00-\u9fa5]+", "_", case.title or "")[:32].strip("_") or f"case_{case.id}"

    def _sanitize_docstring_text(val: Any) -> str:
        s = " ".join(part.strip() for part in str(val or "").splitlines() if part.strip())
        return s.replace('"""', "'''").strip()

    def _format_comment_field(label: str, val: Any) -> List[str]:
        parts = [part.strip() for part in str(val or "").splitlines() if part.strip()]
        if not parts:
            return [f"# - {label}：无"]
        out_lines = [f"# - {label}：{parts[0]}"]
        for extra in parts[1:]:
            out_lines.append(f"#   {extra}")
        return out_lines

    real_filename = _sanitize_docstring_text(output_filename or f"test_{safe_filename}.py")
    safe_project_name = _sanitize_docstring_text(project.name if project else "未指定项目")
    safe_module_name = _sanitize_docstring_text(case.module_name)
    safe_case_title = _sanitize_docstring_text(case.title)
    safe_base_url = _sanitize_docstring_text(base_url)
    status_line = _sanitize_docstring_text(
        f"最近执行编号：{run.run_code} ｜ 状态：{run.status} ｜ 归因：{run.failure_category}"
        if run
        else "状态：尚未执行（静态导出）"
    )
    heal_lines: List[str] = []
    if healing_log and healing_log.is_success:
        heal_lines = [
            "# 【AI 自愈留痕说明】（平台绝未篡改您的原始上传文档）",
            *_format_comment_field("失效原定位器", healing_log.failed_locator),
            *_format_comment_field("AI 自愈新定位器", healing_log.suggested_locator),
            *_format_comment_field("自愈原因", healing_log.heal_reason),
            *_format_comment_field("原文档修订建议", healing_log.doc_revision_advice),
        ]

    header = [
        "# -*- coding: utf-8 -*-",
        '"""',
        "========================================================================",
        "【独立可运行自动化测试脚本 — 由 AI 辅助 Web 自动化测试平台导出】",
        f"所属项目：{safe_project_name}",
        f"功能模块：{safe_module_name}",
        f"用例标题：{safe_case_title}",
        f"被测地址：{safe_base_url}",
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
        f'DEFAULT_TARGET_URL = os.environ.get("TARGET_BASE_URL", {safe_base_url!r})',
        f"DEFAULT_SLOW_MO_MS = {slow_mo}",
        f"DEFAULT_TIMEOUT_MS = {timeout_ms}",
        "DEFAULT_VIEWPORT = {\"width\": " + str(vp_w) + ", \"height\": " + str(vp_h) + "}",
        CONFTEST_PAGE_GUARD_SNIPPET,
        "",
        "class _StandaloneTestHelpers:",
        "    is_blocked_page_live = staticmethod(is_blocked_page_live)",
        "    assert_page_not_blocked = staticmethod(assert_page_not_blocked)",
        "    click_and_follow = staticmethod(click_and_follow)",
        "    visible_first = staticmethod(visible_first)",
        "    get_test_credentials = staticmethod(get_test_credentials)",
        "",
        "",
        "test_helpers = _StandaloneTestHelpers()",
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

    # AST 精确剥离/重写 test_helpers 与重复顶层导入（覆盖多行括号导入、别名绑定、try/except ImportError 与空块补 pass）
    try:
        cleaned_body = _strip_and_rewrite_body(raw_code)
    except SyntaxError as exc:
        if not allow_empty:
            raise ValueError(f"源测试脚本存在语法错误（第 {exc.lineno} 行）：{exc.msg}") from exc
        cleaned_body = raw_code

    final_code = "\n".join(header) + "\n" + cleaned_body.lstrip("\n")
    if not final_code.endswith("\n"):
        final_code += "\n"

    # 最终强制执行 ast.parse 语法终检，100% 阻断残缺语法导出
    try:
        ast.parse(final_code)
    except SyntaxError as exc:
        raise ValueError(f"独立导出脚本语法终检失败（第 {exc.lineno} 行）：{exc.msg}") from exc

    return final_code
