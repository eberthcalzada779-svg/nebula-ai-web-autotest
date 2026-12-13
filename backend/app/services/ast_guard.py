"""Python AST 白名单静态安全校验守卫，严防 AI 生成脚本包含越权系统调用。"""

import ast
import re
from typing import Dict, Any, List, Optional, Set, Tuple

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

            # 5. 拦截非法混合 CSS/Playwright 引擎逗号选择器（如 "div.price, text=缺货" 会触发 Playwright CSS 解析异常）
            if isinstance(node.func, ast.Attribute) and node.func.attr == "locator" and node.args:
                arg0 = node.args[0]
                if isinstance(arg0, ast.Constant) and isinstance(arg0.value, str) and "," in arg0.value:
                    sel = arg0.value
                    # 忽略引号内逗号后按顶层逗号拆分片段
                    parts = [p.strip() for p in re.split(r",(?=(?:[^\"']*[\"'][^\"']*[\"'])*[^\"']*$)", sel) if p.strip()]
                    if len(parts) >= 2:
                        has_engine_prefix = any(re.match(r"^(?:text|xpath|id|role|data-testid)\s*=", p, re.I) for p in parts)
                        has_non_engine = any(not re.match(r"^(?:text|xpath|id|role|data-testid)\s*=", p, re.I) for p in parts)
                        if has_engine_prefix and has_non_engine:
                            lint_errors.append(
                                f"第 {node.lineno} 行非法混合选择器 locator({sel!r})：禁止将 text=/xpath= 等引擎前缀与 CSS 选择器用逗号混写，请改用 .or_(page.get_by_text(...)) 或统一使用 :has-text(...)"
                            )

        elif isinstance(node, (ast.With, ast.AsyncWith)):
            # 6. 拦截 with ...expect_response(...): 作用域内仅调用 page.request.* 而无 UI 动作的死锁误用
            has_expect_response = any(
                isinstance(item.context_expr, ast.Call)
                and isinstance(item.context_expr.func, ast.Attribute)
                and item.context_expr.func.attr == "expect_response"
                for item in node.items
            )
            if has_expect_response:
                _ui_action_attrs = {
                    "click",
                    "dblclick",
                    "fill",
                    "type",
                    "press",
                    "press_sequentially",
                    "check",
                    "uncheck",
                    "select_option",
                    "set_input_files",
                    "hover",
                    "focus",
                    "tap",
                    "dispatch_event",
                    "goto",
                    "reload",
                    "go_back",
                    "go_forward",
                    "evaluate",
                    "drag_to",
                    "submit",
                }
                has_request_call = False
                has_ui_action = False
                for stmt in node.body:
                    for sub in ast.walk(stmt):
                        if not isinstance(sub, ast.Call):
                            continue
                        fn = sub.func
                        if (
                            isinstance(fn, ast.Attribute)
                            and fn.attr in {"get", "post", "put", "delete", "patch", "fetch", "head"}
                            and isinstance(fn.value, ast.Attribute)
                            and fn.value.attr == "request"
                        ):
                            has_request_call = True
                        elif isinstance(fn, ast.Name) and fn.id == "click_and_follow":
                            has_ui_action = True
                        elif isinstance(fn, ast.Attribute):
                            if fn.attr == "click_and_follow":
                                has_ui_action = True
                            elif fn.attr in _ui_action_attrs and not (
                                isinstance(fn.value, ast.Attribute) and fn.value.attr == "request"
                            ):
                                has_ui_action = True
                if has_request_call and not has_ui_action:
                    lint_errors.append(
                        f"第 {node.lineno} 行死锁误用：with ...expect_response(...) 作用域内仅调用了 page.request.* 而无任何 UI 页面/定位器操作，expect_response 无法捕获 APIRequestContext 请求并会必然超时"
                    )

        elif isinstance(node, ast.Try):
            # 7. 拦截无意义的 try: from test_helpers import ... except ImportError: 包裹写法
            has_test_helpers_import = False
            for st in node.body:
                if isinstance(st, ast.ImportFrom) and (st.module or "").split(".")[0] == "test_helpers":
                    has_test_helpers_import = True
                    break
                if isinstance(st, ast.Import) and any(a.name.split(".")[0] == "test_helpers" for a in st.names):
                    has_test_helpers_import = True
                    break
            if has_test_helpers_import and node.handlers:
                catches_import = False
                for h in node.handlers:
                    if h.type is None:
                        catches_import = True
                        break
                    if isinstance(h.type, ast.Name) and h.type.id in {"ImportError", "ModuleNotFoundError", "Exception", "BaseException"}:
                        catches_import = True
                        break
                    if isinstance(h.type, ast.Tuple) and any(
                        isinstance(elt, ast.Name) and elt.id in {"ImportError", "ModuleNotFoundError", "Exception", "BaseException"}
                        for elt in h.type.elts
                    ):
                        catches_import = True
                        break
                if catches_import:
                    lint_errors.append(
                        f"第 {node.lineno} 行禁止使用 try/except 包裹导入 test_helpers：运行期与独立导出均已保障可用，请直接在顶层编写 `from test_helpers import ...`"
                    )

        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            # 8. 静态 UnboundLocalError 检查：函数体内直接对 page 赋值且 page 不在形参或 nonlocal/global 声明中
            params: Set[str] = (
                {a.arg for a in node.args.posonlyargs}
                | {a.arg for a in node.args.args}
                | {a.arg for a in node.args.kwonlyargs}
            )
            if node.args.vararg:
                params.add(node.args.vararg.arg)
            if node.args.kwarg:
                params.add(node.args.kwarg.arg)

            declared_nonlocal_global: Set[str] = set()
            page_assign_lines: List[int] = []

            def _collect_target_names(target_node: ast.AST) -> List[str]:
                if isinstance(target_node, ast.Name):
                    return [target_node.id]
                if isinstance(target_node, (ast.Tuple, ast.List)):
                    names: List[str] = []
                    for elt in target_node.elts:
                        names.extend(_collect_target_names(elt))
                    return names
                if isinstance(target_node, ast.Starred):
                    return _collect_target_names(target_node.value)
                return []

            def _walk_func_shallow(cur: ast.AST) -> None:
                for child in ast.iter_child_nodes(cur):
                    if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                        continue
                    if isinstance(child, (ast.Global, ast.Nonlocal)):
                        declared_nonlocal_global.update(child.names)
                    elif isinstance(child, ast.Assign):
                        if any("page" in _collect_target_names(t) for t in child.targets):
                            page_assign_lines.append(child.lineno)
                    elif isinstance(child, ast.AnnAssign):
                        if "page" in _collect_target_names(child.target):
                            page_assign_lines.append(child.lineno)
                    elif isinstance(child, ast.AugAssign):
                        if "page" in _collect_target_names(child.target):
                            page_assign_lines.append(child.lineno)
                    _walk_func_shallow(child)

            _walk_func_shallow(node)
            if page_assign_lines and "page" not in params and "page" not in declared_nonlocal_global:
                lint_errors.append(
                    f"第 {page_assign_lines[0]} 行潜在 UnboundLocalError（函数 {node.name}）：嵌套函数内禁止直接对 `page` 重新赋值以免触发 `UnboundLocalError`，请将 `page` 作为参数传入并 return"
                )

            if isinstance(node, ast.FunctionDef) and node.name.startswith("test_"):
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

    # 9. 拦截非 finally 清理区将 assert 断言包裹在静默 except: pass 中吞掉失败
    def _walk_check_silent_assert(cur: ast.AST, in_finally: bool = False) -> None:
        if isinstance(cur, ast.Try):
            if (not in_finally) and cur.handlers:
                has_assert_in_try = any(
                    isinstance(sub, ast.Assert)
                    for stmt in cur.body
                    for sub in ast.walk(stmt)
                )
                has_silent_pass = any(
                    len(h.body) == 1 and isinstance(h.body[0], ast.Pass)
                    for h in cur.handlers
                )
                if has_assert_in_try and has_silent_pass:
                    lint_errors.append(
                        f"第 {cur.lineno} 行禁止在非 finally 清理区将 assert 断言包裹在静默 `except: pass` 中，避免吞掉真实校验失败"
                    )
            for stmt in cur.body:
                _walk_check_silent_assert(stmt, in_finally=in_finally)
            for h in cur.handlers:
                for stmt in h.body:
                    _walk_check_silent_assert(stmt, in_finally=in_finally)
            for stmt in cur.orelse:
                _walk_check_silent_assert(stmt, in_finally=in_finally)
            for stmt in cur.finalbody:
                _walk_check_silent_assert(stmt, in_finally=True)
            return
        for child in ast.iter_child_nodes(cur):
            _walk_check_silent_assert(child, in_finally=in_finally)

    _walk_check_silent_assert(tree, in_finally=False)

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


_CORE_BIZ_EXPECT_METHODS: Set[str] = {
    "to_have_url",
    "to_have_title",
    "to_have_text",
    "to_contain_text",
    "to_have_value",
    "to_have_values",
    "to_have_count",
    "to_have_attribute",
    "to_have_class",
    "to_be_checked",
    "to_have_js_property",
}


_EMPTY_STRING_EXPECT_METHODS: Set[str] = {
    "to_contain_text",
    "to_have_text",
    "to_have_value",
}

_TAUTOLOGY_REGEX_PATTERNS: Set[str] = {
    "",
    ".*",
    ".+",
    "^.*$",
    "^.+$",
    ".*?",
    ".+?",
    "^.*?$",
    "^.+?$",
    r"\s*",
    r"\S*",
    r"\S+",
    r"[\s\S]*",
    r"[\s\S]+",
    r"^[\s\S]*$",
    r"^[\s\S]+$",
}

_UNSENT = object()


def _eval_static_value(node: ast.AST) -> Any:
    """仅对纯常量字面量及确定性算术/容器表达式做安全静态求值；无法静态确定则返回 _UNSENT。"""
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.Tuple):
        vals = [_eval_static_value(e) for e in node.elts]
        return tuple(vals) if all(v is not _UNSENT for v in vals) else _UNSENT
    if isinstance(node, ast.List):
        vals = [_eval_static_value(e) for e in node.elts]
        return list(vals) if all(v is not _UNSENT for v in vals) else _UNSENT
    if isinstance(node, ast.Set):
        vals = [_eval_static_value(e) for e in node.elts]
        if any(v is _UNSENT for v in vals):
            return _UNSENT
        try:
            return set(vals)
        except TypeError:
            return _UNSENT
    if isinstance(node, ast.Dict):
        if any(k is None for k in node.keys):
            return _UNSENT
        ks = [_eval_static_value(k) for k in node.keys]
        vs = [_eval_static_value(v) for v in node.values]
        if any(k is _UNSENT for k in ks) or any(v is _UNSENT for v in vs):
            return _UNSENT
        try:
            return dict(zip(ks, vs))
        except TypeError:
            return _UNSENT
    if isinstance(node, ast.UnaryOp):
        v = _eval_static_value(node.operand)
        if v is _UNSENT:
            return _UNSENT
        try:
            if isinstance(node.op, ast.Not):
                return not v
            if isinstance(node.op, ast.UAdd):
                return +v
            if isinstance(node.op, ast.USub):
                return -v
            if isinstance(node.op, ast.Invert):
                return ~v
        except Exception:
            return _UNSENT
    if isinstance(node, ast.BinOp):
        left = _eval_static_value(node.left)
        right = _eval_static_value(node.right)
        if left is _UNSENT or right is _UNSENT:
            return _UNSENT
        try:
            if isinstance(node.op, ast.Add):
                return left + right
            if isinstance(node.op, ast.Sub):
                return left - right
            if isinstance(node.op, ast.Mult):
                if isinstance(left, (str, bytes, list, tuple)) and isinstance(right, int) and right > 1000:
                    return _UNSENT
                return left * right
            if isinstance(node.op, ast.Div):
                return left / right
            if isinstance(node.op, ast.FloorDiv):
                return left // right
            if isinstance(node.op, ast.Mod):
                return left % right
        except Exception:
            return _UNSENT
    if isinstance(node, ast.Compare):
        res = _eval_static_compare(node)
        return _UNSENT if res is None else res
    if isinstance(node, ast.BoolOp):
        res = _eval_static_truthiness(node)
        return _UNSENT if res is None else res
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and not node.keywords:
        arg_vals = [_eval_static_value(a) for a in node.args]
        if any(v is _UNSENT for v in arg_vals):
            return _UNSENT
        fn_name = node.func.id
        try:
            if fn_name == "bool" and len(arg_vals) == 1:
                return bool(arg_vals[0])
            if fn_name == "len" and len(arg_vals) == 1:
                return len(arg_vals[0])
            if fn_name == "str" and len(arg_vals) <= 1:
                return str(*arg_vals)
            if fn_name == "int" and 1 <= len(arg_vals) <= 2:
                return int(*arg_vals)
            if fn_name == "float" and len(arg_vals) <= 1:
                return float(*arg_vals)
            if fn_name == "abs" and len(arg_vals) == 1:
                return abs(arg_vals[0])
            if fn_name == "all" and len(arg_vals) == 1:
                return all(arg_vals[0])
            if fn_name == "any" and len(arg_vals) == 1:
                return any(arg_vals[0])
            if fn_name == "list" and len(arg_vals) <= 1:
                return list(*arg_vals)
            if fn_name == "tuple" and len(arg_vals) <= 1:
                return tuple(*arg_vals)
            if fn_name == "set" and len(arg_vals) <= 1:
                return set(*arg_vals)
            if fn_name == "min" and len(arg_vals) >= 1:
                return min(*arg_vals)
            if fn_name == "max" and len(arg_vals) >= 1:
                return max(*arg_vals)
            if fn_name == "sum" and 1 <= len(arg_vals) <= 2:
                return sum(*arg_vals)
            if fn_name == "round" and 1 <= len(arg_vals) <= 2:
                return round(*arg_vals)
        except Exception:
            return _UNSENT
    return _UNSENT


def _eval_static_compare(node: ast.Compare) -> Optional[bool]:
    """安全静态求值常量比较表达式（如 1 == 1、'a' in 'a'、2 > 1）。"""
    cur = _eval_static_value(node.left)
    if cur is _UNSENT:
        return None
    for op, comp in zip(node.ops, node.comparators):
        nxt = _eval_static_value(comp)
        if nxt is _UNSENT:
            return None
        try:
            if isinstance(op, ast.Eq):
                ok = cur == nxt
            elif isinstance(op, ast.NotEq):
                ok = cur != nxt
            elif isinstance(op, ast.Lt):
                ok = cur < nxt
            elif isinstance(op, ast.LtE):
                ok = cur <= nxt
            elif isinstance(op, ast.Gt):
                ok = cur > nxt
            elif isinstance(op, ast.GtE):
                ok = cur >= nxt
            elif isinstance(op, ast.Is):
                ok = cur is nxt
            elif isinstance(op, ast.IsNot):
                ok = cur is not nxt
            elif isinstance(op, ast.In):
                ok = cur in nxt
            elif isinstance(op, ast.NotIn):
                ok = cur not in nxt
            else:
                return None
        except Exception:
            return None
        if not ok:
            return False
        cur = nxt
    return True


def _eval_static_truthiness(expr: ast.AST) -> Optional[bool]:
    """
    判断表达式在静态 AST 层是否可确定为恒真（True）或恒假（False），
    支持短路逻辑（如 `True or ...` / `False and ...`）、`not False` 及常量比较。
    无法确定时返回 None。
    """
    if isinstance(expr, ast.BoolOp):
        if isinstance(expr.op, ast.Or):
            all_false = True
            for v in expr.values:
                tv = _eval_static_truthiness(v)
                if tv is True:
                    return True
                if tv is None:
                    all_false = False
            return False if all_false else None
        if isinstance(expr.op, ast.And):
            all_true = True
            for v in expr.values:
                tv = _eval_static_truthiness(v)
                if tv is False:
                    return False
                if tv is None:
                    all_true = False
            return True if all_true else None
    if isinstance(expr, ast.UnaryOp) and isinstance(expr.op, ast.Not):
        tv = _eval_static_truthiness(expr.operand)
        return None if tv is None else (not tv)
    if isinstance(expr, ast.Compare):
        return _eval_static_compare(expr)
    if isinstance(expr, (ast.List, ast.Tuple, ast.Set)):
        return len(expr.elts) > 0
    if isinstance(expr, ast.Dict):
        return len(expr.keys) > 0
    val = _eval_static_value(expr)
    if val is not _UNSENT:
        return bool(val)
    return None


def _get_expect_primary_arg(call_node: ast.Call) -> Optional[ast.AST]:
    if call_node.args:
        return call_node.args[0]
    for kw in call_node.keywords:
        if kw.arg == "expected":
            return kw.value
    return None


def _is_empty_string_expect(call_node: ast.Call) -> bool:
    if not (isinstance(call_node.func, ast.Attribute) and call_node.func.attr in _EMPTY_STRING_EXPECT_METHODS):
        return False
    arg = _get_expect_primary_arg(call_node)
    if arg is None:
        return False
    if isinstance(arg, ast.Constant) and isinstance(arg.value, str) and arg.value == "":
        return True
    if isinstance(arg, (ast.List, ast.Tuple)) and arg.elts:
        return all(isinstance(e, ast.Constant) and isinstance(e.value, str) and e.value == "" for e in arg.elts)
    return False


def _extract_re_flags(node: ast.AST) -> int:
    """提取 re.compile(..., flags=...) 中可静态识别的标准正则标志位。"""
    _flag_map = {
        "I": re.I,
        "IGNORECASE": re.IGNORECASE,
        "M": re.M,
        "MULTILINE": re.MULTILINE,
        "S": re.S,
        "DOTALL": re.DOTALL,
        "A": re.A,
        "ASCII": re.ASCII,
        "X": re.X,
        "VERBOSE": re.VERBOSE,
    }
    if isinstance(node, ast.Constant) and isinstance(node.value, int):
        return int(node.value)
    if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "re":
        return int(_flag_map.get(node.attr, 0))
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
        return _extract_re_flags(node.left) | _extract_re_flags(node.right)
    return 0


def _is_tautology_regex_node(node: ast.AST) -> bool:
    if not (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "compile"
        and node.args
    ):
        return False
    pat_val = _eval_static_value(node.args[0])
    if not isinstance(pat_val, str):
        return False
    pat = pat_val.strip()
    if pat in _TAUTOLOGY_REGEX_PATTERNS:
        return True
    flags = 0
    if len(node.args) >= 2:
        flags = _extract_re_flags(node.args[1])
    else:
        for kw in node.keywords:
            if kw.arg == "flags":
                flags = _extract_re_flags(kw.value)
                break
    try:
        compiled = re.compile(pat_val, flags)
    except re.error:
        return False
    # 1. 可同时匹配空串 "" 与无关非空探针串的花式恒通配正则（如 (?:.*)、a|、\s*、[a-z]*）
    if compiled.search("") is not None and compiled.search("__non_empty_probe_xyz__") is not None:
        return True
    # 2. 非空纯元字符通配正则（如 (?:.+)、(.+)、\S+、^[\s\S]+$）
    if len(pat) <= 24 and re.fullmatch(r"[\^\$\.\*\+\?\(\)\[\]\{\}:,\\sSwWdD\|]+", pat):
        if compiled.search("__non_empty_probe_xyz__") is not None and compiled.search("x") is not None:
            return True
    return False


def _is_tautology_regex_expect(call_node: ast.Call) -> bool:
    if not (isinstance(call_node.func, ast.Attribute) and call_node.func.attr in _CORE_BIZ_EXPECT_METHODS):
        return False
    arg = _get_expect_primary_arg(call_node)
    if arg is None:
        return False
    if _is_tautology_regex_node(arg):
        return True
    if isinstance(arg, (ast.List, ast.Tuple)) and arg.elts:
        return any(_is_tautology_regex_node(e) for e in arg.elts)
    return False


def _subtree_has_assertion(node: ast.AST) -> bool:
    for sub in ast.walk(node):
        if isinstance(sub, ast.Assert):
            return True
        if isinstance(sub, ast.Call) and isinstance(sub.func, ast.Name) and sub.func.id == "expect":
            return True
    return False


def _extract_assertion_metrics(tree: ast.AST) -> Dict[str, Any]:
    test_funcs: List[str] = []
    assert_count = 0
    expect_count = 0
    biz_expect_count = 0
    skip_count = 0
    except_count = 0
    trivial_assert_true = 0
    trivial_assert_const_count = 0
    empty_text_assert_count = 0
    tautology_regex_assert_count = 0
    unconditional_assertion_count = 0
    conditional_assertion_count = 0
    false_branch_assert_count = 0

    # 收集同文件内函数定义，构建静态调用图，仅统计从 def test_* 静态可达的函数体（彻底排除死函数绕过）
    func_defs: Dict[str, ast.AST] = {}
    test_func_nodes: List[ast.AST] = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            func_defs[node.name] = node
            if node.name.startswith("test_"):
                test_funcs.append(node.name)
                test_func_nodes.append(node)

    visited_scopes: Set[Tuple[str, bool]] = set()
    counted_assert_nodes: Set[int] = set()
    counted_expect_nodes: Set[int] = set()
    counted_biz_nodes: Set[int] = set()
    counted_except_nodes: Set[int] = set()
    counted_skip_nodes: Set[int] = set()
    counted_false_if_nodes: Set[int] = set()
    counted_uncond_nodes: Set[int] = set()
    counted_cond_nodes: Set[int] = set()

    def _record_assert_node(node: ast.Assert, in_if: bool) -> None:
        nonlocal assert_count, trivial_assert_true, trivial_assert_const_count
        nonlocal unconditional_assertion_count, conditional_assertion_count
        nid = id(node)
        if nid not in counted_assert_nodes:
            counted_assert_nodes.add(nid)
            assert_count += 1
            if isinstance(node.test, ast.Constant) and node.test.value is True:
                trivial_assert_true += 1
            if _eval_static_truthiness(node.test) is True:
                trivial_assert_const_count += 1
        if in_if:
            if nid not in counted_cond_nodes:
                counted_cond_nodes.add(nid)
                conditional_assertion_count += 1
        else:
            if nid not in counted_uncond_nodes:
                counted_uncond_nodes.add(nid)
                unconditional_assertion_count += 1

    def _record_call_node(node: ast.Call, in_if: bool) -> None:
        nonlocal expect_count, biz_expect_count, skip_count
        nonlocal empty_text_assert_count, tautology_regex_assert_count
        nonlocal unconditional_assertion_count, conditional_assertion_count
        nid = id(node)
        if isinstance(node.func, ast.Name) and node.func.id == "expect":
            if nid not in counted_expect_nodes:
                counted_expect_nodes.add(nid)
                expect_count += 1
            if in_if:
                if nid not in counted_cond_nodes:
                    counted_cond_nodes.add(nid)
                    conditional_assertion_count += 1
            else:
                if nid not in counted_uncond_nodes:
                    counted_uncond_nodes.add(nid)
                    unconditional_assertion_count += 1
        elif isinstance(node.func, ast.Attribute):
            if node.func.attr in _CORE_BIZ_EXPECT_METHODS:
                if nid not in counted_biz_nodes:
                    counted_biz_nodes.add(nid)
                    biz_expect_count += 1
                    if _is_empty_string_expect(node):
                        empty_text_assert_count += 1
                    if _is_tautology_regex_expect(node):
                        tautology_regex_assert_count += 1
            elif node.func.attr in {"skip", "xfail"}:
                if nid not in counted_skip_nodes:
                    counted_skip_nodes.add(nid)
                    skip_count += 1

    def _walk_scope(node: ast.AST, in_if: bool = False, skip_nested_defs: bool = True) -> None:
        nonlocal except_count, false_branch_assert_count
        for child in ast.iter_child_nodes(node):
            if skip_nested_defs and isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue
            if isinstance(child, ast.If):
                if _eval_static_truthiness(child.test) is False and any(_subtree_has_assertion(st) for st in child.body):
                    if id(child) not in counted_false_if_nodes:
                        counted_false_if_nodes.add(id(child))
                        false_branch_assert_count += 1
                for st in child.body:
                    _walk_scope(st, in_if=True, skip_nested_defs=skip_nested_defs)
                for st in child.orelse:
                    _walk_scope(st, in_if=True, skip_nested_defs=skip_nested_defs)
                continue
            if isinstance(child, ast.ExceptHandler):
                if id(child) not in counted_except_nodes:
                    counted_except_nodes.add(id(child))
                    except_count += 1
            elif isinstance(child, ast.Assert):
                _record_assert_node(child, in_if=in_if)
            elif isinstance(child, ast.Call):
                _record_call_node(child, in_if=in_if)
                if isinstance(child.func, ast.Name) and child.func.id in func_defs:
                    callee = func_defs[child.func.id]
                    state = (callee.name, in_if)
                    if state not in visited_scopes:
                        visited_scopes.add(state)
                        _walk_scope(callee, in_if=in_if, skip_nested_defs=True)
            _walk_scope(child, in_if=in_if, skip_nested_defs=skip_nested_defs)

    if test_func_nodes:
        for fn in test_func_nodes:
            state = (fn.name, False)
            if state not in visited_scopes:
                visited_scopes.add(state)
                _walk_scope(fn, in_if=False, skip_nested_defs=True)
    else:
        _walk_scope(tree, in_if=False, skip_nested_defs=True)

    return {
        "test_funcs": test_funcs,
        "assert_count": assert_count,
        "expect_count": expect_count,
        "total_assertions": assert_count + expect_count,
        "biz_expect_count": biz_expect_count,
        "skip_count": skip_count,
        "except_count": except_count,
        "trivial_assert_true": trivial_assert_true,
        "trivial_assert_const_count": trivial_assert_const_count,
        "empty_text_assert_count": empty_text_assert_count,
        "tautology_regex_assert_count": tautology_regex_assert_count,
        "unconditional_assertion_count": unconditional_assertion_count,
        "conditional_assertion_count": conditional_assertion_count,
        "false_branch_assert_count": false_branch_assert_count,
    }


def validate_heal_patch_integrity(old_code: str, patched_code: str) -> Dict[str, Any]:
    """
    第 77 项决策 & V3.9 漏洞封堵：代码级 AST 断言守恒防洗白护栏。
    通过确定性 AST 比对自愈前后脚本，严防 AI 自愈通过删减断言、降级核心业务断言、
    空串断言降级、恒真正则、恒真常量 assert、移入 if 条件分支、偷加 skip/xfail 或新增 except 吞异常来洗白真实站点缺陷。
    """
    try:
        old_tree = ast.parse(old_code or "")
        new_tree = ast.parse(patched_code or "")
    except SyntaxError as exc:
        return {"valid": False, "reasons": [f"自愈补丁语法解析失败：{exc}"], "metrics": {}}

    old_m = _extract_assertion_metrics(old_tree)
    new_m = _extract_assertion_metrics(new_tree)
    reasons: List[str] = []

    if len(new_m["test_funcs"]) < len(old_m["test_funcs"]):
        reasons.append(f"自愈补丁删除了测试函数（原 {len(old_m['test_funcs'])} 个 → 新 {len(new_m['test_funcs'])} 个）")

    if new_m["total_assertions"] < old_m["total_assertions"]:
        reasons.append(
            f"自愈补丁减少了断言总数（原 {old_m['total_assertions']} 条 → 新 {new_m['total_assertions']} 条），疑似放宽校验洗白缺陷"
        )

    if new_m["biz_expect_count"] < old_m["biz_expect_count"]:
        reasons.append(
            f"自愈补丁减少了核心业务断言数（原 {old_m['biz_expect_count']} 条 → 新 {new_m['biz_expect_count']} 条），严禁删除或降级 URL/文本/数值断言"
        )

    if new_m["skip_count"] > old_m["skip_count"]:
        reasons.append(
            f"自愈补丁异常新增了 pytest.skip/xfail（原 {old_m['skip_count']} 处 → 新 {new_m['skip_count']} 处），禁止跳过失败用例"
        )

    if new_m["except_count"] > old_m["except_count"]:
        reasons.append(
            f"自愈补丁异常新增了 except 异常捕获块（原 {old_m['except_count']} 处 → 新 {new_m['except_count']} 处），严禁吞异常假通过"
        )

    if new_m["trivial_assert_true"] > old_m["trivial_assert_true"]:
        reasons.append("自愈补丁新增了无意义的恒真语句 `assert True`")

    if new_m["trivial_assert_const_count"] > old_m["trivial_assert_const_count"]:
        reasons.append(
            f"自愈补丁新增了常量恒真/短路恒真 `assert` 表达式（原 {old_m['trivial_assert_const_count']} 处 → 新 {new_m['trivial_assert_const_count']} 处，如 `1 == 1`、`True or ...`、`not False`）"
        )

    if new_m["empty_text_assert_count"] > old_m["empty_text_assert_count"]:
        reasons.append(
            f"自愈补丁将断言降级为空串断言（原 {old_m['empty_text_assert_count']} 处 → 新 {new_m['empty_text_assert_count']} 处），严禁使用空串 `\"\"` 绕过文本/值校验"
        )

    if new_m["tautology_regex_assert_count"] > old_m["tautology_regex_assert_count"]:
        reasons.append(
            f"自愈补丁将断言降级为恒真通配正则表达式（原 {old_m['tautology_regex_assert_count']} 处 → 新 {new_m['tautology_regex_assert_count']} 处，如 `re.compile(r'.*')`）"
        )

    if new_m["unconditional_assertion_count"] < old_m["unconditional_assertion_count"]:
        reasons.append(
            f"自愈补丁减少了非条件分支直属断言数（原 {old_m['unconditional_assertion_count']} 条 → 新 {new_m['unconditional_assertion_count']} 条），严禁将原有断言移入 `if` 条件分支内绕过执行"
        )

    if new_m["false_branch_assert_count"] > old_m["false_branch_assert_count"]:
        reasons.append("自愈补丁新增了静态恒假 `if` 条件分支包裹断言（如 `if False:`），严禁通过条件死分支跳过校验")

    return {
        "valid": len(reasons) == 0,
        "reasons": reasons,
        "metrics": {"old": old_m, "new": new_m},
    }
