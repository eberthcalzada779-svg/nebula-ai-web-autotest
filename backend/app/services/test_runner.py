"""高可靠测试执行调度引擎：双模式停止/断点续跑、三层防卡死看门狗、速度节流、自愈闭环与套件级 Allure 聚合。"""

from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Dict, Any, List, Optional, Tuple
from urllib.parse import urlparse

from sqlalchemy.orm import Session

from ..config import (
    ALLURE_RESULTS_DIR,
    GENERATED_TESTS_DIR,
    SCREENSHOTS_DIR,
    ensure_directories,
)
from ..database import SessionLocal
from ..models import Project, TestCase, TestRun, HealingLog, UploadedDocument
from ..core_utils import get_setting_int, now_bj_str
from .ast_guard import validate_script_ast, validate_heal_patch_integrity
from .dom_extractor import probe_urls_dom
from .llm_provider import get_active_llm_provider
from .locator_manager import match_project_locators
from .script_generator import (
    generate_case_and_script,
    ScriptValidationError,
    compact_locators_for_prompt,
    compact_dom_for_prompt,
    is_stateful_write_case,
)
from .log_manager import create_run_log, append_log_line, append_structured_diagnosis_footer
from .allure_service import generate_online_allure_report, write_allure_metadata
from .mall_sandbox import mall_sandbox_service
from .page_guard import (
    CONFTEST_PAGE_GUARD_SNIPPET,
    detect_blocked_in_output,
    extract_target_urls,
    is_anonymous_target_case,
    is_captcha_target_case,
    is_local_base_url,
    probe_preflight_session,
)

BJ_TZ = timezone(timedelta(hours=8))

# P0-2 / P1-6 严格状态机终态集合（终态不可逆）
TERMINAL_RUN_STATUSES = {"passed", "healed_passed", "failed", "blocked", "error", "cancelled"}
_PYTEST_TERMINAL_SUMMARY_RE = re.compile(r"=+\s+\d+\s+(?:passed|failed|skipped|error|errors)\b.*in\s+[\d.]+s", re.I)


def enforce_run_status_invariants(run: TestRun) -> None:
    """
    P1-6 强制状态/归因语义不变量：
    - failure_category == 'env_blocked' 必然 status == 'blocked'（绝不允许 failed + env_blocked）
    - status == 'blocked' 必然 failure_category == 'env_blocked'
    - status in ('cancelled', 'paused', 'interrupted') 时绝不遗留错误归因
    """
    if run.failure_category == "env_blocked":
        run.status = "blocked"
    elif run.status == "blocked":
        run.failure_category = "env_blocked"
    if run.status == "blocked":
        run.progress_percent = 0


def _compact_pytest_output(output: str, max_chars: int = 12000) -> str:
    """
    第 77 项决策：日志保真防截断。
    先折叠 Playwright 超长 Aria snapshot 树（每段仅保留前 4 行摘要），
    再在超出 max_chars 时保头 60%（完整保留 FAILURES 与真实异常堆栈）+ 保尾 35%（保留 short test summary），
    彻底杜绝原有 output[-12000:] 把真正 AssertionError 截丢只剩页脚的顽疾。
    """
    if not output:
        return ""
    lines = output.splitlines()
    filtered: List[str] = []
    aria_skipped = 0
    in_aria = False
    for ln in lines:
        stripped = ln.strip()
        if "Aria snapshot:" in stripped:
            in_aria = True
            aria_skipped = 0
            filtered.append(ln)
            continue
        if in_aria and re.match(r"^E\s+-\s+", stripped):
            aria_skipped += 1
            if aria_skipped <= 4:
                filtered.append(ln)
            elif aria_skipped == 5:
                filtered.append("E     ... (已折叠超长 Playwright Aria snapshot，完整保留核心报错堆栈) ...")
            continue
        if in_aria and not re.match(r"^E\s+-\s+", stripped):
            in_aria = False
            aria_skipped = 0
        filtered.append(ln)
    joined = "\n".join(filtered)
    if len(joined) <= max_chars:
        return joined
    head_len = int(max_chars * 0.60)
    tail_len = int(max_chars * 0.35)
    return joined[:head_len] + "\n\n... [中间冗余输出已折叠以保留首尾真实错误堆栈] ...\n\n" + joined[-tail_len:]


def _is_healable_locator_failure(output: str, timed_out: bool) -> bool:
    """
    第 77 项决策 & V3.9 收窄：精准判定是否属于可触发 AI 定位自愈的“纯定位/交互层失效”。
    - 放行：strict mode violation、resolved to hidden、Actual value: hidden、element is not visible、
      intercepts pointer events、Error: element(s) not found、非法混合 CSS 选择器解析错误；
    - 放行定位等待超时（waiting for locator / Locator.* Timeout）；
    - 明确排除纯 Page.expect_response / wait_for_url / wait_for_load_state 超时（除非调用栈明确源于 locator./get_by_）；
    - 严格拦截真实业务断言失败（Page URL / title / text / value / count / 状态码 / checkValidity），绝不进入自愈洗白缺陷。
    """
    if timed_out or not output:
        return False
    concise = _compact_pytest_output(output, max_chars=8000)
    # 若属于明确的定位/交互层机械错误，直接放行进入高可信自愈（后续仍有 AST 断言守恒护栏把关）
    explicit_locator_markers = (
        "strict mode violation",
        "resolved to hidden",
        "Actual value: hidden",
        "element is not visible",
        "intercepts pointer events",
        "Error: element(s) not found",
        "while parsing css selector",
    )
    if any(mk in concise for mk in explicit_locator_markers):
        return True

    # 业务值断言失败严禁进入自愈
    biz_assert_markers = (
        "Page URL expected",
        "Page title expected",
        "Locator expected to have Value",
        "Locator expected to contain text",
        "Locator expected to have text",
        "Locator expected to have count",
        "Locator expected to have class",
        "Locator expected to have attribute",
        "checkValidity",
        "AssertionError:",
    )
    if any(mk in concise for mk in biz_assert_markers):
        return False

    concise_low = concise.lower()
    page_wait_markers = (
        "expect_response",
        'waiting for event "response"',
        "waiting for event 'response'",
        "page.expect_response",
        "wait_for_url",
        "page.wait_for_url",
        "waiting for navigation",
        "wait_for_load_state",
        "page.wait_for_load_state",
        "waiting for load state",
    )
    if any(mk in concise_low for mk in page_wait_markers):
        has_locator_origin = (
            "waiting for locator(" in concise_low
            or bool(re.search(r"\bLocator\.\w+:\s*Timeout", concise))
            or bool(re.search(r"^E\s+.*(?:locator\.|get_by_).*Timeout", concise, re.M | re.I))
        )
        if not has_locator_origin:
            return False

    return "TimeoutError" in concise or "waiting for locator" in concise


def _infer_fallback_category_when_not_blocked(output: str) -> str:
    """当 LLM 误报 env_blocked 但日志无物理拦截证据时，基于真实异常特征做确定性纠偏归因。"""
    low = (output or "").lower()
    if any(
        k in low
        for k in (
            "element(s) not found",
            "strict mode violation",
            "resolved to hidden",
            "actual value: hidden",
            "intercepts pointer events",
            "waiting for locator",
        )
    ):
        return "locator_doc_error"
    if any(
        k in low
        for k in (
            "err_connection_refused",
            "err_name_not_resolved",
            "net::err_",
            "看门狗熔断",
            "硬超时看门狗",
        )
    ):
        return "env_error"
    return "case_doc_error"


def _compact_balanced_dom_for_heal(
    dom_elements: List[Dict[str, Any]],
    error_excerpt: str,
    failed_loc: str,
    ctx_text: str,
    max_items: int = 50,
) -> List[Dict[str, Any]]:
    """
    多 URL DOM 均衡分配：当探测了多个页面（如首页 '/' + 子页 '/search/...'）时，
    按页面分组配额蒸馏，优先保障报错堆栈关联路径与非首页目标子页的节点不被首页上百节点挤出 Top 50。
    """
    if not dom_elements:
        return []
    groups: Dict[str, List[Dict[str, Any]]] = {}
    for el in dom_elements:
        gkey = str(el.get("requested_url") or el.get("view_name") or "__default__")
        groups.setdefault(gkey, []).append(el)

    if len(groups) <= 1:
        return compact_dom_for_prompt(dom_elements, max_items=max_items, ctx_text=ctx_text)

    err_low = (error_excerpt or "").lower()
    loc_low = (failed_loc or "").lower()
    err_paths = set(re.findall(r"/[a-z0-9_\-./]+", err_low))

    scored_groups: List[Tuple[int, str, List[Dict[str, Any]]]] = []
    for gkey, els in groups.items():
        g_path = "/"
        try:
            g_path = (urlparse(gkey).path or "/").lower()
        except Exception:
            g_path = "/"
        is_home = g_path in ("/", "") and gkey.startswith(("http://", "https://", "/"))
        weight = 1 if is_home else 3
        if g_path not in ("/", "") and (g_path in err_low or any(ep in g_path or g_path in ep for ep in err_paths if len(ep) > 2)):
            weight += 4
        if loc_low and any(
            loc_low in str(e.get("suggested_locator") or "").lower()
            or loc_low in str(e.get("text") or "").lower()
            or loc_low in str(e.get("id") or "").lower()
            or loc_low in str(e.get("href") or "").lower()
            for e in els
        ):
            weight += 3
        scored_groups.append((weight, gkey, els))

    total_weight = sum(w for w, _, _ in scored_groups) or 1
    out: List[Dict[str, Any]] = []
    seen_sigs = set()
    remaining_groups = list(scored_groups)
    # 先按权重分配最小保障配额，再把未用完配额补给其余页面
    allocs: List[Tuple[str, List[Dict[str, Any]], int]] = []
    for w, gkey, els in remaining_groups:
        quota = max(6, min(len(els), int(round(max_items * (w / total_weight)))))
        allocs.append((gkey, els, quota))

    for _, els, quota in allocs:
        part = compact_dom_for_prompt(els, max_items=quota, ctx_text=ctx_text)
        for item in part:
            sig = (item.get("tag"), item.get("id"), item.get("testid"), item.get("name"), item.get("text"), item.get("href"))
            if sig not in seen_sigs:
                seen_sigs.add(sig)
                out.append(item)

    if len(out) < max_items:
        # 从高权重非首页组补充剩余配额
        for _, gkey, els in sorted(scored_groups, key=lambda x: -x[0]):
            if len(out) >= max_items:
                break
            extra_part = compact_dom_for_prompt(els, max_items=max_items, ctx_text=ctx_text)
            for item in extra_part:
                sig = (item.get("tag"), item.get("id"), item.get("testid"), item.get("name"), item.get("text"), item.get("href"))
                if sig not in seen_sigs:
                    seen_sigs.add(sig)
                    out.append(item)
                    if len(out) >= max_items:
                        break
    return out[:max_items]


def _extract_error_lineno_and_locator(error_output: str) -> Tuple[int, str]:
    """提取最近报错的测试脚本行号与失效定位器表达式，供 2 轮渐进式自愈判断是否有效推进。"""
    concise = _extract_concise_pytest_error(error_output, max_chars=2400)
    lineno = 0
    for m_ln in re.finditer(r"([^\s/\\:]+\.py):(\d+):", concise):
        fname = m_ln.group(1).lower()
        if fname in ("conftest.py", "test_helpers.py"):
            continue
        if fname.startswith("test_") or lineno == 0:
            lineno = int(m_ln.group(2))
    failed_loc = ""
    m_loc = re.search(
        r"(?:locator|get_by_test_id|get_by_text|get_by_placeholder|get_by_label)\((['\"])([^'\"]+)\1"
        r"|get_by_role\((['\"])([^'\"]+)\3[^)]*\)",
        concise,
    )
    if m_loc:
        failed_loc = m_loc.group(2) or m_loc.group(4) or m_loc.group(0) or ""
    return lineno, failed_loc


def _extract_concise_pytest_error(output: str, max_chars: int = 2400) -> str:
    """提取 pytest 真实失败堆栈与 AssertionError，过滤 Playwright 超长 aria snapshot 页脚噪音，防止日志与 AI 诊断失焦。"""
    if not output:
        return ""
    lines = output.splitlines()
    # 优先从 FAILURES 区块开始截取，保留关键代码行与 E 报错行，跳过超长 aria snapshot 树
    start_idx = 0
    for i, ln in enumerate(lines):
        if "=== FAILURES ===" in ln or "=== ERRORS ===" in ln:
            start_idx = i
            break
    filtered: List[str] = []
    aria_skipped = 0
    for ln in lines[start_idx:]:
        stripped = ln.strip()
        if re.match(r"^E\s+-\s+(?:link|img|text|paragraph|listitem|generic|heading|/url):", stripped):
            aria_skipped += 1
            if aria_skipped <= 4:
                filtered.append(ln)
            elif aria_skipped == 5:
                filtered.append("E     ... (已折叠超长 Playwright aria snapshot，保留核心报错信息) ...")
            continue
        filtered.append(ln)
    joined = "\n".join(filtered)
    if len(joined) <= max_chars:
        return joined
    head = joined[: int(max_chars * 0.65)]
    tail = joined[-int(max_chars * 0.30) :]
    return head + "\n...\n" + tail


def _pytest_finished_with_summary(output: str, rc: int, timed_out: bool) -> bool:
    """判断 pytest 子进程是否已自然收敛出终态（如 1 failed in 2.90s），若是则强制终止不得覆盖其结果。"""
    if timed_out:
        return False
    if rc in (0, 1, 2, 5) and _PYTEST_TERMINAL_SUMMARY_RE.search(output or ""):
        return True
    return False

# 平台公共 test_helpers.py 模板（支持脚本显式导入 assert_page_not_blocked）
_TEST_HELPERS_TEMPLATE = (
    "import os\n"
    "import pytest\n"
    "import allure\n"
    + CONFTEST_PAGE_GUARD_SNIPPET
)

# 平台公共 pytest conftest.py 模板（注入隔离 BrowserContext、防验证码假阳性自动守卫、Allure 优先级/模块标签、自动截图）
_CONFTEST_TEMPLATE = (
    r'''import os
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
from pathlib import Path
import pytest
import allure
from playwright.sync_api import sync_playwright
'''
    + CONFTEST_PAGE_GUARD_SNIPPET
    + r'''

@pytest.fixture(scope="session")
def target_base_url() -> str:
    return os.environ.get("AUTOTEST_BASE_URL", "http://127.0.0.1:8000/mall")


@pytest.fixture(scope="function")
def page(request):
    headless = os.environ.get("AUTOTEST_HEADLESS", "1") == "1"
    slow_mo = int(os.environ.get("AUTOTEST_SLOW_MO", "200"))
    timeout_ms = int(os.environ.get("AUTOTEST_TIMEOUT_MS", "30000"))
    vp_w = int(os.environ.get("AUTOTEST_VP_W", "1280"))
    vp_h = int(os.environ.get("AUTOTEST_VP_H", "720"))
    storage_state = os.environ.get("AUTOTEST_STORAGE_STATE", "").strip()
    allow_captcha = os.environ.get("AUTOTEST_ALLOW_CAPTCHA_TARGET", "0") == "1"
    case_priority = os.environ.get("AUTOTEST_CASE_PRIORITY", "").strip().upper()
    case_module = os.environ.get("AUTOTEST_CASE_MODULE", "").strip()
    shot_dir = Path(os.environ.get("AUTOTEST_SHOT_DIR", "."))
    shot_dir.mkdir(parents=True, exist_ok=True)

    # P2-14：Allure 报告继承用例优先级与原始模块名
    sev_map = {
        "P0": allure.severity_level.CRITICAL,
        "P1": allure.severity_level.NORMAL,
        "P2": allure.severity_level.MINOR,
        "P3": allure.severity_level.TRIVIAL,
    }
    if case_priority in sev_map:
        try:
            allure.dynamic.severity(sev_map[case_priority])
        except Exception:
            pass
    if case_module:
        try:
            allure.dynamic.suite(case_module)
        except Exception:
            pass

    ctx_kwargs = {"viewport": {"width": vp_w, "height": vp_h}, "ignore_https_errors": True}
    if (not allow_captcha) and storage_state and Path(storage_state).exists():
        ctx_kwargs["storage_state"] = storage_state

    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=headless,
            slow_mo=slow_mo,
            args=["--proxy-bypass-list=localhost;127.0.0.1;<-loopback>"],
        )
        context = browser.new_context(**ctx_kwargs)
        pg = context.new_page()
        pg.set_default_timeout(timeout_ms)

        # P0-2 / P0-4：非验证码专项用例在每次 page.goto 后自动执行页面身份防拦截守卫，彻底根治假阳性与 20s 傻等
        if not allow_captcha:
            _orig_goto = pg.goto

            def _guarded_goto(*args, **kwargs):
                resp = _orig_goto(*args, **kwargs)
                assert_page_not_blocked(pg)
                return resp

            pg.goto = _guarded_goto

        try:
            yield pg
        finally:
            try:
                safe_node_name = re.sub(r'[\\/:*?"<>|\[\]\s]+', "_", str(request.node.name or "case")).strip("_")[:120] or "case"
                shot_name = f"{safe_node_name}_final.png"
                shot_path = shot_dir / shot_name
                pg.screenshot(path=str(shot_path), full_page=True)
                allure.attach.file(str(shot_path), name="最终页面截图", attachment_type=allure.attachment_type.PNG)
            except Exception:
                pass
            try:
                context.close()
                browser.close()
            except Exception:
                pass
'''
)

PROMPT_HEAL_SYSTEM = """你是 Playwright 自动化脚本定位自愈专家（v2.2 通用精准版）。
【绝对红线 — 严禁洗白真实缺陷】：
- 严禁删除、减少或放宽原脚本的任何业务断言（`assert` 与 `expect(...)` 总数及 URL/标题/文本/数值/数量断言数不得减少！平台会用确定性 Python AST 代码级校验，违者直接一票否决）；
- 严禁新增 `pytest.skip`、`pytest.xfail`、`assert True`、恒真正则（如 `to_have_url(re.compile(".*"))`）、或新增 `try/except` 吞掉断言异常，也严禁将原断言移入新增 `if` 条件分支；
- 仅允许根据最新实时 DOM 与精选定位库对失效的定位表达式、作用域或交互方式做最小化修复！
特别注意：
1. 若最新实时 DOM 属于网关安全验证/验证码拦截页（如仅包含 #refresh/#retry/#done 或标题“安全验证”），必须返回 `"can_heal": false` 并在 `heal_reason` 中说明命中拦截，严禁编造补丁！
2. 严禁使用 `page.wait_for_response()`、`page.expect_navigation()`、`expect(context)`、`expect(response).to_have_status()` 或混合 `CSS, text=...` 非法选择器，且严禁写 `try: from test_helpers import ... except ImportError:`（直接顶层导入即可）。
3. 针对高频定位器报错的最小化修复原则：
   - element(s) not found：优先从 `user_locators_priority` 与 `realtime_dom_elements` 中选取真实存在的高匹配定位器替换，若需先展开折叠菜单或切换 iframe 请补充前置交互；
   - strict mode violation / resolved to hidden / Actual value: hidden（多节点冲突或命中折叠/隐藏副本）：
     * 请排查**整份脚本文件**中的所有同类裸选择器，批量追加 `:visible` 过滤或使用 `from test_helpers import visible_first`（`visible_first(locator)`），避免仅修当前行而导致后续步骤继续踩中隐藏副本；
     * 若元素带 `expand_by: "click"` 请用 `.click()` 展开（而非 `.hover()`）；若带 `reveal_trigger_hint` 则先操作对应父级触发器使隐藏节点显形；
   - intercepts pointer events（透明/兄弟覆盖层遮挡控件，如自定义单选框、复选框或样式化按钮）：优先对目标控件执行 `.click(force=True)` / `.check(force=True)`，或改为点击其关联可见 `label` / 外层包装容器；
   - 点击新标签页链接（`target="_blank"`）：使用 `from test_helpers import click_and_follow` 并将 `link.click()` 改为 `page = click_and_follow(page, link)`。
4. 绝不修改用户原始上传文档，请输出清晰中文说明供写入测试日志，告诉用户原文档如何手工修订。
严格返回 JSON：
{
  "can_heal": true,
  "failed_locator": "原失效定位表达式",
  "suggested_locator": "新语义定位表达式",
  "patched_script": "完整修复后的 Python pytest 脚本代码",
  "heal_reason": "中文说明为何定位失效以及 AI 做了什么最小化自愈",
  "doc_revision_advice": "给用户手工修改原始定位文档的具体建议"
}"""

PROMPT_DIAG_SYSTEM = """你是自动化测试失败根因归因专家。根据执行日志、真实错误堆栈与用例预期，严格按以下优先级与物理证据规则归类：
1. env_blocked（【严格物理证据制】仅当日志中明确出现 `[ENV_BLOCKED]`、网关安全验证/人机验证码拦截页 `/__ngx_captcha/`，或实际访问受保护页被物理重定向到了 `/login` 登录页时，才允许归类为此项！严禁因为普通 TimeoutError、HTTP 302 搜索重定向、元素未找到或 URL 未跳转而凭空猜测为 env_blocked！）
2. env_error（网络不可达/连接拒绝/看门狗硬超时熔断/API 限流异常）
3. locator_doc_error（定位元素文档错误、元素不存在 element(s) not found、strict mode 冲突、元素被隐藏或被样式遮挡）
4. case_doc_error（测试用例编写或脚本逻辑错误：前置数据未准备、步骤/参数/编码契约不符、Playwright API 或选择器语法误用）
5. site_bug（被测网站真实功能缺陷：已进入真实业务页且元素定位交互成功，但站点实际业务行为/返回值违背正确需求预期）
严格返回 JSON：
{
  "failure_category": "env_blocked | env_error | locator_doc_error | case_doc_error | site_bug",
  "diagnosis": "简明中文根因诊断（必须基于日志真实报错，严禁编造未出现的验证码拦截）",
  "doc_revision_advice": "给用户修改原文档、补充前置数据或反馈开发的具体建议（注明未修改原文档）"
}"""


def _kill_process_tree(pid: int) -> None:
    """第 32 项看门狗核心：Windows 下使用 taskkill /F /T 彻底清理 pytest 子进程及其派生的孤儿 Chromium。"""
    if not pid:
        return
    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(pid)],
                capture_output=True,
                timeout=10,
            )
        else:
            os.kill(pid, 9)
    except Exception:
        pass


_DB_WRITE_LOCK = threading.RLock()


class ExecutionCoordinator:
    """线程安全的全局任务控制中心：支持优雅停止、强制终止、断点续跑与急救清理残留浏览器。"""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._gen_db_lock = _DB_WRITE_LOCK
        self._db_lock = _DB_WRITE_LOCK
        self._allure_merge_lock = threading.Lock()
        self._stop_flags: Dict[str, str] = {}  # batch_id -> "graceful" | "force"
        self._active_procs: Dict[int, subprocess.Popen] = {}  # run_id -> Popen
        self._batch_threads: Dict[str, threading.Thread] = {}
        self._batch_progress: Dict[str, Dict[str, Any]] = {}  # batch_id -> phase/gen progress

    def _db_commit(self, db: Session) -> None:
        """统一受锁 SQLite 提交，防止并发只读 Worker 或预生成线程写入时触发 database is locked。"""
        with self._db_lock:
            db.commit()

    def _merge_allure_to_suite(self, run_results_dir: Path, suite_results_dir: Path) -> None:
        """并发安全合并：将单个 run 独立目录中已打好标签的 Allure 结果与附件原子拷贝至批次总目录。"""
        if not run_results_dir or not suite_results_dir or run_results_dir == suite_results_dir:
            return
        with self._allure_merge_lock:
            suite_results_dir.mkdir(parents=True, exist_ok=True)
            for item in run_results_dir.iterdir():
                if item.is_file():
                    try:
                        shutil.copy2(item, suite_results_dir / item.name)
                    except Exception:
                        pass

    def get_batch_phase(self, batch_id: str) -> Dict[str, Any]:
        with self._lock:
            return dict(self._batch_progress.get(batch_id) or {})

    def _set_batch_phase(self, batch_id: str, **kwargs: Any) -> None:
        with self._lock:
            cur = self._batch_progress.setdefault(batch_id, {})
            cur.update(kwargs)

    def request_stop(self, batch_id: str, mode: str = "graceful") -> Dict[str, Any]:
        """第 31 项决策：支持 graceful（跑完当前条即安全停下保存断点）与 force（立即强杀子进程树）。"""
        with self._lock:
            self._stop_flags[batch_id] = "force" if mode == "force" else "graceful"
            killed_pids = []
            if mode == "force":
                # 立即强杀属于该批次的活跃子进程
                db = SessionLocal()
                try:
                    runs = db.query(TestRun).filter(TestRun.batch_id == batch_id, TestRun.status == "running").all()
                    for r in runs:
                        proc = self._active_procs.get(r.id)
                        if proc and proc.poll() is None:
                            _kill_process_tree(proc.pid)
                            killed_pids.append(proc.pid)
                finally:
                    db.close()
        return {"batch_id": batch_id, "mode": mode, "killed_pids": killed_pids}

    def emergency_abort_all(self, db: Session) -> Dict[str, Any]:
        """第 32 项决策：急救按钮——立即中止全部运行中任务并清理所有残留子进程。"""
        killed = 0
        with self._lock:
            for b_id in list(self._batch_threads.keys()):
                self._stop_flags[b_id] = "force"
            for run_id, proc in list(self._active_procs.items()):
                if proc and proc.poll() is None:
                    _kill_process_tree(proc.pid)
                    killed += 1
            self._active_procs.clear()

        # 同步将数据库中所有 running/pending 任务置为 cancelled
        stale = db.query(TestRun).filter(TestRun.status.in_(["running", "pending"])).all()
        for r in stale:
            r.status = "cancelled"
            r.current_step = "已通过急救按钮强制中止"
        self._db_commit(db)
        return {"killed_subprocesses": killed, "cancelled_runs": len(stale)}

    def kill_run_if_active(self, run_id: int) -> bool:
        """若指定 run_id 仍有活跃子进程，先强杀进程树并解除登记，防止删除时文件句柄被占用。"""
        with self._lock:
            proc = self._active_procs.pop(run_id, None)
            if proc and proc.poll() is None:
                _kill_process_tree(proc.pid)
                return True
        return False

    def _get_stop_mode(self, batch_id: str) -> str:
        with self._lock:
            return self._stop_flags.get(batch_id, "")

    def start_cases(
        self,
        db: Session,
        project_id: int,
        case_ids: List[int],
        slow_mo_ms: int = 200,
        cooldown_sec: float = 0.5,
        headless: bool = True,
        healing_enabled: bool = True,
        auto_reset_mall: bool = False,
        existing_batch_id: str = "",
        preflight_check: bool = True,
        concurrency: int = 3,
    ) -> Dict[str, Any]:
        """创建单条或批量执行任务（保序去重 + 批跑前会话门禁 + 读写智能分离并发调度 + 合并套件级 Allure 报告），异步后台拉起。"""
        ensure_directories()
        effective_conc = max(1, min(4, int(concurrency or 1)))
        # P1-9：批次启动时对 case_ids 保序去重，避免重复执行
        dedup_case_ids: List[int] = []
        seen_cids = set()
        for cid in case_ids or []:
            if cid not in seen_cids:
                seen_cids.add(cid)
                dedup_case_ids.append(cid)

        if not dedup_case_ids:
            raise ValueError("请至少勾选一条测试用例后再启动执行")

        batch_id = existing_batch_id or f"BATCH-{now_bj_str('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:4].upper()}"
        is_batch = len(dedup_case_ids) > 1 or bool(existing_batch_id)

        created_runs: List[TestRun] = []
        now_tag = now_bj_str("%Y%m%d-%H%M%S")
        for idx, cid in enumerate(dedup_case_ids, start=1):
            tc = db.query(TestCase).filter(TestCase.id == cid, TestCase.project_id == project_id).first()
            if not tc:
                continue
            run_code = f"RUN-{now_tag}-{idx:02d}-{uuid.uuid4().hex[:4].upper()}"
            run = TestRun(
                project_id=project_id,
                test_case_id=tc.id,
                batch_id=batch_id,
                run_code=run_code,
                status="pending",
                progress_percent=0,
                current_step=f"已加入执行队列（只读并发={effective_conc}/写操作串行）",
                slow_mo_ms=int(slow_mo_ms),
                cooldown_sec=max(0.0, min(10.0, float(cooldown_sec))),
                headless=bool(headless),
                healing_enabled=bool(healing_enabled),
                auto_reset_mall=bool(auto_reset_mall),
            )
            db.add(run)
            db.flush()
            created_runs.append(run)

        if not created_runs:
            raise ValueError("未找到任何有效的待执行测试用例")
        self._db_commit(db)

        run_ids = [r.id for r in created_runs]
        self._launch_worker(batch_id, run_ids, is_batch, preflight_check=preflight_check, concurrency=effective_conc)
        return {
            "batch_id": batch_id,
            "run_ids": run_ids,
            "run_codes": [r.run_code for r in created_runs],
            "count": len(run_ids),
            "preflight_check": bool(preflight_check),
            "concurrency": effective_conc,
        }

    def resume_batch(self, db: Session, batch_id: str) -> Dict[str, Any]:
        """第 31 项断点续跑：将同一批次下 paused / interrupted / pending 状态的剩余用例重新拉起。"""
        runs = (
            db.query(TestRun)
            .filter(TestRun.batch_id == batch_id, TestRun.status.in_(["paused", "interrupted", "pending"]))
            .order_by(TestRun.id.asc())
            .all()
        )
        if not runs:
            raise ValueError("该批次没有可续跑的暂停或中断用例")
        for r in runs:
            r.status = "pending"
            r.current_step = "断点续跑已重新入队"
        self._db_commit(db)
        run_ids = [r.id for r in runs]
        self._launch_worker(batch_id, run_ids, is_batch=True, preflight_check=True, concurrency=3)
        return {"batch_id": batch_id, "resumed_run_ids": run_ids, "count": len(run_ids)}

    def _launch_worker(
        self,
        batch_id: str,
        run_ids: List[int],
        is_batch: bool,
        preflight_check: bool = True,
        concurrency: int = 3,
    ) -> None:
        with self._lock:
            self._stop_flags.pop(batch_id, None)
            t = threading.Thread(
                target=self._run_batch_thread,
                args=(batch_id, run_ids, is_batch, preflight_check, max(1, min(4, int(concurrency or 1)))),
                daemon=True,
                name=f"runner-{batch_id}",
            )
            self._batch_threads[batch_id] = t
            t.start()

    @staticmethod
    def _case_meta(case: Optional[TestCase]) -> Dict[str, Any]:
        if not case or not case.ai_recommend_json:
            return {}
        try:
            obj = json.loads(case.ai_recommend_json or "{}")
            return obj if isinstance(obj, dict) else {}
        except Exception:
            return {}

    @staticmethod
    def _tag_allure_results(results_dir: Path, before_files: set, run: TestRun, case: TestCase) -> None:
        """P2-14 / P0-1：为本次运行新写入的 Allure result.json 补齐 run_code 主键、根因归因标签与 blocked→skipped 映射。"""
        if not results_dir.exists():
            return
        cat = run.failure_category or "none"
        meta = ExecutionCoordinator._case_meta(case)
        priority = str(meta.get("priority") or "").strip().upper()
        sev_map = {"P0": "critical", "P1": "normal", "P2": "minor", "P3": "trivial"}

        for fpath in results_dir.glob("*-result.json"):
            if fpath.name in before_files:
                continue
            try:
                data = json.loads(fpath.read_text(encoding="utf-8"))
                labels = data.setdefault("labels", [])

                def _ensure_label(name: str, value: str) -> None:
                    if not value:
                        return
                    for lb in labels:
                        if lb.get("name") == name and lb.get("value") == value:
                            return
                    labels.append({"name": name, "value": value})

                # 精确绑定 run_code 与 test_run_id，支撑精准子集 Allure 导出与 Allure→DB 批次对账
                _ensure_label("run_code", run.run_code)
                _ensure_label("test_run_id", str(run.id))

                if run.status == "blocked":
                    data["status"] = "skipped"
                    _ensure_label("tag", "blocked")
                    _ensure_label("tag", "env_blocked")
                elif cat and cat != "none":
                    _ensure_label("tag", cat)
                if priority in sev_map:
                    if not any(lb.get("name") == "severity" for lb in labels):
                        labels.append({"name": "severity", "value": sev_map[priority]})
                if case.module_name:
                    for lb in labels:
                        if lb.get("name") == "feature":
                            lb["value"] = case.module_name
                            break
                    else:
                        labels.append({"name": "feature", "value": case.module_name})

                fpath.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            except Exception:
                pass

    @staticmethod
    def _write_synthetic_blocked_allure_result(
        results_dir: Path,
        run: TestRun,
        case: TestCase,
        reason: str,
        screenshot_path: Optional[str] = None,
        attach_screenshot: bool = True,
    ) -> None:
        """P0-2 / P1-7 / M-02：当批跑前置门禁阻断用例时，写入带 synthetic_blocked 标记的 skipped Allure result（支持批次截图去重）。"""
        results_dir.mkdir(parents=True, exist_ok=True)
        uid = uuid.uuid4().hex
        now_ms = int(time.time() * 1000)
        meta = ExecutionCoordinator._case_meta(case)
        priority = str(meta.get("priority") or "P1").strip().upper()
        sev_map = {"P0": "critical", "P1": "normal", "P2": "minor", "P3": "trivial"}

        attachments = []
        if attach_screenshot and screenshot_path and Path(screenshot_path).exists():
            att_name = f"{uid}-preflight-blocked.png"
            try:
                shutil.copy2(screenshot_path, results_dir / att_name)
                attachments.append(
                    {
                        "name": "前置门禁拦截页证据截图",
                        "source": att_name,
                        "type": "image/png",
                    }
                )
            except Exception:
                pass

        payload = {
            "uuid": uid,
            "name": case.title,
            "fullName": f"{run.run_code}#{case.title}",
            "status": "skipped",
            "statusDetails": {
                "message": f"[门禁拦截占位 · 未启动 pytest] [ENV_BLOCKED] {reason}",
                "trace": run.doc_revision_advice or "",
            },
            "stage": "finished",
            "start": now_ms,
            "stop": now_ms + 50,
            "attachments": attachments,
            "labels": [
                {"name": "run_code", "value": run.run_code},
                {"name": "test_run_id", "value": str(run.id)},
                {"name": "suite", "value": case.module_name or "默认模块"},
                {"name": "feature", "value": case.module_name or "默认模块"},
                {"name": "severity", "value": sev_map.get(priority, "normal")},
                {"name": "tag", "value": "blocked"},
                {"name": "tag", "value": "env_blocked"},
                {"name": "tag", "value": "synthetic_blocked"},
                {"name": "execution_type", "value": "synthetic_preflight_skip"},
            ],
        }
        (results_dir / f"{uid}-result.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    @staticmethod
    def reconcile_batch_allure_db(db: Session, batch_id: str, suite_results_dir: Optional[Path]) -> int:
        """
        P0-2 批次收尾 Allure → DB 自动对账任务：
        扫描批次 Allure 结果目录，若发现某条 run 在 Allure 中已收敛出真实终态（failed/passed/broken），
        而数据库中被误标为 cancelled，则以真实执行事实回填 DB 并强制校验状态不变量，返回修正条数。
        """
        if not suite_results_dir or not suite_results_dir.exists():
            return 0
        runs = db.query(TestRun).filter(TestRun.batch_id == batch_id).all()
        if not runs:
            return 0
        by_code = {r.run_code: r for r in runs}
        by_slug = {r.run_code.lower().replace("-", "_"): r for r in runs}

        fixed = 0
        for fpath in suite_results_dir.glob("*-result.json"):
            try:
                data = json.loads(fpath.read_text(encoding="utf-8"))
            except Exception:
                continue
            rc_val = ""
            for lb in data.get("labels", []):
                if lb.get("name") == "run_code":
                    rc_val = str(lb.get("value") or "")
                    break
            target_run = by_code.get(rc_val)
            if not target_run:
                full_name = str(data.get("fullName") or "")
                for slug, r_obj in by_slug.items():
                    if slug in full_name.lower() or r_obj.run_code in full_name:
                        target_run = r_obj
                        break
            if not target_run:
                continue

            al_status = str(data.get("status") or "").lower()
            al_msg = str((data.get("statusDetails") or {}).get("message") or "")
            if target_run.status == "cancelled" and al_status in ("failed", "broken", "passed"):
                if al_status == "passed":
                    target_run.status = "passed"
                    target_run.failure_category = "none"
                    target_run.current_step = "Allure→DB 收尾对账回填：执行已通过（完成后收到终止指令）"
                elif detect_blocked_in_output(al_msg)[0]:
                    target_run.status = "blocked"
                    target_run.failure_category = "env_blocked"
                    target_run.current_step = "Allure→DB 收尾对账回填：命中安全验证拦截（env_blocked）"
                else:
                    target_run.status = "failed"
                    if target_run.failure_category == "none":
                        target_run.failure_category = "case_doc_error"
                    target_run.current_step = "Allure→DB 收尾对账回填：子进程已执行失败（完成后收到终止指令）"
                enforce_run_status_invariants(target_run)
                fixed += 1

        # 全批次再扫一遍状态/归因不变量
        for r_obj in runs:
            prev_st, prev_cat = r_obj.status, r_obj.failure_category
            enforce_run_status_invariants(r_obj)
            if (r_obj.status, r_obj.failure_category) != (prev_st, prev_cat):
                fixed += 1

        if fixed:
            with _DB_WRITE_LOCK:
                db.commit()
        return fixed

    def _run_batch_thread(
        self,
        batch_id: str,
        run_ids: List[int],
        is_batch: bool,
        preflight_check: bool = True,
        concurrency: int = 3,
    ) -> None:
        """双阶段全速执行调度器：多目标页采样门禁 + 批次级 DOM 缓存 5 并发预生成 + 读写智能分离并发执行 + 并发安全 Allure 合并与收尾对账。"""
        db = SessionLocal()
        effective_conc = max(1, min(4, int(concurrency or 1)))
        batch_dom_cache: Dict[Any, Dict[str, Any]] = {}
        batch_dom_lock = threading.Lock()
        try:
            suite_results_dir = ALLURE_RESULTS_DIR / batch_id if is_batch else None
            if suite_results_dir:
                suite_results_dir.mkdir(parents=True, exist_ok=True)

            first_run = db.query(TestRun).filter(TestRun.id == run_ids[0]).first() if run_ids else None
            project = db.query(Project).filter(Project.id == first_run.project_id).first() if first_run else None

            # P1-9：写入批次级 Allure environment.properties 与 executor.json
            if suite_results_dir and project:
                write_allure_metadata(
                    results_dir=suite_results_dir,
                    project_name=project.name,
                    base_url=project.base_url,
                    health_check_path=getattr(project, "health_check_path", "") or "",
                    has_storage_state=bool(project.storage_state_path and Path(project.storage_state_path).exists()),
                    preflight_check=preflight_check,
                    slow_mo_ms=first_run.slow_mo_ms if first_run else 200,
                    headless=first_run.headless if first_run else True,
                    batch_id=batch_id,
                )

            # P0-4 + P1-7 + P1-11：批次前置多目标页采样门禁（优先采本批用例关联 GET URL，去重最多 3 个，命中拦截即截图取证）
            preflight_blocked_reason = ""
            preflight_probed_url = ""
            preflight_final_url = ""
            preflight_shot_path = ""
            if preflight_check and run_ids and project and "/mall" not in (project.base_url or ""):
                batch_runs_preview = db.query(TestRun).filter(TestRun.id.in_(run_ids)).order_by(TestRun.id.asc()).all()
                sample_urls: List[str] = []
                has_non_captcha_case = False
                for r_prev in batch_runs_preview:
                    c_prev = db.query(TestCase).filter(TestCase.id == r_prev.test_case_id).first()
                    if not c_prev:
                        continue
                    c_meta = self._case_meta(c_prev)
                    if not is_captcha_target_case(c_prev.title, c_prev.natural_requirement or "", c_meta):
                        has_non_captcha_case = True
                        if len(sample_urls) < 3:
                            extracted = extract_target_urls(
                                base_url=project.base_url,
                                related_urls=str(c_meta.get("related_urls") or ""),
                                requirement=c_prev.natural_requirement or "",
                                max_urls=2,
                            )
                            for eu in extracted:
                                if eu not in sample_urls and len(sample_urls) < 3:
                                    sample_urls.append(eu)
                if has_non_captcha_case:
                    shot_target = SCREENSHOTS_DIR / batch_id / "preflight_blocked.png"
                    pf = probe_preflight_session(
                        base_url=project.base_url,
                        health_check_path=getattr(project, "health_check_path", "") or "",
                        storage_state_path=project.storage_state_path or "",
                        timeout_sec=project.timeout_sec,
                        viewport_width=project.viewport_width,
                        viewport_height=project.viewport_height,
                        sample_urls=sample_urls,
                        screenshot_path=shot_target,
                    )
                    if not pf.get("ok") and pf.get("blocked"):
                        preflight_blocked_reason = str(pf.get("reason") or "前置会话门禁命中安全验证拦截")
                        preflight_probed_url = str(pf.get("probed_url") or pf.get("target_url") or project.base_url)
                        preflight_final_url = str(pf.get("final_url") or preflight_probed_url)
                        preflight_shot_path = str(pf.get("screenshot_path") or "")

            executed_runs: List[TestRun] = []
            batch_preflight_shot_attached = False

            # 阶段 1/2：批跑门禁通过时，对本批次缺失脚本或 script_stale=True 的用例进行“批次级 URL DOM 缓存 + 限流 5 并发批量预生成”，
            # 既消除 100+ 次同 URL 重复浏览器冷启，又让前端总进度条实时可见！
            if is_batch and not preflight_blocked_reason and project:
                pregen_targets: List[tuple[int, int]] = []  # (run_id, case_id)
                seen_pregen_cids = set()
                for rid in run_ids:
                    r_chk = db.query(TestRun).filter(TestRun.id == rid).first()
                    if not r_chk or r_chk.status in TERMINAL_RUN_STATUSES:
                        continue
                    c_chk = db.query(TestCase).filter(TestCase.id == r_chk.test_case_id).first()
                    if not c_chk or c_chk.id in seen_pregen_cids:
                        continue
                    c_meta = self._case_meta(c_chk)
                    if is_local_base_url(project.base_url) and is_captcha_target_case(
                        c_chk.title, c_chk.natural_requirement or "", c_meta
                    ):
                        continue
                    if not (c_chk.script_code or "").strip() or bool(getattr(c_chk, "script_stale", False)):
                        seen_pregen_cids.add(c_chk.id)
                        pregen_targets.append((rid, c_chk.id))

                if len(pregen_targets) >= 2 and not self._get_stop_mode(batch_id):
                    self._set_batch_phase(
                        batch_id,
                        phase="generating",
                        gen_total=len(pregen_targets),
                        gen_done=0,
                        gen_failed=0,
                        started_at=time.time(),
                    )
                    pregen_rids = [x[0] for x in pregen_targets]
                    with self._db_lock:
                        db.query(TestRun).filter(TestRun.id.in_(pregen_rids), TestRun.status == "pending").update(
                            {TestRun.current_step: f"阶段 1/2：AI 并发预生成脚本队列中（共 {len(pregen_targets)} 条，含批次 DOM 缓存）"},
                            synchronize_session=False,
                        )
                        db.commit()

                    def _pregen_one(rid_cid: tuple[int, int]) -> bool:
                        rid_local, cid_local = rid_cid
                        if self._get_stop_mode(batch_id):
                            return False
                        sub_db = SessionLocal()
                        try:
                            proj_local = sub_db.query(Project).filter(Project.id == project.id).first()
                            case_local = sub_db.query(TestCase).filter(TestCase.id == cid_local).first()
                            run_local = sub_db.query(TestRun).filter(TestRun.id == rid_local).first()
                            if not proj_local or not case_local:
                                return False
                            if run_local and run_local.status == "pending":
                                with self._db_lock:
                                    run_local.current_step = "阶段 1/2：正在复用/采集 DOM 并调用 AI 生成脚本..."
                                    run_local.progress_percent = 15
                                    sub_db.commit()
                            generate_case_and_script(
                                db=sub_db,
                                project=proj_local,
                                requirement=case_local.natural_requirement or case_local.title,
                                title=case_local.title,
                                module_name=case_local.module_name,
                                existing_case=case_local,
                                dom_cache=batch_dom_cache,
                                dom_cache_lock=batch_dom_lock,
                                db_lock=self._db_lock,
                            )
                            with self._db_lock:
                                run_local2 = sub_db.query(TestRun).filter(TestRun.id == rid_local).first()
                                if run_local2 and run_local2.status == "pending":
                                    run_local2.current_step = "阶段 1/2 已生成脚本，等待浏览器执行"
                                    run_local2.progress_percent = 25
                                    sub_db.commit()
                            return True
                        except Exception:
                            with self._db_lock:
                                sub_db.rollback()
                                run_local2 = sub_db.query(TestRun).filter(TestRun.id == rid_local).first()
                                if run_local2 and run_local2.status == "pending":
                                    run_local2.current_step = "预生成异常，将在执行阶段自动重试生成"
                                    sub_db.commit()
                            return False
                        finally:
                            sub_db.close()

                    max_workers = min(5, len(pregen_targets))
                    gen_done_cnt = 0
                    gen_fail_cnt = 0
                    with ThreadPoolExecutor(max_workers=max_workers) as pool:
                        futures = [pool.submit(_pregen_one, item) for item in pregen_targets]
                        for fut in as_completed(futures):
                            ok_one = False
                            try:
                                ok_one = bool(fut.result())
                            except Exception:
                                ok_one = False
                            gen_done_cnt += 1
                            if not ok_one:
                                gen_fail_cnt += 1
                            self._set_batch_phase(
                                batch_id,
                                phase="generating",
                                gen_total=len(pregen_targets),
                                gen_done=gen_done_cnt,
                                gen_failed=gen_fail_cnt,
                            )
                            if self._get_stop_mode(batch_id) == "force":
                                break
                    db.expire_all()

            self._set_batch_phase(batch_id, phase="running", run_started_at=time.time())

            # 阶段 2/2：读写智能分离调度（第 79 项决策）
            # 纯只读/匿名无状态用例按 effective_conc 并发隔离提速；涉及加购/删改/下单/退登等有状态写用例随后严格串行排队，零状态踩踏
            if is_batch and not preflight_blocked_reason and effective_conc > 1 and len(run_ids) >= 2:
                readonly_run_ids: List[int] = []
                stateful_run_ids: List[int] = []
                for rid_cls in run_ids:
                    r_cls = db.query(TestRun).filter(TestRun.id == rid_cls).first()
                    if not r_cls:
                        continue
                    c_cls = db.query(TestCase).filter(TestCase.id == r_cls.test_case_id).first()
                    c_meta_cls = self._case_meta(c_cls)
                    if c_cls and not is_stateful_write_case(c_cls.title, c_cls.natural_requirement or "", c_meta_cls):
                        readonly_run_ids.append(rid_cls)
                    else:
                        stateful_run_ids.append(rid_cls)

                if readonly_run_ids:
                    self._set_batch_phase(
                        batch_id,
                        phase="running",
                        readonly_concurrency=effective_conc,
                        readonly_total=len(readonly_run_ids),
                        stateful_total=len(stateful_run_ids),
                    )

                    def _exec_readonly_worker(rid_local: int) -> None:
                        stop_m = self._get_stop_mode(batch_id)
                        sub_db = SessionLocal()
                        try:
                            r_sub = sub_db.query(TestRun).filter(TestRun.id == rid_local).first()
                            if not r_sub:
                                return
                            if stop_m in ("graceful", "force"):
                                if r_sub.status not in TERMINAL_RUN_STATUSES:
                                    r_sub.status = "paused" if stop_m == "graceful" else "cancelled"
                                    r_sub.progress_percent = 0
                                    r_sub.current_step = (
                                        "已按用户指令安全暂停，支持一键断点续跑"
                                        if stop_m == "graceful"
                                        else "已强制终止（尚未执行）"
                                    )
                                    self._db_commit(sub_db)
                                return
                            self._execute_single_run(
                                sub_db,
                                r_sub,
                                batch_id,
                                suite_results_dir,
                                dom_cache=batch_dom_cache,
                                dom_cache_lock=batch_dom_lock,
                            )
                        finally:
                            sub_db.close()

                    with ThreadPoolExecutor(max_workers=min(effective_conc, len(readonly_run_ids))) as exec_pool:
                        futs = [exec_pool.submit(_exec_readonly_worker, rid_ro) for rid_ro in readonly_run_ids]
                        for fut in as_completed(futs):
                            try:
                                fut.result()
                            except Exception:
                                pass
                    db.expire_all()
                    for rid_ro in readonly_run_ids:
                        r_done = db.query(TestRun).filter(TestRun.id == rid_ro).first()
                        if r_done:
                            executed_runs.append(r_done)

                serial_queue = stateful_run_ids
            else:
                serial_queue = list(run_ids)

            for idx, run_id in enumerate(serial_queue):
                stop_mode = self._get_stop_mode(batch_id)
                run = db.query(TestRun).filter(TestRun.id == run_id).first()
                if not run:
                    continue

                if stop_mode in ("graceful", "force"):
                    # P0-2：仅 pending / running 可被改写为 paused / cancelled，终态不可逆
                    if run.status not in TERMINAL_RUN_STATUSES:
                        run.status = "paused" if stop_mode == "graceful" else "cancelled"
                        run.progress_percent = 0
                        run.current_step = "已按用户指令安全暂停，支持一键断点续跑" if stop_mode == "graceful" else "已强制终止（尚未执行）"
                        self._db_commit(db)
                    continue

                case = db.query(TestCase).filter(TestCase.id == run.test_case_id).first()
                case_meta = self._case_meta(case)
                allow_captcha = bool(
                    case and is_captcha_target_case(case.title, case.natural_requirement or "", case_meta)
                )

                # 若批跑前门禁已判定被拦截，非豁免用例 1 秒内直接标 blocked，区分 probed_url / case_target_url 并附拦截截图
                if preflight_blocked_reason and not allow_captcha:
                    case_targets = (
                        extract_target_urls(
                            base_url=project.base_url if project else "",
                            related_urls=str(case_meta.get("related_urls") or ""),
                            requirement=case.natural_requirement or "",
                            max_urls=2,
                        )
                        if case
                        else []
                    )
                    case_target_str = ", ".join(case_targets) if case_targets else (project.base_url if project else "")

                    log_entry = create_run_log(db, run)
                    append_log_line(log_entry.file_path, f"[批跑前置门禁拦截] scope=batch")
                    append_log_line(log_entry.file_path, f"  - 门禁实际探测地址 (probed_url)：{preflight_probed_url}")
                    append_log_line(log_entry.file_path, f"  - 跳转拦截页地址 (final_url)：{preflight_final_url}")
                    append_log_line(log_entry.file_path, f"  - 本用例关联业务地址 (case_target_url)：{case_target_str}")
                    append_log_line(log_entry.file_path, f"  - 拦截原因：{preflight_blocked_reason}")

                    # G-05 批次门禁证据截图去重：仅对批次首条被拦截记录拷贝与挂载 PNG 附件，其余记录引用批次共享图，杜绝 120 份重复图片把 Allure 撑爆
                    run_shots: List[str] = []
                    attach_this_shot = False
                    if preflight_shot_path and Path(preflight_shot_path).exists():
                        if not batch_preflight_shot_attached or not suite_results_dir:
                            run_shot_dir = SCREENSHOTS_DIR / run.run_code
                            run_shot_dir.mkdir(parents=True, exist_ok=True)
                            dst_shot = run_shot_dir / "preflight_blocked.png"
                            try:
                                shutil.copy2(preflight_shot_path, dst_shot)
                                run_shots.append(str(dst_shot))
                                attach_this_shot = True
                                batch_preflight_shot_attached = True
                                append_log_line(log_entry.file_path, f"  - 拦截页证据截图：{dst_shot.name}（批次代表证据图）")
                            except Exception:
                                pass
                        else:
                            append_log_line(
                                log_entry.file_path,
                                f"  - 拦截页证据截图：同批次共享 preflight_blocked.png（已去重，详见本批次首条拦截记录）",
                            )

                    run.status = "blocked"
                    run.failure_category = "env_blocked"
                    run.progress_percent = 0
                    run.duration_sec = 0.05
                    run.screenshots_json = json.dumps(run_shots, ensure_ascii=False)
                    run.screenshots_exist = len(run_shots) > 0
                    run.current_step = f"批跑前门禁拦截（probed={preflight_probed_url}），已跳过不计入业务失败"
                    run.ai_diagnosis = (
                        f"【批跑前置门禁拦截 | scope=batch】实际探测地址(probed_url)={preflight_probed_url}，"
                        f"本用例目标地址(case_target_url)={case_target_str}；{preflight_blocked_reason}"
                    )
                    run.doc_revision_advice = "请先在【项目管理】点击“捕获登录态”或上传有效的 storage_state.json，点击“校验会话”通过后再重跑（平台未修改您的原文档）。"
                    enforce_run_status_invariants(run)

                    results_dir = suite_results_dir if suite_results_dir else (ALLURE_RESULTS_DIR / run.run_code)
                    run.allure_results_dir = str(results_dir)
                    if not suite_results_dir and project:
                        write_allure_metadata(
                            results_dir=results_dir,
                            project_name=project.name,
                            base_url=project.base_url,
                            health_check_path=getattr(project, "health_check_path", "") or "",
                            has_storage_state=bool(project.storage_state_path and Path(project.storage_state_path).exists()),
                            preflight_check=preflight_check,
                            slow_mo_ms=run.slow_mo_ms,
                            headless=run.headless,
                            batch_id=run.run_code,
                        )
                    if case:
                        self._write_synthetic_blocked_allure_result(
                            results_dir,
                            run,
                            case,
                            f"[scope=batch | probed_url={preflight_probed_url} | case_target_url={case_target_str}] {preflight_blocked_reason}",
                            screenshot_path=run_shots[0] if run_shots else preflight_shot_path,
                            attach_screenshot=attach_this_shot,
                        )
                    src_doc_name = ""
                    if case and case.source_doc_id:
                        doc_obj = db.query(UploadedDocument).filter(UploadedDocument.id == case.source_doc_id).first()
                        if doc_obj:
                            src_doc_name = doc_obj.original_filename
                    append_structured_diagnosis_footer(db, run, log_entry, None, src_doc_name, case.source_row_no if case else None)
                    if not suite_results_dir:
                        rep_dir = generate_online_allure_report(results_dir, run.run_code)
                        if rep_dir:
                            run.allure_report_dir = str(rep_dir)
                            run.allure_exists = True
                    self._db_commit(db)
                    executed_runs.append(run)
                    continue

                self._execute_single_run(
                    db,
                    run,
                    batch_id,
                    suite_results_dir,
                    dom_cache=batch_dom_cache,
                    dom_cache_lock=batch_dom_lock,
                )
                executed_runs.append(run)

                # 用例间冷却间隔（第 34 项防频率过快）
                if idx < len(serial_queue) - 1 and run.cooldown_sec > 0 and not self._get_stop_mode(batch_id):
                    time.sleep(run.cooldown_sec)

            # P0-2：批次收尾先执行 Allure → DB 自动对账，再生成套件级总 Allure 报告
            if is_batch and suite_results_dir and executed_runs:
                self.reconcile_batch_allure_db(db, batch_id, suite_results_dir)
                report_dir = generate_online_allure_report(suite_results_dir, batch_id)
                if report_dir:
                    all_batch_runs = db.query(TestRun).filter(TestRun.batch_id == batch_id).all()
                    for br in all_batch_runs:
                        if br.status not in ("pending", "paused", "cancelled"):
                            br.allure_results_dir = str(suite_results_dir)
                            br.allure_report_dir = str(report_dir)
                            br.allure_exists = True
                    self._db_commit(db)
        finally:
            self._set_batch_phase(batch_id, phase="finished")
            with self._lock:
                self._batch_threads.pop(batch_id, None)
            db.close()

    def _execute_single_run(
        self,
        db: Session,
        run: TestRun,
        batch_id: str,
        suite_results_dir: Optional[Path],
        dom_cache: Optional[Dict[Any, Dict[str, Any]]] = None,
        dom_cache_lock: Optional[Any] = None,
    ) -> None:
        start_ts = time.perf_counter()
        project = db.query(Project).filter(Project.id == run.project_id).first()
        case = db.query(TestCase).filter(TestCase.id == run.test_case_id).first()
        if not project or not case:
            run.status = "error"
            run.current_step = "关联项目或测试用例不存在"
            self._db_commit(db)
            return

        with self._db_lock:
            log_entry = create_run_log(db, run)
        log_path = log_entry.file_path
        src_doc_name = ""
        if case.source_doc_id:
            doc_obj = db.query(UploadedDocument).filter(UploadedDocument.id == case.source_doc_id).first()
            if doc_obj:
                src_doc_name = doc_obj.original_filename

        def log(msg: str) -> None:
            append_log_line(log_path, msg)

        try:
            run.status = "running"
            run.progress_percent = 10
            run.current_step = "初始化执行环境与检查脚本"
            self._db_commit(db)
            log(f"开始执行测试用例：[{case.module_name}] {case.title}")

            # 演示商城可选执行前自动重置
            if run.auto_reset_mall and "/mall" in project.base_url:
                mall_sandbox_service.reset_state(keep_config=True)
                log("[沙盒重置] 已在执行前自动将星云演示商城业务数据恢复至干净初始状态（保留当前 V1/V2 与缺陷开关）")

            case_meta = self._case_meta(case)
            allow_captcha_target = is_captcha_target_case(case.title, case.natural_requirement or "", case_meta)

            # 本地靶场环境（127.0.0.1 / localhost）无公网 /__ngx_captcha/ 安全验证网关盾，公网网关专项用例直接标注 env_blocked 跳过
            if allow_captcha_target and is_local_base_url(project.base_url):
                reason_msg = f"当前项目 base_url（{project.base_url}）为本地测试靶场，未部署公网安全验证网关盾，该专项契约用例在本地环境不适用（已跳过，不计入业务失败）"
                log(f"[本地靶场跳过] {reason_msg}")
                run.status = "blocked"
                run.failure_category = "env_blocked"
                run.progress_percent = 0
                run.duration_sec = round(time.perf_counter() - start_ts, 2)
                run.current_step = "本地靶场无公网安全验证网关盾（已跳过，不计入业务失败）"
                run.ai_diagnosis = f"【本地靶场不适用】{reason_msg}"
                run.doc_revision_advice = "如需验证公网网关安全拦截契约，请切换至公网环境执行该专项用例（平台未修改您的原文档）。"
                enforce_run_status_invariants(run)
                results_dir = suite_results_dir if suite_results_dir else (ALLURE_RESULTS_DIR / run.run_code)
                results_dir.mkdir(parents=True, exist_ok=True)
                run.allure_results_dir = str(results_dir)
                if not suite_results_dir:
                    write_allure_metadata(
                        results_dir=results_dir,
                        project_name=project.name,
                        base_url=project.base_url,
                        health_check_path=getattr(project, "health_check_path", "") or "",
                        has_storage_state=bool(project.storage_state_path and Path(project.storage_state_path).exists()),
                        preflight_check=True,
                        slow_mo_ms=run.slow_mo_ms,
                        headless=run.headless,
                        batch_id=run.run_code,
                    )
                with self._allure_merge_lock:
                    self._write_synthetic_blocked_allure_result(
                        results_dir,
                        run,
                        case,
                        f"[scope=case | local_target_skip] {reason_msg}",
                    )
                with self._db_lock:
                    append_structured_diagnosis_footer(db, run, log_entry, None, src_doc_name, case.source_row_no)
                    if not suite_results_dir:
                        rep_dir = generate_online_allure_report(results_dir, run.run_code)
                        if rep_dir:
                            run.allure_report_dir = str(rep_dir)
                            run.allure_exists = True
                    db.commit()
                return

            # 第 16 项：提交无脚本用例（或已标为过期的旧域名/旧定位脚本）支持一键自动生成后直接执行
            if not (case.script_code or "").strip() or bool(getattr(case, "script_stale", False)):
                is_stale_regen = bool((case.script_code or "").strip() and getattr(case, "script_stale", False))
                run.progress_percent = 25
                run.current_step = (
                    "检测到脚本已过期（站点或定位库变更），正在自动重采 DOM 并重新生成脚本"
                    if is_stale_regen
                    else "检测到无脚本用例，正在自动采集 DOM 并调用 AI 生成脚本"
                )
                self._db_commit(db)
                log(
                    "[自动流水线] 检测到已过期脚本（script_stale=True），自动重新采集实时 DOM 并生成适配当前站点的脚本..."
                    if is_stale_regen
                    else "[自动流水线] 用例尚无自动化脚本，自动启动 DOM 感知 + 用户定位库优先融合 + AI 脚本生成..."
                )
                generate_case_and_script(
                    db=db,
                    project=project,
                    requirement=case.natural_requirement or case.title,
                    title=case.title,
                    module_name=case.module_name,
                    existing_case=case,
                    log_cb=log,
                    dom_cache=dom_cache,
                    dom_cache_lock=dom_cache_lock,
                    db_lock=self._db_lock,
                )
                with self._db_lock:
                    db.refresh(case)

            script_code = case.script_code or ""
            run.executed_script_code = script_code
            run.progress_percent = 35
            run.current_step = "执行 Python AST 安全白名单与 Playwright API 校验"
            self._db_commit(db)

            ast_res = validate_script_ast(script_code, strict_playwright_lint=True, allow_captcha_target=allow_captcha_target)
            if not ast_res["safe"]:
                raise ScriptValidationError("AST 与 Playwright API 安全校验拦截：" + "; ".join(ast_res["errors"]))
            log("[安全守卫] AST 白名单与 Playwright API 静态校验通过，准备拉起隔离 Playwright 子进程执行")

            # 第 79 项并发安全防竞态：每个 run 永远写入专属独立结果子目录完成打标，再原子合并到 suite_results_dir
            run_results_dir = ALLURE_RESULTS_DIR / run.run_code
            run_results_dir.mkdir(parents=True, exist_ok=True)
            before_result_files = {p.name for p in run_results_dir.glob("*-result.json")}
            shot_dir = SCREENSHOTS_DIR / run.run_code
            shot_dir.mkdir(parents=True, exist_ok=True)

            run.progress_percent = 50
            run.current_step = "正在浏览器中执行 Playwright 自动化测试"
            self._db_commit(db)

            rc, output, timed_out = self._run_pytest_subprocess(
                db=db,
                run=run,
                project=project,
                case=case,
                script_code=script_code,
                results_dir=run_results_dir,
                shot_dir=shot_dir,
                allow_captcha_target=allow_captcha_target,
                log_cb=log,
            )

            healing_record: Optional[HealingLog] = None

            # P0-2：强制终止不得覆盖已自然收敛出 pytest 终态的 run（彻底根治 run 63 Allure=failed 而 DB=cancelled 冲突）
            interrupted_after_finish = False
            if self._get_stop_mode(batch_id) == "force":
                if _pytest_finished_with_summary(output, rc, timed_out):
                    interrupted_after_finish = True
                    log("[强制终止-终态保护] pytest 子进程已先于强杀自然结束，按真实执行结果保留终态，仅终止后续队列")
                else:
                    run.status = "cancelled"
                    run.failure_category = "none"
                    run.progress_percent = 0
                    run.current_step = "已被用户强制立即终止"
                    run.duration_sec = round(time.perf_counter() - start_ts, 2)
                    with self._db_lock:
                        db.commit()
                        log("[强制终止] 用户触发强制终止，已强杀测试子进程树")
                        append_structured_diagnosis_footer(db, run, log_entry, None, src_doc_name, case.source_row_no)
                    return

            # P0-2：优先识别安全验证/验证码拦截（包含 conftest 自动 pytest.skip("[ENV_BLOCKED]") 或运行期输出命中）
            is_env_blocked = False
            blocked_reason = ""
            if not allow_captcha_target:
                if "[ENV_BLOCKED]" in output:
                    is_env_blocked = True
                    m_blk = re.search(r"\[ENV_BLOCKED\]\s*([^\n]+)", output)
                    blocked_reason = m_blk.group(1).strip() if m_blk else "目标页命中网关安全验证/验证码拦截"
                elif rc != 0:
                    blk_hit, blk_msg = detect_blocked_in_output(output)
                    if blk_hit:
                        is_env_blocked = True
                        blocked_reason = blk_msg

            final_status = "failed"
            if is_env_blocked:
                final_status = "blocked"
                run.failure_category = "env_blocked"
                run.ai_diagnosis = f"【环境/网关安全验证拦截】{blocked_reason}（已标记 blocked 跳过，不计入业务失败，未触发自愈空转）"
                run.doc_revision_advice = "请前往【项目管理】点击“捕获登录态”完成人工过检或上传有效 storage_state.json 后重跑（平台未修改您的原文档）。"
                run.progress_percent = 90
                run.current_step = "命中环境/安全验证拦截（已跳过，不计入业务失败）"
                self._db_commit(db)
                log(f"[环境拦截跳过] {blocked_reason} —— 已按 blocked 归类，跳过自愈避免空转")
            elif rc == 0:
                final_status = "passed"
                run.failure_category = "none"
                run.progress_percent = 90
                run.current_step = "测试全部通过，正在生成 Allure 报告"
                self._db_commit(db)
                log("[执行通过] 所有测试步骤与业务断言均一次性通过！")
            else:
                log(f"[首次执行失败] pytest 退出码={rc}，超时={timed_out}")
                # 第 77 项决策：精准放行纯定位/交互层失效（含 element(s) not found / strict mode / hidden / pointer intercept），
                # 同时严格屏蔽真实业务断言失败，并在自愈后叠加代码级 AST 断言守恒护栏严防洗白缺陷
                is_locator_err = _is_healable_locator_failure(output, timed_out)

                healed_ok = False
                heal_blocked = False
                if is_locator_err and run.healing_enabled:
                    run.progress_percent = 68
                    run.current_step = "检测到页面定位器失效，正在触发 AI 自愈修复"
                    self._db_commit(db)
                    log("[AI 自愈启动] 识别为定位/交互层失效（非业务值断言错误），正在重采目标页实时 DOM + 融合定位库请求最小化补丁...")

                    healing_record, heal_blocked, heal_block_reason = self._attempt_self_heal(
                        db=db,
                        run=run,
                        project=project,
                        case=case,
                        old_script=script_code,
                        error_output=output,
                        results_dir=run_results_dir,
                        shot_dir=shot_dir,
                        allow_captcha_target=allow_captcha_target,
                        log_cb=log,
                        run_start_ts=start_ts,
                    )
                    if heal_blocked:
                        final_status = "blocked"
                        run.failure_category = "env_blocked"
                        run.ai_diagnosis = f"【自愈期检测到环境拦截】{heal_block_reason}（已立即终止自愈并转为 blocked）"
                        run.doc_revision_advice = "请先在【项目管理】配置有效 storage_state.json 登录态后重跑（平台未修改原文档）。"
                        run.progress_percent = 90
                        run.current_step = "自愈重采命中安全验证页，已终止并标 blocked"
                        self._db_commit(db)
                        log(f"[自愈终止] 命中安全验证拦截页（{heal_block_reason}），已转为 blocked 不再重试")
                    elif healing_record and healing_record.is_success:
                        healed_ok = True
                        final_status = "healed_passed"
                        run.failure_category = "healed_passed"
                        run.executed_script_code = healing_record.patched_script
                        run.ai_diagnosis = healing_record.heal_reason
                        run.doc_revision_advice = healing_record.doc_revision_advice
                        run.progress_percent = 90
                        run.current_step = "AI 自愈重跑通过，正在生成报告"
                        self._db_commit(db)
                        log("[AI 自愈成功] 补丁已通过 AST 断言守恒护栏且重跑通过！原上传文档保持只读未改动，修订建议已写入日志末尾。")

                if not healed_ok and not heal_blocked:
                    final_status = "failed"
                    run.progress_percent = 85
                    run.current_step = "正在进行 AI 错误归因与缺陷诊断"
                    self._db_commit(db)
                    if timed_out:
                        # 看门狗硬超时熔断属基础设施超时异常，直接确定性归因
                        cat = "env_error"
                        run.ai_diagnosis = "【看门狗硬超时熔断】单条用例执行超过硬超时阈值，已被执行引擎自动终止并清理孤儿进程。"
                        run.doc_revision_advice = "请检查是否存在死等待或网络响应过慢，可适当优化页面等待逻辑后重跑（平台未修改原文档）。"
                    else:
                        # 第 81 项决策：真实执行失败 100% 由第三方大模型完成五维深度归因与修订建议
                        diag = self._diagnose_failure(db, case, output, log)
                        cat = diag.get("failure_category", "site_bug")
                        diag_text = str(diag.get("diagnosis") or "")
                        advice_text = str(diag.get("doc_revision_advice") or "")

                        # 第 77 项决策：物理证据制 blocked 硬代码复核，彻底消灭“幽灵 blocked”
                        phys_blocked, _ = detect_blocked_in_output(output)
                        if (not allow_captcha_target) and phys_blocked:
                            cat = "env_blocked"
                            final_status = "blocked"
                        elif cat == "env_blocked" and not phys_blocked:
                            cat = _infer_fallback_category_when_not_blocked(output)
                            final_status = "failed"
                            diag_text = (
                                f"{diag_text} [框架硬复核：执行输出无物理安全验证/网关拦截证据，已拦截 AI 误判 env_blocked 并纠偏为 {cat}]"
                            ).strip()
                            log(f"[物理证据复核] LLM 返回 env_blocked 但输出无物理拦截特征，已纠偏为 {cat}（保持 failed）")

                        run.ai_diagnosis = diag_text
                        run.doc_revision_advice = advice_text
                    run.failure_category = cat
                    log(f"[错误归因] 分类={run.failure_category} | 状态={final_status} | {run.ai_diagnosis}")

            # 收集截图 & 保真压缩 pytest 输出（保留头部真实堆栈，折叠超长 Aria snapshot；自愈通过保留最终通过输出）
            shots = sorted([str(p) for p in shot_dir.glob("*.png")])
            run.screenshots_json = json.dumps(shots, ensure_ascii=False)
            run.screenshots_exist = len(shots) > 0
            if final_status != "healed_passed":
                run.pytest_output = _compact_pytest_output(output, max_chars=12000)
            run.status = final_status
            enforce_run_status_invariants(run)

            # 在当前 run 专属目录打标签（零并发竞态），再原子合并至批次套件目录
            self._tag_allure_results(run_results_dir, before_result_files, run, case)
            if suite_results_dir:
                self._merge_allure_to_suite(run_results_dir, suite_results_dir)
                run.allure_results_dir = str(suite_results_dir)
            else:
                run.allure_results_dir = str(run_results_dir)

            # 单条独立执行时立即写入环境元数据并生成在线 Allure 报告（批量模式由外层统一合并生成 1 份套件级总报告）
            if not suite_results_dir:
                write_allure_metadata(
                    results_dir=run_results_dir,
                    project_name=project.name,
                    base_url=project.base_url,
                    health_check_path=getattr(project, "health_check_path", "") or "",
                    has_storage_state=bool(project.storage_state_path and Path(project.storage_state_path).exists()),
                    preflight_check=True,
                    slow_mo_ms=run.slow_mo_ms,
                    headless=run.headless,
                    batch_id=run.run_code,
                )
                rep_dir = generate_online_allure_report(run_results_dir, run.run_code)
                if rep_dir:
                    run.allure_report_dir = str(rep_dir)
                    run.allure_exists = True
                    log(f"[Allure报告] 在线标准报告生成成功：{rep_dir.name}")

            run.duration_sec = round(time.perf_counter() - start_ts, 2)
            run.progress_percent = 0 if run.status == "blocked" else 100
            step_text = {
                "passed": "执行通过",
                "healed_passed": "AI 自愈通过（详见日志修订建议）",
                "blocked": "环境/安全验证拦截（已跳过，不计入业务失败）",
                "failed": "执行失败（已生成归因报告）",
            }.get(run.status, "执行结束")
            if interrupted_after_finish:
                step_text += "（完成后批次收到强制终止，已保留真实终态）"
            run.current_step = step_text

            # 先写入日志末尾结构化诊断与只读修订建议报告，再一次性对外提交终态
            with self._db_lock:
                append_structured_diagnosis_footer(db, run, log_entry, healing_record, src_doc_name, case.source_row_no)
                db.commit()

        except ScriptValidationError as exc:
            run.status = "error"
            run.failure_category = "case_doc_error"
            run.ai_diagnosis = f"【脚本静态安全/API 校验未通过】{exc}"
            run.doc_revision_advice = "脚本未通过 AST 安全白名单或 Playwright API 静态防呆检查（非网络环境问题），请点击“重新生成”或在线修订脚本。"
            run.duration_sec = round(time.perf_counter() - start_ts, 2)
            run.progress_percent = 100
            run.current_step = f"脚本静态校验拦截：{str(exc)[:80]}"
            with self._db_lock:
                db.commit()
                log(f"[脚本校验拦截] {exc}")
                append_structured_diagnosis_footer(db, run, log_entry, None, src_doc_name, case.source_row_no)
        except Exception as exc:
            run.status = "error"
            run.failure_category = "env_error"
            run.ai_diagnosis = f"执行引擎异常：{exc}"
            run.doc_revision_advice = "请查看测试日志排查运行环境或目标站点连通性问题。"
            run.duration_sec = round(time.perf_counter() - start_ts, 2)
            run.progress_percent = 100
            run.current_step = f"执行异常：{str(exc)[:80]}"
            with self._db_lock:
                db.commit()
                log(f"[执行异常] {exc}")
                append_structured_diagnosis_footer(db, run, log_entry, None, src_doc_name, case.source_row_no)

    def _run_pytest_subprocess(
        self,
        db: Session,
        run: TestRun,
        project: Project,
        case: TestCase,
        script_code: str,
        results_dir: Path,
        shot_dir: Path,
        allow_captcha_target: bool = False,
        log_cb=None,
    ) -> tuple[int, str, bool]:
        """在独立临时目录落盘 conftest.py + test_helpers.py + 脚本，以受硬超时看门狗监控的子进程运行 pytest。"""
        work_dir = GENERATED_TESTS_DIR / run.run_code
        work_dir.mkdir(parents=True, exist_ok=True)
        (work_dir / "conftest.py").write_text(_CONFTEST_TEMPLATE, encoding="utf-8")
        (work_dir / "test_helpers.py").write_text(_TEST_HELPERS_TEMPLATE, encoding="utf-8")
        test_file = work_dir / f"test_{run.run_code.lower().replace('-', '_')}.py"
        test_file.write_text(script_code, encoding="utf-8")

        meta = self._case_meta(case)
        use_anonymous_ctx = allow_captcha_target or is_anonymous_target_case(case.title, case.natural_requirement or "", meta)
        env = os.environ.copy()
        env.update(
            {
                "AUTOTEST_BASE_URL": project.base_url,
                "AUTOTEST_HEADLESS": "1" if run.headless else "0",
                "AUTOTEST_SLOW_MO": str(run.slow_mo_ms),
                "AUTOTEST_TIMEOUT_MS": str(max(5, project.timeout_sec) * 1000),
                "AUTOTEST_VP_W": str(project.viewport_width),
                "AUTOTEST_VP_H": str(project.viewport_height),
                "AUTOTEST_STORAGE_STATE": "" if use_anonymous_ctx else (project.storage_state_path or ""),
                "AUTOTEST_ALLOW_CAPTCHA_TARGET": "1" if allow_captcha_target else "0",
                "AUTOTEST_CASE_PRIORITY": str(meta.get("priority") or ""),
                "AUTOTEST_CASE_MODULE": str(case.module_name or ""),
                "AUTOTEST_SHOT_DIR": str(shot_dir),
                "PYTHONIOENCODING": "utf-8",
            }
        )
        # D3 环境变量安全注入：仅注入子进程 env，严禁在日志/Allure 中回显明文密码；未配置时显式清理防止宿主机残留污染
        test_account_user = str(getattr(project, "test_account_user", "") or "").strip()
        test_account_password = str(getattr(project, "test_account_password", "") or "").strip()
        if test_account_user:
            env["TARGET_TEST_USER"] = test_account_user
        else:
            env.pop("TARGET_TEST_USER", None)
        if test_account_password:
            env["TARGET_TEST_PASSWORD"] = test_account_password
        else:
            env.pop("TARGET_TEST_PASSWORD", None)

        hard_timeout = max(30, get_setting_int(db, "single_case_timeout_sec", 120))
        cmd = [
            sys.executable,
            "-m",
            "pytest",
            "-p",
            "no:playwright",
            str(test_file),
            "-v",
            "-s",
            "--tb=short",
            f"--alluredir={results_dir}",
        ]
        log_cb(f"[子进程启动] 硬超时看门狗={hard_timeout}s | slow_mo={run.slow_mo_ms}ms | 无头={run.headless}")

        proc = subprocess.Popen(
            cmd,
            cwd=str(work_dir),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="ignore",
            env=env,
        )
        with self._lock:
            self._active_procs[run.id] = proc

        timed_out = False
        out_text = ""
        try:
            out_text, _ = proc.communicate(timeout=hard_timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            log_cb(f"[看门狗熔断] 单条用例超过硬超时阈值 {hard_timeout}s，正在强杀 pytest 与孤儿 Chromium 进程树...")
            _kill_process_tree(proc.pid)
            try:
                out_text, _ = proc.communicate(timeout=5)
            except Exception:
                out_text = f"TimeoutError: 单条用例执行超过硬超时看门狗阈值（{hard_timeout}s）已被自动熔断清理。"
        finally:
            with self._lock:
                self._active_procs.pop(run.id, None)

        concise_lines = _extract_concise_pytest_error(out_text, max_chars=2600).splitlines()
        for line in concise_lines[:35]:
            if line.strip():
                log_cb(f"  [pytest] {line}")

        return proc.returncode if not timed_out else -1, out_text, timed_out

    def _attempt_self_heal(
        self,
        db: Session,
        run: TestRun,
        project: Project,
        case: TestCase,
        old_script: str,
        error_output: str,
        results_dir: Path,
        shot_dir: Path,
        allow_captcha_target: bool = False,
        log_cb=None,
        run_start_ts: Optional[float] = None,
    ) -> tuple[Optional[HealingLog], bool, str]:
        """定位器失效可控 2 轮渐进式自愈：匿名上下文一致重采 DOM（遇拦截熔断）-> 最小补丁 -> AST/双重防洗白校验 -> 重跑验证。"""
        heal_start = time.perf_counter()
        orig_script = old_script
        dom_elements = []
        meta = self._case_meta(case)
        use_anonymous_ctx = allow_captcha_target or is_anonymous_target_case(
            case.title, case.natural_requirement or "", meta
        )
        is_stateful_write = is_stateful_write_case(case.title, case.natural_requirement or "", meta)
        target_urls = extract_target_urls(
            base_url=project.base_url,
            related_urls=str(meta.get("related_urls") or ""),
            requirement=case.natural_requirement or "",
        )
        try:
            dom_meta = probe_urls_dom(
                urls=target_urls,
                timeout_sec=project.timeout_sec,
                viewport_width=project.viewport_width,
                viewport_height=project.viewport_height,
                storage_state_path="" if use_anonymous_ctx else (project.storage_state_path or ""),
                scan_mall_modals=("/mall" in project.base_url),
            )
            # P1-8：若自愈重采 DOM 命中安全验证弹层，立刻终止自愈并返回 blocked，避免 20~40s 无效空转
            if dom_meta.get("is_blocked") and not allow_captcha_target:
                blk_reason = dom_meta.get("blocked_reason") or "目标页呈现安全验证弹层"
                if log_cb:
                    log_cb(f"[自愈熔断] 目标页 {', '.join(target_urls)} 命中安全验证拦截（{blk_reason}），取消自愈直接转 blocked")
                return None, True, blk_reason
            dom_elements = dom_meta.get("elements") or []
            if log_cb:
                log_cb(f"[自愈DOM重采] 已探测 {', '.join(target_urls)}（匿名={use_anonymous_ctx}），获取最新有效交互节点 {len(dom_elements)} 个")
        except Exception as exc:
            if log_cb:
                log_cb(f"[自愈DOM重采失败] {exc}")

        # 第 77 & 80 项决策：将用户精选定位库（有状态写用例保留前置锚点）与去空蒸馏 DOM Top 50 注入自愈上下文
        loc_budget = 38 if is_stateful_write else 30
        try:
            matched_locs = match_project_locators(
                db,
                project.id,
                target_urls=target_urls,
                module_name=case.module_name or "",
                title=case.title or "",
                requirement=case.natural_requirement or "",
                max_items=loc_budget,
                is_stateful_write=is_stateful_write,
            )
        except TypeError:
            matched_locs = match_project_locators(
                db,
                project.id,
                target_urls=target_urls,
                module_name=case.module_name or "",
                title=case.title or "",
                requirement=case.natural_requirement or "",
                max_items=loc_budget,
            )
        compact_locs = compact_locators_for_prompt(matched_locs, max_items=loc_budget)
        provider, llm_cfg = get_active_llm_provider(db)

        def _run_heal_round(
            round_no: int,
            base_script: str,
            cur_error_output: str,
        ) -> tuple[Optional[HealingLog], bool, str, str, str, bool]:
            round_start = time.perf_counter()
            concise_err = _extract_concise_pytest_error(cur_error_output, max_chars=2400)
            _, failed_loc = _extract_error_lineno_and_locator(cur_error_output)
            compact_dom = _compact_balanced_dom_for_heal(
                dom_elements,
                error_excerpt=concise_err,
                failed_loc=failed_loc,
                ctx_text=f"{case.title} {failed_loc} {concise_err[:400]}",
                max_items=50,
            )
            user_prompt = json.dumps(
                {
                    "heal_round": round_no,
                    "case_title": case.title,
                    "target_urls": target_urls,
                    "failed_locator": failed_loc,
                    "error_excerpt": concise_err,
                    "old_script": base_script,
                    "user_locators_priority": compact_locs,
                    "realtime_dom_elements": compact_dom,
                },
                ensure_ascii=False,
                separators=(",", ":"),
            )
            heal_res = provider.chat_json(
                system_prompt=PROMPT_HEAL_SYSTEM,
                user_prompt=user_prompt,
                task_kind="self_heal",
                context={
                    "old_script": base_script,
                    "failed_locator": failed_loc,
                    "dom_elements": dom_elements,
                    "user_locators": matched_locs,
                },
                log_cb=log_cb,
            )
            # 第 77 项决策：移除扫描 AI 解释文本触发的误杀逻辑，仅允许基于浏览器物理 DOM 探测结果置 blocked
            if heal_res.get("blocked_by_captcha") and not dom_elements and not allow_captcha_target:
                return None, True, str(heal_res.get("heal_reason") or "诊断命中安全验证拦截页"), base_script, "", False

            patched_script = str(heal_res.get("patched_script") or "").strip()
            can_heal = bool(heal_res.get("can_heal", False)) and bool(patched_script) and patched_script != base_script
            is_success = False
            heal_reason_text = str(heal_res.get("heal_reason") or "").strip()
            next_out = ""
            next_to = False
            hit_blocked = False
            hit_blk_reason = ""

            if can_heal:
                ast_ok = validate_script_ast(patched_script, strict_playwright_lint=True, allow_captcha_target=allow_captcha_target)
                if not ast_ok["safe"]:
                    if log_cb:
                        log_cb(f"[第{round_no}轮自愈拦截] AI 自愈脚本未通过 AST/Playwright 校验：{ast_ok['errors']}")
                    heal_reason_text = f"【AST 静态校验拦截】{'; '.join(ast_ok['errors'])}"
                else:
                    # 第 77 项 & V3.9 双重防洗白校验：第2轮同时校对 round1->round2 与 orig->round2，严防累积洗白
                    integrity_base = validate_heal_patch_integrity(base_script, patched_script)
                    integrity_orig = (
                        validate_heal_patch_integrity(orig_script, patched_script)
                        if base_script != orig_script
                        else {"valid": True, "reasons": []}
                    )
                    if not integrity_base["valid"] or not integrity_orig["valid"]:
                        merged_reasons = list(
                            dict.fromkeys((integrity_base.get("reasons") or []) + (integrity_orig.get("reasons") or []))
                        )
                        guard_msg = "；".join(merged_reasons)
                        if log_cb:
                            log_cb(f"[第{round_no}轮防洗白护栏拦截] 已一票否决自愈补丁：{guard_msg}")
                        heal_reason_text = f"【AST 断言守恒护栏拦截（拒绝洗白）】{guard_msg}"
                    else:
                        if log_cb:
                            log_cb(f"[第{round_no}轮自愈重跑] 补丁脚本已通过 AST 白名单与断言守恒护栏校验，正在执行重跑验证...")
                        if run.auto_reset_mall and "/mall" in project.base_url:
                            mall_sandbox_service.reset_state(keep_config=True)
                        for old_f in results_dir.glob("*-result.json"):
                            try:
                                old_f.unlink()
                            except Exception:
                                pass
                        rc_r, out_r, to_r = self._run_pytest_subprocess(
                            db=db,
                            run=run,
                            project=project,
                            case=case,
                            script_code=patched_script,
                            results_dir=results_dir,
                            shot_dir=shot_dir,
                            allow_captcha_target=allow_captcha_target,
                            log_cb=log_cb,
                        )
                        next_out, next_to = out_r, to_r
                        if not allow_captcha_target:
                            if "[ENV_BLOCKED]" in out_r:
                                hit_blocked = True
                                m_b = re.search(r"\[ENV_BLOCKED\]\s*([^\n]+)", out_r)
                                hit_blk_reason = m_b.group(1).strip() if m_b else "自愈重跑命中安全验证拦截"
                            elif rc_r != 0:
                                blk_h, blk_m = detect_blocked_in_output(out_r)
                                if blk_h:
                                    hit_blocked = True
                                    hit_blk_reason = blk_m
                        is_success = (rc_r == 0) and (not hit_blocked) and ("[ENV_BLOCKED]" not in out_r)
                        if is_success:
                            run.pytest_output = _compact_pytest_output(out_r, max_chars=12000)

            round_prefix = f"[第{round_no}轮]"
            tagged_reason = heal_reason_text if heal_reason_text.startswith(round_prefix) else f"{round_prefix} {heal_reason_text}".strip()

            hlog = HealingLog(
                test_run_id=run.id,
                llm_config_id=llm_cfg.id if llm_cfg else None,
                failed_locator=str(heal_res.get("failed_locator") or failed_loc)[:500],
                suggested_locator=str(heal_res.get("suggested_locator") or "")[:500],
                error_message=concise_err[:1500],
                old_script=orig_script,
                patched_script=patched_script,
                heal_reason=tagged_reason,
                doc_revision_advice=str(heal_res.get("doc_revision_advice") or ""),
                is_success=is_success,
                heal_duration_sec=round(time.perf_counter() - round_start, 2),
            )
            with self._db_lock:
                db.add(hlog)
                db.commit()
                db.refresh(hlog)
            return hlog, hit_blocked, hit_blk_reason, patched_script, next_out, next_to

        lineno1, loc1 = _extract_error_lineno_and_locator(error_output)
        hlog1, blk1, blk_reason1, r1_script, out1, to1 = _run_heal_round(1, orig_script, error_output)
        if blk1:
            return hlog1, True, blk_reason1
        if hlog1 is None or hlog1.is_success:
            return hlog1, False, ""

        # V3.9 可控第 2 轮渐进自愈：仅当第 1 轮重跑推进了报错行号或变更了失效定位器、新失败仍属可自愈定位失效且未超预算（<90s）才触发
        if out1 and not to1:
            lineno2, loc2 = _extract_error_lineno_and_locator(out1)
            progressed = (lineno2 > lineno1 > 0) or (bool(loc2) and loc2 != loc1)
            healable2 = _is_healable_locator_failure(out1, to1)
            elapsed_total = time.perf_counter() - (run_start_ts if run_start_ts is not None else heal_start)
            if progressed and healable2 and elapsed_total < 90.0:
                if log_cb:
                    log_cb(
                        f"[第2轮自愈启动] 第1轮重跑报错推进（行号 {lineno1}->{lineno2}，定位器 {loc1!r}->{loc2!r}），"
                        f"已耗 {elapsed_total:.1f}s < 90s，启动第 2 轮最小化修复..."
                    )
                hlog2, blk2, blk_reason2, _, _, _ = _run_heal_round(2, r1_script, out1)
                if blk2:
                    return hlog2, True, blk_reason2
                if hlog2 is not None:
                    return hlog2, False, ""

        return hlog1, False, ""

    def _diagnose_failure(self, db: Session, case: TestCase, error_output: str, log_cb) -> Dict[str, Any]:
        provider, _ = get_active_llm_provider(db)
        user_prompt = json.dumps(
            {
                "case_title": case.title,
                "expected_result": (case.expected_result or "")[:400],
                "error_output": _extract_concise_pytest_error(error_output, max_chars=1800),
            },
            ensure_ascii=False,
            separators=(",", ":"),
        )
        return provider.chat_json(
            system_prompt=PROMPT_DIAG_SYSTEM,
            user_prompt=user_prompt,
            task_kind="diagnose_failure",
            context={"error_output": error_output},
            log_cb=log_cb,
        )


execution_coordinator = ExecutionCoordinator()
