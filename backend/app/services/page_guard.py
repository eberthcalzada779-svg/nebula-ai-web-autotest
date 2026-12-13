"""通用网关/验证码拦截识别、用例目标页提取与批跑前置会话门禁服务（面向任意外部 Web 站点）。"""

import json
import re
import time
from pathlib import Path
from typing import Dict, Any, List, Optional, Tuple
from urllib.parse import urljoin, urlparse, urlunparse

from playwright.sync_api import sync_playwright

# 常见网关/人机/反爬安全验证拦截特征（通用化特征库，非单一站点写死）
BLOCKED_URL_MARKERS: Tuple[str, ...] = (
    "/__ngx_captcha/",
    "__ngx_captcha",
    "/captcha",
    "/waf_verify",
    "/cdn-cgi/challenge",
    "/anti-bot",
    "/bot-check",
    "/verify-human",
)

BLOCKED_TITLE_KEYWORDS: Tuple[str, ...] = (
    "安全验证",
    "人机验证",
    "行为验证",
    "请完成验证",
    "just a moment",
    "attention required",
    "access denied",
    "human verification",
)

BLOCKED_BODY_KEYWORDS: Tuple[str, ...] = (
    "请算出图中的结果",
    "请完成安全验证",
    "人机身份验证",
    "verify you are human",
    "checking your browser",
    "安全验证弹层",
)

BLOCKED_OUTPUT_MARKERS: Tuple[str, ...] = (
    "[env_blocked]",
    "__ngx_captcha",
    "请算出图中的结果",
    "网关安全验证",
    "人机验证",
    "verify you are human",
    "页面标题命中安全验证拦截",
    "页面正文命中安全验证提示",
    "url 命中安全验证拦截路径",
)

# 严格验证码契约专项用例白名单正则（仅匹配标题，严禁扫描长段自然语言需求，并排除常规业务词）
_CAPTCHA_CONTRACT_TITLE_PATTERNS = (
    re.compile(r"触发.*(?:nginx|网关)?安全验证拦截", re.I),
    re.compile(r"(?:nginx|网关)?安全验证.*(?:挑战|拼图|拦截)", re.I),
    re.compile(r"无验证\s*cookie.*冷启动.*(?:安全验证|拦截)", re.I),
)
_NON_CAPTCHA_BUSINESS_WORDS = (
    "登录页",
    "注册页",
    "找回密码",
    "无效简写",
    "个人中心",
    "购物车",
    "收货地址",
    "订单确认",
    "商品详情",
    "首页未登录态",
    "安全退出",
    "正向登录",
)

# 注入到 pytest conftest.py 与独立导出脚本中的通用页面身份守卫函数代码
CONFTEST_PAGE_GUARD_SNIPPET = r'''
_BLOCKED_URL_MARKERS = (
    "/__ngx_captcha/",
    "__ngx_captcha",
    "/captcha",
    "/waf_verify",
    "/cdn-cgi/challenge",
    "/anti-bot",
    "/bot-check",
    "/verify-human",
)
_BLOCKED_TITLE_KEYWORDS = (
    "安全验证",
    "人机验证",
    "行为验证",
    "请完成验证",
    "just a moment",
    "attention required",
    "human verification",
)
_BLOCKED_BODY_KEYWORDS = (
    "请算出图中的结果",
    "请完成安全验证",
    "人机身份验证",
    "verify you are human",
)


def is_blocked_page_live(pg) -> tuple:
    """实时检测当前页面是否落入网关安全验证/验证码拦截页（通用防假阳性守卫）。"""
    try:
        cur_url = (pg.url or "").lower()
        for mk in _BLOCKED_URL_MARKERS:
            if mk in cur_url:
                return True, f"URL 命中安全验证拦截路径：{pg.url}"
        title = (pg.title() or "").strip()
        title_low = title.lower()
        for kw in _BLOCKED_TITLE_KEYWORDS:
            if kw in title_low:
                return True, f"页面标题命中安全验证拦截：{title}"
        body_text = ""
        try:
            body_text = (pg.locator("body").inner_text(timeout=1500) or "")[:800]
        except Exception:
            pass
        body_low = body_text.lower()
        for kw in _BLOCKED_BODY_KEYWORDS:
            if kw in body_low:
                return True, f"页面正文命中安全验证提示：{kw}"
        try:
            if (
                pg.locator("#refresh").count() > 0
                and pg.locator("#retry").count() > 0
                and pg.locator("#done").count() > 0
            ):
                return True, "页面 DOM 命中安全验证弹层控件组（#refresh/#retry/#done）"
        except Exception:
            pass
    except Exception:
        pass
    return False, ""


def assert_page_not_blocked(pg) -> None:
    """非验证码专项用例在访问页面后调用：若命中安全验证页立即 pytest.skip 并打上 [ENV_BLOCKED] 标记。"""
    if os.environ.get("AUTOTEST_ALLOW_CAPTCHA_TARGET", "0") == "1":
        return
    blocked, reason = is_blocked_page_live(pg)
    if blocked:
        try:
            allure.dynamic.tag("blocked")
            allure.dynamic.label("failure_category", "env_blocked")
        except Exception:
            pass
        pytest.skip(f"[ENV_BLOCKED] {reason}（请先在项目管理页配置有效 storage_state 登录态，不计入业务失败）")


def click_and_follow(pg, locator, timeout: int = 8000):
    """
    通用新标签页安全点击跟随助手：
    - 若目标元素（或其最近祖先 <a>）声明 target="_blank"，自动通过 context.expect_page 接管新标签页并返回；
    - 若未显式声明 _blank 但点击后由 JS window.open 弹出新标签页，同样自动切换并返回新 Page；
    - 若为同页跳转或同页交互，零额外超时等待，直接返回原 Page。
    """
    target_attr = ""
    try:
        target_attr = (locator.get_attribute("target", timeout=1500) or "").strip().lower()
        if not target_attr:
            target_attr = (
                locator.evaluate("el => (el.closest && el.closest('a') ? el.closest('a').getAttribute('target') : '') || ''")
                or ""
            ).strip().lower()
    except Exception:
        target_attr = ""

    if target_attr == "_blank":
        with pg.context.expect_page(timeout=timeout) as _np_info:
            locator.click()
        new_pg = _np_info.value
        try:
            new_pg.wait_for_load_state("domcontentloaded", timeout=timeout)
        except Exception:
            pass
        assert_page_not_blocked(new_pg)
        return new_pg

    before_pages = list(pg.context.pages)
    locator.click()
    if len(pg.context.pages) > len(before_pages):
        new_pg = [p for p in pg.context.pages if p not in before_pages][-1]
        try:
            new_pg.wait_for_load_state("domcontentloaded", timeout=timeout)
        except Exception:
            pass
        assert_page_not_blocked(new_pg)
        return new_pg
    try:
        pg.wait_for_timeout(120)
    except Exception:
        pass
    if len(pg.context.pages) > len(before_pages):
        new_pg = [p for p in pg.context.pages if p not in before_pages][-1]
        try:
            new_pg.wait_for_load_state("domcontentloaded", timeout=timeout)
        except Exception:
            pass
        assert_page_not_blocked(new_pg)
        return new_pg
    return pg


def visible_first(locator):
    """
    显式从多重匹配定位器中筛选首个 is_visible() 的可见节点；
    若前 20 个候选均不可见或计数异常，回退 locator.first。
    """
    try:
        cnt = locator.count()
        for idx in range(min(cnt, 20)):
            item = locator.nth(idx)
            try:
                if item.is_visible():
                    return item
            except Exception:
                continue
    except Exception:
        pass
    return locator.first


def get_test_credentials() -> tuple:
    """从安全环境变量读取被测站点通用测试账号与密码（严禁在脚本或日志中硬编码明文密码）。"""
    return (
        os.environ.get("TARGET_TEST_USER", "").strip(),
        os.environ.get("TARGET_TEST_PASSWORD", "").strip(),
    )
'''


def is_blocked_page(
    url: str = "",
    title: str = "",
    body_text: str = "",
    dom_elements: Optional[List[Dict[str, Any]]] = None,
) -> Tuple[bool, str]:
    """静态/快照维度检测页面是否处于网关安全验证或人机验证码拦截态。"""
    url_low = (url or "").lower()
    for mk in BLOCKED_URL_MARKERS:
        if mk in url_low:
            return True, f"目标 URL 被网关安全验证接管：{url}"

    title_str = (title or "").strip()
    title_low = title_str.lower()
    for kw in BLOCKED_TITLE_KEYWORDS:
        if kw in title_low:
            return True, f"页面标题为安全验证拦截页：{title_str}"

    body_low = (body_text or "").lower()
    for kw in BLOCKED_BODY_KEYWORDS:
        if kw in body_low:
            return True, f"页面正文命中验证码拦截提示：{kw}"

    if dom_elements:
        ids = {str(e.get("id") or "").strip().lower() for e in dom_elements if e.get("id")}
        if {"refresh", "retry", "done"}.issubset(ids) and len(dom_elements) <= 10:
            return True, "实时 DOM 仅包含安全验证弹层节点（#refresh/#retry/#done）"

    return False, ""


def detect_blocked_in_output(output: str) -> Tuple[bool, str]:
    """从 pytest 执行输出或异常文本中识别是否命中网关安全验证/验证码拦截。"""
    if not output:
        return False, ""
    low = output.lower()
    for mk in BLOCKED_OUTPUT_MARKERS:
        if mk in low:
            return True, f"执行输出命中环境/验证码拦截特征：{mk}"
    if "#refresh" in low and "#retry" in low and "#done" in low:
        return True, "执行输出命中安全验证弹层节点特征（#refresh/#retry/#done）"
    return False, ""


def is_captcha_target_case(
    title: str = "",
    requirement: str = "",
    meta: Optional[Dict[str, Any]] = None,
) -> bool:
    """
    P1-5 精确白名单判断：仅识别真正以“验证网关安全拦截页/拼图接口本身”为测试对象的极少数契约用例，
    绝不因标题/步骤中提及“图形验证码”“4位验证码”而错误豁免普通登录/注册/业务用例！
    """
    if meta:
        if meta.get("captcha_contract") is True:
            return True
        if meta.get("captcha_contract") is False:
            return False
        related = str(meta.get("related_urls") or "").lower()
        if "/__ngx_captcha" in related or "__ngx_captcha" in related:
            return True

    t = (title or "").strip()
    if not t:
        return False
    if any(bw in t for bw in _NON_CAPTCHA_BUSINESS_WORDS):
        return False
    return any(p.search(t) for p in _CAPTCHA_CONTRACT_TITLE_PATTERNS)


_ANONYMOUS_CASE_TITLE_KEYWORDS: Tuple[str, ...] = (
    "登录页",
    "注册页",
    "找回密码",
    "正向登录",
    "登录与注册",
    "登录表单",
    "注册表单",
    "认证三表单",
    "新买家账号真实注册",
    "真实注册",
    "未登录",
    "匿名访问",
    "冷启动",
    "空白无cookie",
    "无验证cookie",
)

_PRECONDITION_SECTION_RE = re.compile(
    r"前置条件[:：]\s*(.+?)(?=(?:[;\n；]\s*|\s+)(?:操作步骤|测试步骤|执行步骤|步骤|预期结果|测试数据|备注|前置条件|关联\s*URL)[:：]|$)",
    re.S,
)
_PRECONDITION_NEGATED_AUTH_RE = re.compile(
    r"(?:不依赖|非|不用|不使用|无需|无须|未绑定|没有|无|清除|清空|剥离|不带|不含|不传入)\s*(?:任何\s*)?(?:(?:已登录(?:态|状态)?|需登录态|storage_state|登录态(?:上下文)?|cookie)(?:\s*[/、,，或与和]\s*)?)+",
    re.I,
)
_PRECONDITION_AUTH_EXCLUDE_RE = re.compile(
    r"(?:(?<!未)已登录(?:态|状态)?|需登录态|storage_state|登录态上下文|使用已登录|保持登录态)",
    re.I,
)
_PRECONDITION_ANON_KEYWORDS: Tuple[str, ...] = (
    "未登录态",
    "未登录",
    "空白无cookie",
    "无cookie",
    "无验证cookie",
    "匿名上下文",
    "匿名访问",
    "匿名态",
    "游客态",
    "无登录态",
    "干净会话",
    "干净上下文",
    "冷启动",
    "未绑定登录态",
)


def _extract_preconditions_text(requirement: str = "", meta: Optional[Dict[str, Any]] = None) -> str:
    """提取用例 meta 或自然语言需求中的“前置条件：...”段落文本。"""
    parts: List[str] = []
    if meta and meta.get("preconditions"):
        parts.append(str(meta.get("preconditions") or "").strip())
    if requirement:
        for m in _PRECONDITION_SECTION_RE.finditer(requirement):
            seg = (m.group(1) or "").strip()
            if seg and seg not in parts:
                parts.append(seg)
    return "\n".join(parts).strip()


def is_isolated_logout_case(title: str = "", requirement: str = "") -> bool:
    """识别会主动调用退出/注销接口销毁服务端 Session 的用例，防止其污染全局共享 storage_state。"""
    t = (title or "").strip().lower()
    req = (requirement or "").strip().lower()
    if any(k in t for k in ("安全退出", "退出登录", "会话销毁", "注销")) and "只读" not in t and "双退出入口" not in t:
        return True
    if "不污染共享 storage_state" in req or "独立隔离的登录态上下文" in req:
        return True
    return False


def is_anonymous_target_case(
    title: str = "",
    requirement: str = "",
    meta: Optional[Dict[str, Any]] = None,
) -> bool:
    """
    通用匿名上下文识别：当同一项目已绑定登录态 storage_state，但本条用例明确测试
    登录页/注册页/找回密码页/正向登录/冷启动、未登录拦截或破坏性安全退出行为时，
    自动使用干净匿名 BrowserContext，避免被站点重定向或销毁全局共享 PHPSESSID。
    """
    t = (title or "").strip()
    req = (requirement or "").strip()
    pre_text = _extract_preconditions_text(req, meta)
    if not t and not req and not meta:
        return False
    if is_isolated_logout_case(t, req):
        return True
    if meta:
        feas = str(meta.get("automation_feasibility") or "")
        if "需登录态" in feas or "storage_state" in feas.lower():
            return False

    pre_low = pre_text.lower()
    if pre_low:
        pre_cleaned = _PRECONDITION_NEGATED_AUTH_RE.sub(" ", pre_text)
        has_pre_anon = any(kw in pre_low for kw in _PRECONDITION_ANON_KEYWORDS)
        has_pre_auth = bool(_PRECONDITION_AUTH_EXCLUDE_RE.search(pre_cleaned))
        if has_pre_auth and not has_pre_anon:
            return False
        if has_pre_anon and not has_pre_auth:
            return True

    t_low = t.lower()
    if re.search(r"(?<!未)已登录", t) or ("个人中心" in t and "未登录" not in t and "匿名" not in t):
        return False

    if req:
        # 剥离“预期结果：...”等后续结果描述及否定前缀，防止“预期跳转登录页而非已登录态首页”误判
        req_head = re.split(r"(?:[;\n；]\s*|\s+)预期结果[:：]", req, maxsplit=1)[0]
        req_low = req_head.lower()
        req_cleaned = _PRECONDITION_NEGATED_AUTH_RE.sub(" ", req_head)
        if any(kw in req_low for kw in ("未登录态", "空白无cookie", "无验证cookie", "匿名上下文", "空白无 cookie")):
            if not _PRECONDITION_AUTH_EXCLUDE_RE.search(req_cleaned):
                return True

    return any(kw in t_low for kw in _ANONYMOUS_CASE_TITLE_KEYWORDS)


def is_local_base_url(base_url: str) -> bool:
    """判断项目 base_url 是否指向本地回环测试靶场（127.0.0.1 / localhost / ::1）。"""
    try:
        host = (urlparse((base_url or "").strip()).hostname or "").lower()
        return host in {"127.0.0.1", "localhost", "::1", "0.0.0.0"}
    except Exception:
        return False


def rewrite_url_to_base_origin(raw_url: str, base_url: str) -> str:
    """
    通用同源 URL 重写：当项目从公网演示站切换至本地/测试环境 base_url 时，
    在不修改原始上传文档的前提下，将用例中的异源 HTTP(S) URL 自动重写到当前 project.base_url 同源，
    完整保留 path / params / query / fragment。
    """
    raw = (raw_url or "").strip()
    base = (base_url or "").strip()
    if not raw or not base:
        return raw
    parsed_base = urlparse(base)
    if not parsed_base.scheme or not parsed_base.netloc:
        return raw
    base_origin = f"{parsed_base.scheme}://{parsed_base.netloc}"

    if raw.startswith(("http://", "https://")):
        parsed = urlparse(raw)
        if not parsed.netloc:
            return raw
        if parsed.netloc == parsed_base.netloc and parsed.scheme == parsed_base.scheme:
            return raw
        new_path = parsed.path or "/"
        return urlunparse((parsed_base.scheme, parsed_base.netloc, new_path, parsed.params, parsed.query, parsed.fragment))

    if raw.startswith("/"):
        return urljoin(base_origin + "/", raw.lstrip("/"))
    return raw


_TEXT_HTTP_URL_RE = re.compile(r"https?://[^\s'\"`，。；;）)\]>]+")


def rewrite_text_urls_to_base(text: str, base_url: str) -> str:
    """将用例自然语言文本或关联 URL 字段中的异源 HTTP(S) 链接动态重写为当前项目 base_url 同源（仅用于运行/生成上下文，不改原文）。"""
    if not text or not base_url:
        return text or ""
    parsed_base = urlparse(base_url.strip())
    if not parsed_base.scheme or not parsed_base.netloc:
        return text

    def _repl(match: re.Match) -> str:
        raw = match.group(0)
        if "<" in raw or ">" in raw:
            return raw
        return rewrite_url_to_base_origin(raw, base_url)

    return _TEXT_HTTP_URL_RE.sub(_repl, text)


def inspect_storage_state(storage_state_path: str = "", base_url: str = "") -> Dict[str, Any]:
    """
    H-02 / L-03 静态预检 storage_state.json：
    解析文件是否存在、JSON 是否合法以及持久化 Cookie 是否已过期或剩余 < 24h，
    避免把“文件存在但 Cookie 已过期”误报为“已绑定有效免登”。
    """
    raw = (storage_state_path or "").strip()
    if not raw or not Path(raw).exists():
        return {
            "exists": False,
            "valid": False,
            "status": "missing",
            "cookie_count": 0,
            "expired_cookies": [],
            "expiring_soon_cookies": [],
            "min_remaining_hours": None,
            "summary": "未绑定 storage_state.json",
        }
    try:
        data = json.loads(Path(raw).read_text(encoding="utf-8"))
    except Exception as exc:
        return {
            "exists": True,
            "valid": False,
            "status": "invalid_json",
            "cookie_count": 0,
            "expired_cookies": [],
            "expiring_soon_cookies": [],
            "min_remaining_hours": None,
            "summary": f"storage_state.json 解析失败：{exc}",
        }

    cookies = data.get("cookies") if isinstance(data, dict) else None
    if not isinstance(cookies, list) or len(cookies) == 0:
        return {
            "exists": True,
            "valid": False,
            "status": "empty",
            "cookie_count": 0,
            "expired_cookies": [],
            "expiring_soon_cookies": [],
            "min_remaining_hours": None,
            "summary": "storage_state.json 不含任何 Cookie（请重新捕获登录态）",
        }

    target_host = (urlparse((base_url or "").strip()).hostname or "").lower()
    now_ts = time.time()
    expired_cookies: List[str] = []
    expiring_soon_cookies: List[str] = []
    remaining_hours_list: List[float] = []

    for c in cookies:
        if not isinstance(c, dict):
            continue
        domain = str(c.get("domain") or "").lstrip(".").lower()
        if target_host and domain and target_host != domain and not target_host.endswith("." + domain):
            continue
        name = str(c.get("name") or "cookie")
        exp = c.get("expires")
        if isinstance(exp, (int, float)) and exp > 0:
            rem_h = round((exp - now_ts) / 3600.0, 1)
            remaining_hours_list.append(rem_h)
            if exp <= now_ts:
                expired_cookies.append(f"{name}(已过期{abs(rem_h)}h)")
            elif rem_h < 24.0:
                expiring_soon_cookies.append(f"{name}(剩余{rem_h}h)")

    min_rem = min(remaining_hours_list) if remaining_hours_list else None
    if expired_cookies:
        return {
            "exists": True,
            "valid": False,
            "status": "expired",
            "cookie_count": len(cookies),
            "expired_cookies": expired_cookies,
            "expiring_soon_cookies": expiring_soon_cookies,
            "min_remaining_hours": min_rem,
            "summary": f"会话 Cookie 已过期：{', '.join(expired_cookies[:3])}（请重新捕获登录态）",
        }
    if expiring_soon_cookies:
        return {
            "exists": True,
            "valid": True,
            "status": "expiring_soon",
            "cookie_count": len(cookies),
            "expired_cookies": [],
            "expiring_soon_cookies": expiring_soon_cookies,
            "min_remaining_hours": min_rem,
            "summary": f"登录态即将过期：{', '.join(expiring_soon_cookies[:3])}（建议及时续期）",
        }
    rem_hint = f"剩余 {min_rem}h" if min_rem is not None else "会话级 Cookie"
    return {
        "exists": True,
        "valid": True,
        "status": "valid",
        "cookie_count": len(cookies),
        "expired_cookies": [],
        "expiring_soon_cookies": [],
        "min_remaining_hours": min_rem,
        "summary": f"已绑定且有效（{len(cookies)} 个 Cookie，{rem_hint}）",
    }


def build_health_check_url(base_url: str, health_check_path: str = "") -> str:
    """将项目配置的会话校验路径与 base_url 安全拼接为完整校验 URL。"""
    base = (base_url or "").strip()
    hp = (health_check_path or "").strip()
    if not hp:
        return base
    if hp.startswith(("http://", "https://")):
        return rewrite_url_to_base_origin(hp, base)
    return urljoin(base.rstrip("/") + "/", hp.lstrip("/"))


_WRITE_HTTP_PREFIX_RE = re.compile(r"\b(?:POST|PUT|DELETE|PATCH)\s+$", re.I)
_STATIC_ASSET_EXT_RE = re.compile(
    r"\.(?:png|jpe?g|gif|svg|webp|ico|css|js|map|woff2?|ttf|eot|json|xml|pdf|zip|xlsx?|csv)(?:\?|$)",
    re.I,
)


_STEPS_SECTION_RE = re.compile(
    r"(?:操作步骤|测试步骤|执行步骤|步骤)[:：]\s*(.+?)(?=(?:[;\n；]\s*|\s+)(?:前置条件|预期结果|测试数据|备注|关联\s*URL)[:：]|$)",
    re.S,
)


def _extract_steps_text(requirement: str = "") -> str:
    """提取自然语言需求中的“步骤/操作步骤/测试步骤：...”段落文本。"""
    if not requirement:
        return ""
    parts: List[str] = []
    for m in _STEPS_SECTION_RE.finditer(requirement):
        seg = (m.group(1) or "").strip()
        if seg and seg not in parts:
            parts.append(seg)
    return "\n".join(parts).strip()


def extract_target_urls(
    base_url: str,
    related_urls: str = "",
    requirement: str = "",
    max_urls: int = 3,
) -> List[str]:
    """
    从用例的“关联 URL/接口”字段（或需求文本）提取优先供 DOM 探测的真实 GET 目标页面 URL，
    若用例中残留旧域名（与当前 base_url 异源），自动按路径同源重写至当前 base_url；
    仅在无可用目标页面时回退到 project.base_url。
    """
    base = (base_url or "").strip()
    if not base:
        return []
    parsed_base = urlparse(base)
    base_origin = f"{parsed_base.scheme}://{parsed_base.netloc}" if parsed_base.scheme and parsed_base.netloc else ""

    write_endpoints = extract_api_endpoints(base_url, related_urls=related_urls, requirement=requirement)
    write_paths = {
        (urlparse(ep).path or "/").rstrip("/").lower() or "/"
        for ep in write_endpoints
        if ep
    }

    candidates: List[str] = []
    seen = set()

    def _try_add(raw_token: str, is_post_hint: bool = False, filter_write_paths: bool = False) -> None:
        if is_post_hint:
            return
        tok = raw_token.strip().strip("`'\"()[]<>，。；;,")
        if not tok:
            return
        # 过滤模板占位符、纯注销动作、网关拦截路径、静态资源及明确用于测试 404 的不存在路径
        low = tok.lower()
        if any(x in low for x in ("<", ">", "__ngx_captcha", "/logout", "nonexistent")):
            return
        if _STATIC_ASSET_EXT_RE.search(low):
            return
        if tok.startswith(("http://", "https://")):
            full = rewrite_url_to_base_origin(tok, base)
        elif tok.startswith("/") and base_origin:
            full = urljoin(base_origin + "/", tok.lstrip("/"))
        else:
            return
        if filter_write_paths and write_paths:
            full_path = (urlparse(full).path or "/").rstrip("/").lower() or "/"
            if full_path in write_paths:
                return
        if full not in seen:
            seen.add(full)
            candidates.append(full)

    # 1. 优先解析“关联 URL/接口”列（按分号/换行/箭头分段，识别 GET / POST 前缀）
    if related_urls:
        segments = re.split(r"[;\n；]+|->", related_urls)
        for seg in segments:
            s = seg.strip()
            if not s:
                continue
            method_m = re.match(r"^(GET|POST|PUT|DELETE|PATCH)\s+(.+)$", s, re.I)
            is_post = False
            rest = s
            if method_m:
                is_post = method_m.group(1).upper() != "GET"
                rest = method_m.group(2).strip()
            # 去掉括注，如“（断言阻断）”
            rest = re.split(r"[（(\s]", rest)[0].strip()
            _try_add(rest, is_post_hint=is_post, filter_write_paths=False)

    # 2. 若未解析出有效 GET URL（含 related_urls 仅有 POST 等情况），按优先级从需求文本提取：
    #    a) 优先扫描“前置条件：...”和“步骤：...”段落（提取真实访问页面路径，过滤写接口集合）
    #    b) 仅当上述段落仍未提取出任何 URL 时，再扫描需求其余段落（避免“测试数据：”接口列表抢占 max_urls）
    def _scan_text_for_get_urls(text: str, allow_bare_route: bool = False) -> None:
        if not text or len(candidates) >= max_urls:
            return
        before_cnt = len(candidates)
        for m in re.finditer(r"https?://[^\s'\"`，。；;）)\]>]+", text):
            prefix_slice = text[max(0, m.start() - 12) : m.start()]
            if _WRITE_HTTP_PREFIX_RE.search(prefix_slice):
                continue
            _try_add(m.group(0), filter_write_paths=True)
        for m in re.finditer(
            r"(?<![a-zA-Z0-9_])(/[a-zA-Z0-9_\-/]+\.(?:html?|php|aspx?|jsp)(?:\?[^\s'\"`，。；;）)\]>]+)?)",
            text,
        ):
            prefix_slice = text[max(0, m.start() - 12) : m.start()]
            if _WRITE_HTTP_PREFIX_RE.search(prefix_slice):
                continue
            _try_add(m.group(1), filter_write_paths=True)
        if allow_bare_route and len(candidates) == before_cnt:
            for m in re.finditer(
                r"(?<![a-zA-Z0-9_:/])(/[a-zA-Z][a-zA-Z0-9_\-]*(?:/[a-zA-Z0-9_\-]+)*(?:\?[^\s'\"`，。；;）)\]>]+)?)",
                text,
            ):
                prefix_slice = text[max(0, m.start() - 12) : m.start()]
                if _WRITE_HTTP_PREFIX_RE.search(prefix_slice):
                    continue
                _try_add(m.group(1), filter_write_paths=True)

    if not candidates and requirement:
        pre_text = _extract_preconditions_text(requirement)
        steps_text = _extract_steps_text(requirement)
        if pre_text:
            _scan_text_for_get_urls(pre_text, allow_bare_route=True)
        if steps_text and len(candidates) < max_urls:
            _scan_text_for_get_urls(steps_text, allow_bare_route=True)
        if not candidates:
            _scan_text_for_get_urls(requirement, allow_bare_route=False)

    if candidates:
        return candidates[:max_urls]
    return [base]


def extract_api_endpoints(
    base_url: str,
    related_urls: str = "",
    requirement: str = "",
) -> List[str]:
    """
    独立提取用例声明的写接口端点（POST/PUT/DELETE/PATCH），
    供脚本生成层显式区分“仅用于 expect_response 监听或页面点击触发，严禁 page.goto()”。
    """
    base = (base_url or "").strip()
    parsed_base = urlparse(base) if base else None
    base_origin = (
        f"{parsed_base.scheme}://{parsed_base.netloc}"
        if parsed_base and parsed_base.scheme and parsed_base.netloc
        else ""
    )

    endpoints: List[str] = []
    seen = set()

    def _add_ep(raw_token: str) -> None:
        tok = raw_token.strip().strip("`'\"()[]<>，。；;,")
        if not tok or "<" in tok or ">" in tok:
            return
        if tok.startswith(("http://", "https://")):
            full = rewrite_url_to_base_origin(tok, base) if base_origin else tok
        elif tok.startswith("/"):
            full = urljoin(base_origin + "/", tok.lstrip("/")) if base_origin else tok
        else:
            return
        if full not in seen:
            seen.add(full)
            endpoints.append(full)

    if related_urls:
        segments = re.split(r"[;\n；]+|->", related_urls)
        for seg in segments:
            s = seg.strip()
            if not s:
                continue
            m = re.match(r"^(POST|PUT|DELETE|PATCH)\s+(.+)$", s, re.I)
            if m:
                rest = re.split(r"[（(\s]", m.group(2).strip())[0].strip()
                _add_ep(rest)

    if requirement:
        for m in re.finditer(
            r"\b(?:POST|PUT|DELETE|PATCH)\s+([^\s'\"`，。；;）)\]>]+)",
            requirement,
            re.I,
        ):
            _add_ep(m.group(1))

    return endpoints


def probe_preflight_session(
    base_url: str,
    health_check_path: str = "",
    storage_state_path: str = "",
    timeout_sec: int = 20,
    viewport_width: int = 1280,
    viewport_height: int = 720,
    sample_urls: Optional[List[str]] = None,
    screenshot_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """
    P0-4 / P1-7 升级版批跑前置健康与会话门禁探测：
    1. 优先按序采样探测本批用例关联 GET URL（去重，最多 3 个）；若未提供则兜底使用项目 health_check_path / base_url；
    2. 任意采样页命中网关安全验证拦截或受保护入口跳登录页时，立即保存拦截页截图证据（若提供 screenshot_path）并返回精确 probed_url 与 final_url。
    """
    fallback_url = build_health_check_url(base_url, health_check_path)
    probe_targets: List[str] = []
    for u in (sample_urls or []):
        u_clean = (u or "").strip()
        if u_clean and u_clean not in probe_targets:
            probe_targets.append(u_clean)
    if not probe_targets:
        probe_targets = [fallback_url]
    elif fallback_url and fallback_url not in probe_targets and len(probe_targets) < 3 and (health_check_path or "").strip():
        probe_targets.append(fallback_url)
    probe_targets = probe_targets[:3]

    state_info = inspect_storage_state(storage_state_path, base_url)
    has_state = bool(state_info["exists"])
    state_diag_suffix = f"（静态预检：{state_info['summary']}）" if state_info["status"] in ("expired", "empty", "invalid_json") else ""
    ctx_kwargs: Dict[str, Any] = {
        "viewport": {"width": viewport_width, "height": viewport_height},
        "ignore_https_errors": True,
    }
    if has_state:
        ctx_kwargs["storage_state"] = storage_state_path

    hp_low = (health_check_path or "").strip().lower()
    saved_shot = ""
    last_target = probe_targets[0]
    last_final = probe_targets[0]
    last_title = ""
    last_status = 0

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(
                headless=True,
                args=["--proxy-bypass-list=localhost;127.0.0.1;<-loopback>"],
            )
            try:
                context = browser.new_context(**ctx_kwargs)
                page = context.new_page()
                page.set_default_timeout(min(max(8, timeout_sec), 25) * 1000)

                def _capture_shot() -> str:
                    if not screenshot_path:
                        return ""
                    try:
                        screenshot_path.parent.mkdir(parents=True, exist_ok=True)
                        page.screenshot(path=str(screenshot_path), full_page=True)
                        return str(screenshot_path)
                    except Exception:
                        return ""

                for target_url in probe_targets:
                    last_target = target_url
                    resp = page.goto(target_url, wait_until="domcontentloaded")
                    page.wait_for_timeout(400)
                    final_url = page.url or target_url
                    title = page.title() or ""
                    last_final, last_title = final_url, title
                    status_code = resp.status if resp else 0
                    last_status = status_code
                    try:
                        body_text = (page.locator("body").inner_text(timeout=2000) or "")[:1000]
                    except Exception:
                        body_text = ""

                    has_captcha_controls = False
                    try:
                        has_captcha_controls = (
                            page.locator("#refresh").count() > 0
                            and page.locator("#retry").count() > 0
                            and page.locator("#done").count() > 0
                        )
                    except Exception:
                        pass

                    blocked, reason = is_blocked_page(url=final_url, title=title, body_text=body_text)
                    if not blocked and has_captcha_controls:
                        blocked = True
                        reason = f"探测页 {target_url} 呈现安全验证弹层控件（#refresh/#retry/#done）"

                    if blocked:
                        saved_shot = _capture_shot()
                        context.close()
                        return {
                            "ok": False,
                            "blocked": True,
                            "env_unreachable": False,
                            "target_url": target_url,
                            "probed_url": target_url,
                            "probed_urls": probe_targets,
                            "final_url": final_url,
                            "title": title,
                            "status_code": status_code,
                            "has_storage_state": has_state,
                            "storage_state_info": state_info,
                            "screenshot_path": saved_shot,
                            "reason": f"{reason}{state_diag_suffix}。请前往【项目管理】点击“捕获登录态”完成一次人工过检或上传有效 storage_state.json 后再执行。",
                        }

                    target_low = target_url.lower()
                    target_path = urlparse(target_url).path.lower()
                    hp_path = urlparse(fallback_url).path.lower() if hp_low else ""
                    _protected_route_markers = (
                        "/user",
                        "/account",
                        "/profile",
                        "/member",
                        "/dashboard",
                        "/settings",
                        "/cart",
                        "/checkout",
                        "/order",
                        "/buy",
                        "/admin",
                        "/console",
                        "/workspace",
                    )
                    _auth_page_re = re.compile(
                        r"/(?:(?:user|account|member|auth|passport|admin)/)?(?:login(?:info)?|sign[-_]?in|auth)(?:\.html?)?(?:\?|$)",
                        re.I,
                    )
                    target_is_auth_page = bool(_auth_page_re.search(target_url)) or any(
                        kw in target_path for kw in ("login", "signin", "sign-in", "register", "signup", "forgot")
                    )
                    is_protected_probe = (not target_is_auth_page) and (
                        (
                            bool(hp_low)
                            and "login" not in hp_low
                            and "signin" not in hp_low
                            and (target_url == fallback_url or (hp_path and target_path == hp_path))
                        )
                        or any(mk in target_path for mk in _protected_route_markers)
                    )
                    redirected_to_login = bool(_auth_page_re.search(final_url)) or bool(
                        re.search(r"[?&](?:next|redirect|return_?url|back|from)=", final_url, re.I)
                        and re.search(r"(?:login|signin|sign-in|auth)", final_url, re.I)
                    )
                    if is_protected_probe and redirected_to_login:
                        saved_shot = _capture_shot()
                        context.close()
                        return {
                            "ok": False,
                            "blocked": True,
                            "env_unreachable": False,
                            "target_url": target_url,
                            "probed_url": target_url,
                            "probed_urls": probe_targets,
                            "final_url": final_url,
                            "title": title,
                            "status_code": status_code,
                            "has_storage_state": has_state,
                            "storage_state_info": state_info,
                            "screenshot_path": saved_shot,
                            "reason": f"探测页 {target_url} 被重定向至登录页 {final_url}，说明当前未绑定登录态或登录态已过期{state_diag_suffix}。请重新捕获/上传 storage_state.json。",
                        }

                    if status_code >= 500:
                        saved_shot = _capture_shot()
                        context.close()
                        return {
                            "ok": False,
                            "blocked": False,
                            "env_unreachable": True,
                            "target_url": target_url,
                            "probed_url": target_url,
                            "probed_urls": probe_targets,
                            "final_url": final_url,
                            "title": title,
                            "status_code": status_code,
                            "has_storage_state": has_state,
                            "screenshot_path": saved_shot,
                            "reason": f"探测页 {target_url} 返回服务端错误 HTTP {status_code}（{final_url}）",
                        }

                context.close()
            finally:
                browser.close()
    except Exception as exc:
        return {
            "ok": False,
            "blocked": False,
            "env_unreachable": True,
            "target_url": last_target,
            "probed_url": last_target,
            "probed_urls": probe_targets,
            "final_url": last_final,
            "title": "",
            "has_storage_state": has_state,
            "screenshot_path": "",
            "reason": f"批跑前环境探活失败（目标不可达或超时）：{exc}",
        }

    return {
        "ok": True,
        "blocked": False,
        "env_unreachable": False,
        "target_url": last_target,
        "probed_url": last_target,
        "probed_urls": probe_targets,
        "final_url": last_final,
        "title": last_title,
        "status_code": last_status,
        "has_storage_state": has_state,
        "storage_state_info": state_info,
        "screenshot_path": "",
        "reason": f"前置会话与页面身份门禁校验通过（已探测 {len(probe_targets)} 个目标入口；{state_info['summary']}）",
    }
