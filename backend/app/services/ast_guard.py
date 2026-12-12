"""Python AST 白名单静态安全校验守卫，严防 AI 生成脚本包含越权系统调用。"""

import ast
from typing import Dict, Any, List, Set, Tuple

# 允许导入的顶层安全模块白名单（仅限测试框架与只读纯计算标准库）
ALLOWED_MODULES: Set[str] = {
    "pytest",
    "allure",
    "re",
    "json",
    "math",
    "time",
    "datetime",
    "urllib",
    "base64",
    "uuid",
    "string",
    "decimal",
    "collections",
    "itertools",
    "typing",
    "playwright",
    "test_helpers",
}

# 明确禁止的危险内置函数或属性调用
FORBIDDEN_CALLS: Set[str] = {
    "eval",
    "exec",
    "compile",
    "__import__",
    "open",
    "input",
    "breakpoint",
    "globals",
    "locals",
    "vars",
    "delattr",
    "setattr",
    "getattr",
}

# 明确禁止导入的危险模块（额外双保险）
FORBIDDEN_MODULES: Set[str] = {
    "os",
    "sys",
    "subprocess",
    "shutil",
    "socket",
    "http",
    "requests",
    "httpx",
    "pathlib",
    "ctypes",
    "importlib",
    "pickle",
    "marshal",
    "tempfile",
    "multiprocessing",
    "threading",
    "signal",
}


def _lint_playwright_api_and_assertions(tree: ast.AST, allow_captcha_target: bool = False) -> Tuple[List[str], List[str]]:
    """
    Playwright Python API 静态防呆与假阳性弱断言 Lint：
    - 拦截 Playwright Python 不存在的方法（如 page.wait_for_response）
    - 拦截 expect(BrowserContext) / expect(Response).to_have_status(...) 等非法断言类型
    - 拦截恒真标题正则 to_have_title(re.compile(r'.+')) 等高危假阳性弱断言
    - 校验 test_* 函数必须包含至少一条有效 assert 或 expect 断言
    """
    lint_errors: List[str] = []
    lint_warnings: List[str] = []

    invalid_expect_var_names = {"context", "ctx", "browser", "resp", "response", "nav_resp", "login_resp", "order_resp", "logout_resp"}

    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            # 1. 拦截 page.wait_for_response(...)（Playwright Python 同步 API 应使用 with page.expect_response(...)）
            if isinstance(node.func, ast.Attribute) and node.func.attr == "wait_for_response":
                lint_errors.append(
                    f"第 {node.lineno} 行 Playwright API 误用：同步 API 不存在 .wait_for_response()，请改用 `with page.expect_response(...) as resp_info:`"
                )

            # 1b. 拦截已废弃的 page.expect_navigation(...)（易引发 20s 假超时或漏捕新标签页）
            if isinstance(node.func, ast.Attribute) and node.func.attr == "expect_navigation":
                lint_errors.append(
                    f"第 {node.lineno} 行 Playwright API 已废弃：请勿使用 .expect_navigation()，请改用点击后 `expect(page).to_have_url(...)` / `page.wait_for_url(...)` 或新标签页 `with page.context.expect_page()`"
                )

            # 2. 拦截 expect(...).to_have_status(...)（Playwright Python 无此方法）
            if isinstance(node.func, ast.Attribute) and node.func.attr == "to_have_status":
                lint_errors.append(
                    f"第 {node.lineno} 行 Playwright API 误用：Playwright Python 不支持 .to_have_status()，请改用 `assert resp.status == 200`"
                )

            # 3. 拦截 expect(context) / expect(response) 等非 Page/Locator 参数
            if isinstance(node.func, ast.Name) and node.func.id == "expect" and node.args:
                arg0 = node.args[0]
                if isinstance(arg0, ast.Name) and arg0.id.lower() in invalid_expect_var_names:
                    lint_errors.append(
                        f"第 {node.lineno} 行 Playwright API 误用：expect({arg0.id}) 不支持 BrowserContext/Response 类型，请改用原生 `assert` 断言"
                    )

            # 4. 拦截恒真弱断言：expect(page).to_have_title(re.compile(r'.+')) 或 r'.*'
            if isinstance(node.func, ast.Attribute) and node.func.attr == "to_have_title" and node.args:
                arg0 = node.args[0]
                if (
                    isinstance(arg0, ast.Call)
                    and isinstance(arg0.func, ast.Attribute)
                    and arg0.func.attr == "compile"
                    and arg0.args
                    and isinstance(arg0.args[0], ast.Constant)
                    and isinstance(arg0.args[0].value, str)
                    and arg0.args[0].value.strip() in {".+", ".*", "^.+$", "^.*$", r"\S+"}
                ):
                    lint_errors.append(
                        f"第 {node.lineno} 行检测到恒真标题弱断言 to_have_title(re.compile('{arg0.args[0].value}'))，易导致拦截页假通过，请改为具体业务标题或关键元素断言"
                    )

        elif isinstance(node, ast.FunctionDef) and node.name.startswith("test_"):
            has_assert = False
            for sub in ast.walk(node):
                if isinstance(sub, ast.Assert):
                    has_assert = True
                    break
                if isinstance(sub, ast.Call):
                    if isinstance(sub.func, ast.Name) and sub.func.id == "expect":
                        has_assert = True
                        break
                    if isinstance(sub.func, ast.Attribute) and sub.func.attr == "skip":
                        has_assert = True
                        break
            if not has_assert:
                lint_errors.append(f"第 {node.lineno} 行测试函数 {node.name} 缺少有效断言（assert / expect），存在假通过风险")

    return lint_errors, lint_warnings


def validate_script_ast(code: str, strict_playwright_lint: bool = True, allow_captcha_target: bool = False) -> Dict[str, Any]:
    """
    校验脚本语法合法性、AST 白名单安全性与 Playwright Python API 静态防呆 Lint。
    返回: {"safe": bool, "errors": List[str], "warnings": List[str], "test_functions": List[str], "lint_errors": List[str]}
    """
    errors: List[str] = []
    warnings: List[str] = []
    lint_errors: List[str] = []
    test_functions: List[str] = []

    if not code or not code.strip():
        return {"safe": False, "errors": ["脚本内容为空"], "warnings": [], "test_functions": [], "lint_errors": []}

    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        return {
            "safe": False,
            "errors": [f"Python 语法错误（第 {exc.lineno} 行）：{exc.msg}"],
            "warnings": [],
            "test_functions": [],
            "lint_errors": [],
        }

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root_mod = alias.name.split(".")[0]
                if root_mod in FORBIDDEN_MODULES or root_mod not in ALLOWED_MODULES:
                    errors.append(f"第 {node.lineno} 行禁止导入模块：{alias.name}（仅允许 pytest/allure/playwright/re/json/base64/datetime 等白名单模块）")
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            root_mod = mod.split(".")[0]
            if root_mod in FORBIDDEN_MODULES or root_mod not in ALLOWED_MODULES:
                errors.append(f"第 {node.lineno} 行禁止从模块导入：{mod}")
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id in FORBIDDEN_CALLS:
                errors.append(f"第 {node.lineno} 行禁止调用危险内置函数：{node.func.id}()")
            elif isinstance(node.func, ast.Attribute):
                if node.func.attr in {"system", "popen", "Popen", "run", "remove", "unlink", "rmdir"}:
                    if not (isinstance(node.func.value, ast.Name) and node.func.value.id in {"page", "locator", "browser", "context"}):
                        errors.append(f"第 {node.lineno} 行检测到疑似高危方法调用：.{node.func.attr}()")
                if node.func.attr == "sleep":
                    warnings.append(f"第 {node.lineno} 行检测到 sleep 硬等待，建议改用 Playwright expect 自动等待以提升稳定性")
        elif isinstance(node, ast.FunctionDef):
            if node.name.startswith("test_"):
                test_functions.append(node.name)

    if not test_functions:
        warnings.append("未检测到以 test_ 开头的 pytest 测试函数，执行时可能无法收集用例")

    if strict_playwright_lint:
        l_errs, l_warns = _lint_playwright_api_and_assertions(tree, allow_captcha_target=allow_captcha_target)
        lint_errors.extend(l_errs)
        warnings.extend(l_warns)
        errors.extend(l_errs)

    return {
        "safe": len(errors) == 0,
        "errors": errors,
        "warnings": warnings,
        "test_functions": test_functions,
        "lint_errors": lint_errors,
    }
