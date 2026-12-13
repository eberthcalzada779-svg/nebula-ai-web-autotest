"""AI 双产出脚本生成（PROMPT-GEN-01）与最近 10 版脚本快照版本管理服务。"""

import json
import re
import time
from pathlib import Path
from typing import Dict, Any, List, Optional, Callable, Tuple
from urllib.parse import urlparse
from sqlalchemy.orm import Session

from ..models import Project, TestCase, ScriptVersion
from .dom_extractor import probe_urls_dom
from .locator_manager import match_project_locators
from .llm_provider import get_active_llm_provider
from .ast_guard import validate_script_ast
from . import page_guard
from .page_guard import extract_target_urls, is_anonymous_target_case, is_captcha_target_case, rewrite_text_urls_to_base


class ScriptValidationError(ValueError):
    """AI 生成脚本未通过 AST 安全白名单或 Playwright Python API 静态防呆校验。"""


_PROMPT_GEN_CORE_RULES = """你是精通 Python + Playwright(sync_api) + pytest + allure-pytest 的高级测试开发工程师。
严格遵循以下规范生成高质量可执行脚本（严禁输出 JSON 之外的任何闲聊文字）：
1. 【定位复用、隐藏副本与行为元数据感知】：
   - 优先复用输入的 `user_locators_priority` 与用例自带的 `key_locators` / `assertion_design` / `test_data`，再结合 `realtime_dom_elements` 实时校验兜底；严禁生成绝对 XPath 与硬编码 time.sleep。
   - 若元素在 `realtime_dom_elements` 中标注 `"visible": false`、`"has_hidden_ahead": true` / `"multi_match_has_hidden": true`，或标注 `"dup_total" > 1` / `"visible_count" > 1`，说明存在隐藏副本或多重匹配节点（即使全部副本均可见也必然触发 Playwright strict mode violation！）：务必使用 `from test_helpers import visible_first`（`visible_first(locator)`）或限定父容器后用 `locator.first` 进行交互和 `to_be_visible()` 断言，严禁裸调 `expect(locator).to_be_visible()` 或对含隐藏首节点的集合直接 `.first.click()`！
   - 若元素标注 `"expand_by": "click"`，务必用 `.click()` 展开该下拉/折叠触发器（而非 `.hover()`）；若带有 `"reveal_trigger_hint"`，务必先操作其指明的父级触发器使隐藏节点显形后再交互；若标注 `"in_iframe": true`，请用 `page.frame_locator(...)` 操作其内部控件。
   - 若页面存在多组同类名容器（如多组规格/属性选择区），必须先锁定各自外层分组容器作用域（如 `.nth(i)` 或 `:has-text(...)`），严禁直接用 `.first` 跨组查找次级选项！
   - **禁止把业务/商品 ID 硬编码拼成列表行 DOM 主键**：动态列表或表格行的 DOM `id` 通常由后端行记录主键（而非商品 ID 或业务编号）组成，严禁臆造类似 `tr#data-list-99` / `#item-99` 这种将业务 ID 拼入行 `id` 的固定选择器！必须使用属性前缀选择器（如 `tr[id^="data-list-"]`、`[id^="row-"]`）结合商品标题或关键字过滤定位目标行。
   - **动态弹出级联选择器标签无关定位、`.locator("visible=true")` 过滤 & `readonly` 遮挡点击**：对非单一标签选项（如规格项、省市区/日期等动态弹层选项），严禁死猜 `li:visible:has-text(...)` 单一标签名，也**禁止套用 `^\\s*...\\s*$` 严格锚定正则**（元素内含图标/换行会导致匹配超时），应使用 `.locator("a, li, span, div, button, option").filter(has_text="文本")`；**在调用 `.first` 或 `.last` 取值前，必须先串接 `.locator("visible=true")` 过滤隐藏节点**（如 `candidates.locator("visible=true").last` 或 `.first`），严禁对未过滤可见性的 `.filter(...)` 直接 `.last`！若多级联动（如直辖市省/市同名为“北京市”）在点开下一列后出现多个同文本可见项，须点新展开的后续列节点（`candidates.locator("visible=true").last` 或限定于后序下拉容器），避免重复点击第一列。对 `readonly` 选择框如遇覆盖层阻挡优先用 `.click(force=True)` 或点击其外层包装容器展开。
2. 【同源访问、预认证登录态、新标签页、重定向警示与多步回退一致性】：
   - 脚本签名固定为 `def test_xxx(page: Page, target_base_url: str):`，若用例指定了 `target_urls`，请直接 `page.goto(...)` 访问该目标页；严禁硬编码与 `target_base_url` 不同的外部旧域名；若示例商品 ID 在当前站点可能不存在，优先动态定位真实商品链接；每步操作用 `with allure.step("..."):` 包裹。
   - **URL 正则尾斜杠避坑**：编写 `expect(page).to_have_url(re.compile(...))` 时，严禁无依据地在路径末尾硬加 `/`（如 `r"/buy/"` 会错杀真实路径 `/buy.html`），应保留精确路径或写 `r"/buy(?:\\.html|/)?"` / `r"/buy"`。
   - **预认证登录态铁律（`session_preauthenticated`）**：当 `session_preauthenticated == True` 时，浏览器已通过 `storage_state` 预注入了有效登录态！**严禁在脚本开头无条件 `page.goto('/login.html')` 或强行填写登录表单**（已登录态访问登录页会被重定向导致登录表单不存在）！应直接访问目标业务页；仅当页面实际跳转登录页或出现登录表单时再兜底登录！
   - 若输入包含 `redirect_warnings`，说明直接访问该受保护 URL 会触发 302 重定向回退，**严禁无视前置直接 `page.goto(...)` 该页**，务必按业务入口完成登录/造数等前置操作后再进入！
   - 若输入包含 `api_endpoints_no_goto`，其中的路径为 `POST/PUT/DELETE/PATCH` 接口端点，**严禁对它们调用 `page.goto(...)`**，仅可用于明确接口契约用例的 `expect_response` 监听验证。
   - 多步页面跳转与 `page.go_back()` 回退链校验时，严禁混用直接 `goto` 与 `go_back()` 导致历史栈错位，必须按真实点击链逐步推进并对每步目标页 URL 对齐校验。
   - 【强制新标签页跟随 & 防局部作用域覆盖】：平台内置 `from test_helpers import click_and_follow`（独立导出时自动内联）。凡点击可能打开新标签页的链接/商品卡/热搜词/筛选条件/导航入口（或 DOM 标注 `"target": "_blank"`），务必使用 `page = click_and_follow(page, link)` 接管新页面后再继续断言 URL 与页面内容，严禁盲目 `link.click()` 后在旧 `page` 上死等新页 URL！**若在嵌套辅助函数内调用 `click_and_follow`，必须把 `page` 作为参数传入并 `return` 新页面**（如 `def _go(p: Page) -> Page: return click_and_follow(p, ...)`，外层 `page = _go(page)`），严禁在无 `page` 参数的子函数内直接对 `page` 赋值（否则触发 Python `UnboundLocalError`）！
   - 严禁写 `try: from test_helpers import ... except ImportError:` 包裹导入（静态 Lint 直接拦截），请直接顶层 `from test_helpers import ...`！
3. 【有状态用例真实业务 Setup + try/finally Teardown 自闭环（禁瞎猜 POST 接口）】：
   - 凡涉及购物车、收货地址、收藏、订单、个人资料等有状态模块，严禁假设前序用例留下的页面状态，且**严禁凭空捏造 `page.request.post(...)` 去提交未证实的业务表单**！前置造数与核心提交一律走真实页面 UI 操作流程。
   - 若前置要求“空态”（如空购物车）：访问页面后如发现历史残留记录，须先通过页面真实删除操作清空，再断言空态；
   - 若前置要求“已有商品/地址/记录”：必须先在本用例前置步骤中通过真实业务页面创建所需数据，再执行核心操作与断言；
   - 若新增或修改了业务数据的用例，必须在 `try ... finally` 中执行真实业务清理还原；`finally` 清理阶段每步操作超时须控制在 `<= 5000ms`（如 `timeout=5000`），循环清理最多不超过 `10` 次（`for _ in range(10):`），防止清理死循环触发看门狗超时。
   - **禁止写操作点击后未等落盘即 `page.goto()` 抢跳**：点击「加入购物车」「删除」「取消」「保存」等异步写按钮后，**严禁在请求尚未发完落盘时立刻调用 `page.goto(...)` 跳转或立刻断言列表项已消失**（`page.goto` 会直接中止尚未完成的 XHR/Fetch 写请求导致购物车仍为空或删后仍存在）！须先等待页面角标变化、确认弹窗消失或 `page.wait_for_load_state("networkidle")`（或短促 `page.wait_for_timeout(800)` 兜底异步写完成）后，再跳转核验或断言持久化状态。
   - **多规格商品前置加购/购买必先选齐各组规格**：当前置步骤通过存在多组规格选项的商品页执行「加入购物车」或「立即购买」时，**必须先在每组规格容器中依次点击一个可选规格后，再点击加购或立即购买按钮**，避免未选规格被页内拦截导致停留在详情页。
4. 【Playwright Python 同步 API、Ajax 异步竞态与契约红线】：
   - **严格忠实原用例契约（红线）**：若原用例明确写明校验 URL 路径或参数（如 `to_have_url`），严禁擅自删除或放宽 URL 断言！
   - **严禁滥用 `with page.expect_response(...)` 猜测接口 URL**：严格区分“接口契约专项用例”与“前置建数 / UI 交互状态校验用例”！**严禁在登录、前置加购建数、勾选复选框、去结算跳转、删除清理等前置或普通 UI 操作步骤中滥用 `with page.expect_response(...)` 猜测接口 URL**（极易因接口路径偏差或同步导航触发 15~20s 超时）！仅当用例明确要求校验某具体后端接口的响应 JSON 字段或请求体载荷时，才在该核心交互步骤挂载 `expect_response`；其余 UI 交互一律使用 Playwright 自动重试的 DOM/URL 状态断言（如 `expect(locator).to_be_visible()` / `expect(rows).to_have_count(...)` / `expect(page).to_have_url(...)`）。
   - **Ajax 异步等待规范**：筛选、排序、分页、空搜索等 Ajax 局部刷新交互后，严禁仅用 `wait_for_load_state("domcontentloaded")` 或 `wait_for_function("() => true")` 抢跑！须使用 Playwright 自动重试断言（如 `expect(locator).to_contain_text(...)` / `to_be_visible()` / `to_have_count(...)`）等待列表或空态容器实际更新（若用例明确指定接口契约再按需挂载 `expect_response`）。
   - **列表计数与多级级联接口监听规则**：统计列表项数量时须定位卡片/行级容器（而非内部易重复的 `<a>` 链接，防止计数翻倍）。多级联动/多属性选择（如规格、省市区）时，**前序层级点击触发的是前置联动请求或无终级请求，只有选齐最后一级必选属性才会触发终级详情/规格接口**；若用例明确需校验终级接口，严禁在点击第一级属性时提前挂载终级 `expect_response`，必须逐级点击并等待前序状态完成后，仅在最后一级点击时挂载终级 `expect_response`。
   - **瞬态 Toast 禁用纯 `body` 文本断言**：对于加购/保存/提交等数秒内自动消失的瞬态气泡 Toast 提示，**严禁写 `expect(page.locator("body")).to_contain_text("...成功")` 等脆弱文本断言**！必须改为验证**页面持久化状态变更**（如购物车角标数字变化、列表新增、数据落盘），若用例明确给出提交接口路径可结合 `expect_response` 校验响应成功。
   - **统计数字父容器读取与零值省略兼容**：读取统计卡片或角标数值时，若定位到的元素自身仅包含文字标签不含数字，**必须通过 `locator("..")` 取其父级容器或同级数字元素文本**提取数值，严禁直接对纯文字标签断言数字非空；同时兼容零值时角标隐藏或仅显示文本不含数字的场景。
   - `expect(...)` 仅允许传入 `Page` 或 `Locator`（严禁 `expect(context)`、`expect(response)`、`expect(...).to_have_status(...)`）；校验 HTTP 状态码用原生 `assert resp.status == 200`（表单提交或搜索跳转遇到 `HTTP 302` 属正常行为，允许 `resp.status in (200, 302)` 并校验最终落页 URL 与结果列表）。
   - 严禁使用不存在的 `page.wait_for_response(...)`、`page.expect_navigation(...)`、`with page.expect_response` 内仅调 `page.request.*`（会死锁！），或混写 `CSS, text=` 逗号选择器（请改用 `.or_(page.get_by_text(...))` 或 `:has-text(...)`）。若 `expect_response` 后即将页面跳转，务必在跳转完成前先读取 `resp.json()` / `resp.text()`。
   - **美化复选框/单选框优先点击外层 `<label>` 触发联动 JS**：对于被前端 UI 框架隐藏或样式层遮挡的 `<input type="checkbox">` / `<input type="radio">`，**优先点击包裹它的可见 `<label>` 或直接父容器（如 `cb.locator("..").click()`）**以真实触发前端点击与价格/全选联动 JS；仅当无可用父 `<label>` 时才用 `.check(force=True)`，并在勾选后断言复选框或联动金额/文本已生效。普通遮挡按钮用 `.click(force=True)`。
   - 校验异步 POST 请求体载荷时，须同时兼容 `multipart/form-data`（`name="field"`）与 `application/x-www-form-urlencoded`（`field=val`）。
   - **禁对 `readonly` 控件调用 `.checkValidity()`**：测试前端表单校验拦截时，切勿对 `<input readonly>` 调用 `.checkValidity()`（规范恒返 `True`）！一律真实点击提交按钮并断言“未发生成功跳转 / 未发出非法成功 POST / 出现校验提示或阻断”。
   - 涉及破坏性安全退出（`/logout.html`）或匿名重登的用例在独立匿名上下文中运行，务必先通过登录页登录获取独立会话再测退出；若 `test_credentials_env` 已启用，严禁硬编码或猜测密码，务必通过 `from test_helpers import get_test_credentials` 调用 `test_user, test_pwd = get_test_credentials()` 安全获取测试账号密码。
5. 【严防假阳性弱断言与安全模块规范】：
   - 严禁生成 `expect(page).to_have_title(re.compile(r'.+'))`、`to_have_url(re.compile(r'.*'))`、`assert 1 == 1` 等恒真弱断言！须校验真实业务标题、目标路径或核心业务元素。
   - 严禁改写输入 `module_name`，`@allure.feature(...)` 必须与输入 `module_name` 一致。
   - 严禁导入 os/sys/subprocess/open/eval/requests/httpx 等危险模块；允许导入 pytest、allure、re、json、math、time、datetime、urllib.parse、base64、uuid、string、playwright.sync_api、test_helpers。"""

PROMPT_GEN_SYSTEM = _PROMPT_GEN_CORE_RULES + """
返回 JSON 结构：
{
  "structured_case": {
    "title": "简明用例标题",
    "module_name": "功能模块名（保持输入值）",
    "preconditions": "前置条件",
    "steps": [{"step": 1, "action": "操作步骤", "expected": "预期结果"}],
    "expected_result": "最终预期结果总结"
  },
  "script_code": "完整的单文件 pytest+Playwright Python 脚本代码"
}"""

PROMPT_GEN_SCRIPT_ONLY_SYSTEM = _PROMPT_GEN_CORE_RULES + """
当前用例已具备完整结构化步骤，无需重复输出 structured_case，仅返回如下精简 JSON：
{
  "script_code": "完整的单文件 pytest+Playwright Python 脚本代码"
}"""


_HTTP_WRITE_METHOD_RE = re.compile(r"\b(?:POST|PUT|DELETE|PATCH)\s+/", re.I)

_STATEFUL_WRITE_KEYWORDS: Tuple[str, ...] = (
    "加入购物车",
    "加购",
    "购物车",
    "收货地址",
    "新增",
    "添加",
    "修改",
    "编辑",
    "更新",
    "删除",
    "移除",
    "清空",
    "提交下单",
    "下单",
    "结算",
    "订单确认",
    "取消",
    "收藏",
    "取消收藏",
    "关注",
    "取消关注",
    "点赞",
    "评论",
    "评价",
    "发布",
    "退货",
    "退款",
    "确认收货",
    "核销",
    "绑定",
    "解绑",
    "安全退出",
    "退出登录",
    "会话销毁",
    "注销",
    "真实注册",
    "新买家账号",
    "crud",
    "生命周期",
    "持久化",
    "零残留",
    "货到付款",
    "现金支付",
    "合并勾选",
    "多商品",
    "规格加入",
    "限购",
    "库存",
)

_REQ_WRITE_ACTION_KEYWORDS: Tuple[str, ...] = (
    "加入购物车",
    "加购",
    "新增",
    "添加",
    "创建",
    "保存",
    "提交",
    "修改",
    "编辑",
    "更新",
    "删除",
    "移除",
    "清空",
    "提交下单",
    "下单",
    "结算",
    "取消订单",
    "收藏",
    "取消收藏",
    "关注",
    "取消关注",
    "点赞",
    "评论",
    "评价",
    "发布",
    "退货",
    "退款",
    "确认收货",
    "核销",
    "绑定",
    "解绑",
    "安全退出",
    "退出登录",
    "会话销毁",
    "注销",
    "真实注册",
    "新买家账号",
    "crud",
    "try...finally",
    "try/finally",
    "清理",
    "造数",
    "合并勾选",
    "货到付款",
    "现金支付",
    "前置加购",
    "前置商品",
    "前置地址",
    "前置订单",
)

_READONLY_OVERRIDE_KEYWORDS: Tuple[str, ...] = (
    "只读可达性",
    "只读验证",
    "静态路由",
    "404",
    "空值提交",
    "前端校验拦截",
    "前端拦截校验",
    "零 post",
    "未登录",
    "冷启动",
    "无验证cookie",
)


def is_stateful_write_case(title: str, requirement: str = "", meta: Optional[Dict[str, Any]] = None) -> bool:
    """
    第 79 项决策 & G-02 并发安全加固：通用读写智能分离分类器。
    - 同步扫描 title、requirement（含前置条件/步骤/清理说明）与 related_urls 中的通用写动作词及通用 HTTP 写方法正则；
    - 降权 _READONLY_OVERRIDE_KEYWORDS：仅当 requirement 与 related_urls 均无写动作/写 HTTP 方法时才允许判为只读，彻底消除并发踩踏。
    """
    t = (title or "").strip().lower()
    meta_dict = meta or {}
    req_parts = [
        str(requirement or "").strip(),
        str(meta_dict.get("preconditions") or "").strip(),
        str(meta_dict.get("data_cleanup") or "").strip(),
    ]
    req_all_raw = " ".join(p for p in req_parts if p)
    req_all_low = req_all_raw.lower()
    related_raw = str(meta_dict.get("related_urls") or "").strip()
    related_low = related_raw.lower()

    req_clean = re.sub(
        r"数据清理(?:与影响)?[：:]\s*(?:无|暂无|无需清理|只读|不涉及|无残留)[^\n。；;]*",
        " ",
        req_all_low,
    )
    req_clean = re.sub(
        r"(?:无需|不必|不要|不|未|无)\s*(?:清理|修改|变更|删除|移除|新增|添加|更新|提交|下单|结算|造数|收藏|关注|点赞|评论|评价|发布|退货|退款|核销|绑定|解绑|保存|创建)",
        " ",
        req_clean,
    )

    # 明确声明“安全退出/会话销毁”必定入串行写队列
    if any(k in t for k in ("安全退出", "退出登录", "会话销毁", "注销")):
        return True

    has_http_write = bool(_HTTP_WRITE_METHOD_RE.search(req_all_raw) or _HTTP_WRITE_METHOD_RE.search(related_raw))
    has_req_write = any(wk in req_clean for wk in _REQ_WRITE_ACTION_KEYWORDS)

    # 仅当 requirement 与 related_urls 均无写特征时，只读关键字才允许覆盖为只读并发
    if any(k in t for k in _READONLY_OVERRIDE_KEYWORDS) and not any(
        k in t for k in ("真实新增", "真实提交", "真实下单", "真实施", "crud", "删改", "增改删")
    ):
        if not has_http_write and not has_req_write:
            return False

    if has_http_write or has_req_write:
        return True

    combined_title_url = f"{t} {related_low}"
    if any(kw in combined_title_url for kw in _STATEFUL_WRITE_KEYWORDS):
        return True
    return False


def _extract_fallback_test_account(
    db: Session,
    project_id: int,
    exclude_case_id: Optional[int] = None,
) -> Optional[Dict[str, str]]:
    """D3 选项 2 兜底：项目未配置通用测试账号时，自动扫描同项目其余用例 test_data / natural_requirement 提取正向测试凭据。"""
    rows = (
        db.query(TestCase)
        .filter(TestCase.project_id == project_id)
        .order_by(TestCase.id.asc())
        .all()
    )
    candidates: List[Tuple[int, str, str, str]] = []
    pair_labeled_re = re.compile(
        r"(?:账号|用户名|账户|username|user|account)\s*[：:=]\s*([A-Za-z0-9_@.-]{3,40})"
        r"[^\n]{0,36}?(?:密码|口令|password|pwd)\s*[：:=]\s*([^\s，,;；。'\"）)\]]{4,40})",
        re.I,
    )
    pair_slash_re = re.compile(
        r"(?:账号|用户|登录|测试数据|凭据|account|user|login)[^/\n]{0,25}?"
        r"\b([A-Za-z][A-Za-z0-9_.-]{2,31})\s*/\s*([A-Za-z0-9_!@#$%^&*.-]{4,32})\b",
        re.I,
    )

    for tc in rows:
        if exclude_case_id is not None and tc.id == exclude_case_id:
            continue
        t_low = (tc.title or "").lower()
        if any(bad in t_low for bad in ("错误密码", "错误账号", "无效", "不存在", "空密码", "空账号", "失败", "锁定", "异常")):
            continue
        meta: Dict[str, Any] = {}
        if tc.ai_recommend_json:
            try:
                parsed = json.loads(tc.ai_recommend_json or "{}")
                if isinstance(parsed, dict):
                    meta = parsed
            except Exception:
                meta = {}
        texts = [
            str(meta.get("test_data") or ""),
            str(tc.natural_requirement or ""),
            str(tc.preconditions or ""),
        ]
        score = 10 if any(pos in t_low for pos in ("正向", "成功", "正常登录", "登录")) else 1
        for txt in texts:
            if not txt:
                continue
            m = pair_labeled_re.search(txt) or pair_slash_re.search(txt)
            if not m:
                continue
            u, p = m.group(1).strip(), m.group(2).strip()
            if any(x in u.lower() or x in p.lower() for x in (".html", "http", "<", ">", "{", "}")):
                continue
            if u.lower() in {"get", "post", "put", "delete", "patch", "http", "https"}:
                continue
            candidates.append((score, u, p, tc.title or ""))
            break

    if not candidates:
        return None
    candidates.sort(key=lambda x: -x[0])
    _, best_u, best_p, best_title = candidates[0]
    return {"username": best_u, "password": best_p, "source_case_title": best_title[:50]}


def compact_locators_for_prompt(locators: List[Dict[str, Any]], max_items: int = 30) -> List[Dict[str, Any]]:
    """第 80 项决策：高精度上下文蒸馏——保留高相关 Top N 定位器并剔除冗余元数据与空值，大幅节约 Token 并减少无关页噪音。"""
    out: List[Dict[str, Any]] = []
    for item in (locators or [])[: max(1, max_items)]:
        entry: Dict[str, Any] = {}
        if item.get("page_name"):
            entry["page"] = str(item["page_name"])[:40]
        if item.get("page_url_pattern"):
            entry["url"] = str(item["page_url_pattern"])[:60]
        if item.get("element_name"):
            entry["name"] = str(item["element_name"])[:50]
        if item.get("locator_type"):
            entry["type"] = str(item["locator_type"])
        if item.get("locator_value"):
            entry["value"] = str(item["locator_value"])
        desc = str(item.get("description") or "").strip()
        if desc:
            entry["desc"] = desc[:60]
        if entry.get("value"):
            out.append(entry)
    return out


def compact_dom_for_prompt(
    elements: List[Dict[str, Any]],
    max_items: int = 45,
    ctx_text: str = "",
) -> List[Dict[str, Any]]:
    """第 80 项决策 & V3.9：实时 DOM 剔空蒸馏——移除空字符串字段，保留多节点重复/隐藏/触发展开元数据，并对有效交互容器合理加权。"""
    if not elements:
        return []
    ctx_low = (ctx_text or "").lower()

    def _score(el: Dict[str, Any], idx: int) -> tuple:
        score = 0
        if el.get("visible", True):
            score += 30
        if el.get("in_iframe"):
            score += 20
        if el.get("target") == "_blank":
            score += 12
        if el.get("testid") or el.get("id") or el.get("name"):
            score += 10
        if el.get("expand_by"):
            score += 8
        if el.get("reveal_trigger_hint"):
            score += 6
        if str(el.get("tag") or "").lower() in ("button", "input", "select", "textarea", "a", "summary") or str(
            el.get("role") or ""
        ).lower() in ("button", "textbox", "tab", "option", "menuitem", "switch", "checkbox"):
            score += 6
        txt = str(el.get("text") or "").strip().lower()
        href = str(el.get("href") or "").strip().lower()
        if ctx_low and txt and len(txt) >= 2 and txt in ctx_low:
            score += 45
        if ctx_low and href and len(href) >= 4 and href in ctx_low:
            score += 35
        return (-score, idx)

    ranked = sorted(enumerate(elements), key=lambda pair: _score(pair[1], pair[0]))
    out: List[Dict[str, Any]] = []
    for _, el in ranked[: max(1, max_items)]:
        compact: Dict[str, Any] = {"tag": el.get("tag", "")}
        for k in ("testid", "id", "name", "type", "placeholder", "aria_label", "role", "text", "href", "target", "suggested_locator"):
            v = el.get(k)
            if v is not None and str(v).strip():
                compact[k] = str(v).strip()
        if el.get("visible") is False:
            compact["visible"] = False
        if el.get("in_iframe"):
            compact["in_iframe"] = True
            if el.get("frame_url"):
                compact["frame_url"] = str(el["frame_url"])[-60:]
        if el.get("expand_by"):
            compact["expand_by"] = str(el["expand_by"]).strip()
        if el.get("reveal_trigger_hint"):
            hint = el["reveal_trigger_hint"]
            if isinstance(hint, dict):
                compact_hint = {
                    hk: str(hv).strip()[:80]
                    for hk, hv in hint.items()
                    if hk in ("text", "suggested_locator", "event") and hv is not None and str(hv).strip()
                }
                if compact_hint:
                    compact["reveal_trigger_hint"] = compact_hint
            elif str(hint).strip():
                compact["reveal_trigger_hint"] = str(hint).strip()[:120]
        dup_total = el.get("dup_total")
        if dup_total is not None:
            try:
                if int(dup_total) > 1:
                    compact["dup_total"] = int(dup_total)
            except (TypeError, ValueError):
                pass
        vis_cnt = el.get("visible_count")
        has_hidden_ahead = bool(el.get("has_hidden_ahead"))
        multi_has_hidden = bool(el.get("multi_match_has_hidden"))
        if vis_cnt is not None:
            try:
                if int(vis_cnt) > 1 or has_hidden_ahead or multi_has_hidden:
                    compact["visible_count"] = int(vis_cnt)
            except (TypeError, ValueError):
                pass
        if has_hidden_ahead:
            compact["has_hidden_ahead"] = True
        if multi_has_hidden:
            compact["multi_match_has_hidden"] = True
        if el.get("dup_visible_index") is not None and (has_hidden_ahead or multi_has_hidden):
            try:
                compact["dup_visible_index"] = int(el["dup_visible_index"])
            except (TypeError, ValueError):
                pass
        out.append(compact)
    return out


def save_script_version(
    db: Session,
    test_case: TestCase,
    script_code: str,
    change_source: str,
    change_note: str = "",
) -> ScriptVersion:
    """第 28 项决策：保存脚本版本快照并自动裁剪仅保留最近 10 版。"""
    latest = (
        db.query(ScriptVersion)
        .filter(ScriptVersion.test_case_id == test_case.id)
        .order_by(ScriptVersion.version_no.desc())
        .first()
    )
    next_ver = (latest.version_no + 1) if latest else 1
    ver = ScriptVersion(
        test_case_id=test_case.id,
        version_no=next_ver,
        change_source=change_source,
        change_note=change_note,
        script_code=script_code,
    )
    db.add(ver)
    db.flush()

    # 仅保留最近 10 版快照
    all_vers = (
        db.query(ScriptVersion)
        .filter(ScriptVersion.test_case_id == test_case.id)
        .order_by(ScriptVersion.version_no.desc())
        .all()
    )
    for old_v in all_vers[10:]:
        db.delete(old_v)
    return ver


def generate_case_and_script(
    db: Session,
    project: Project,
    requirement: str,
    title: str = "",
    module_name: str = "核心功能",
    extra_urls: Optional[List[str]] = None,
    dom_elements: Optional[List[Dict[str, Any]]] = None,
    existing_case: Optional[TestCase] = None,
    log_cb: Optional[Callable[[str], None]] = None,
    dom_cache: Optional[Dict[Any, Dict[str, Any]]] = None,
    dom_cache_lock: Optional[Any] = None,
    db_lock: Optional[Any] = None,
) -> Dict[str, Any]:
    """
    执行完整“多视图 DOM 提取（支持批次级缓存复用与 302 重定向负缓存剥离）+ 用户自定义定位元素蒸馏优先融合 + AI 驱动生成 + AST 白名单校验 + 10版快照保存”。
    若传入 existing_case（如先上传的无脚本测试用例点击一键执行），则直接为该用例生成脚本并入库（已有完整步骤时免复述 structured_case 以节约高价输出 Token）。
    """
    start_ts = time.perf_counter()

    case_meta: Dict[str, Any] = {}
    if existing_case and existing_case.ai_recommend_json:
        try:
            case_meta = json.loads(existing_case.ai_recommend_json or "{}")
        except Exception:
            case_meta = {}

    effective_title = title or (existing_case.title if existing_case else "")
    effective_module = module_name or (existing_case.module_name if existing_case else "核心功能")
    allow_captcha_target = is_captcha_target_case(effective_title, requirement, case_meta)
    use_anonymous_ctx = allow_captcha_target or is_anonymous_target_case(effective_title, requirement, case_meta)
    is_stateful_write = is_stateful_write_case(effective_title, requirement, case_meta)

    # P0-3：优先从用例的“关联 URL/接口”列提取真实目标页面 URL，首页仅作兜底
    inferred_urls = extract_target_urls(
        base_url=project.base_url,
        related_urls=str(case_meta.get("related_urls") or ""),
        requirement=requirement,
    )
    probe_urls: List[str] = []
    for u in ([u for u in (extra_urls or []) if u and u.strip()] + inferred_urls):
        if u not in probe_urls:
            probe_urls.append(u)
    if not probe_urls:
        probe_urls = [project.base_url]

    # 按当前用例目标页 URL / 模块 / 标题相关性优先匹配项目自定义定位元素（有状态写用例额外保留 Top 8~10 通用前置锚点）
    loc_budget = 38 if is_stateful_write else 30
    try:
        user_locators = match_project_locators(
            db,
            project.id,
            target_urls=probe_urls,
            module_name=effective_module,
            title=effective_title,
            requirement=requirement,
            max_items=loc_budget,
            is_stateful_write=is_stateful_write,
        )
    except TypeError:
        user_locators = match_project_locators(
            db,
            project.id,
            target_urls=probe_urls,
            module_name=effective_module,
            title=effective_title,
            requirement=requirement,
            max_items=loc_budget,
        )

    dom_meta: Dict[str, Any] = {
        "element_count": 0,
        "compression_ratio_percent": 0.0,
        "is_blocked": False,
        "blocked_reason": "",
        "cache_hits": 0,
        "redirect_warnings": [],
    }
    redirect_warnings: List[str] = []

    def _add_redirect_warning(req_url: str, target_url: str) -> None:
        warn = (
            f"直接访问 {req_url} 发生 302/路径重定向至 {target_url or '(其他页面)'}（前置条件或登录态未满足时不可直访该页），"
            f"已剥离跳转后的干扰 DOM 并写入负缓存；严禁直接 page.goto('{req_url}') 后在错位页面查找元素，务必从入口页完成前置操作后再进入。"
        )
        if warn not in redirect_warnings:
            redirect_warnings.append(warn)

    if dom_elements is None:
        try:
            merged_elements: List[Dict[str, Any]] = []
            missing_urls: List[str] = []
            cache_hits = 0
            any_blocked = False
            blocked_reasons: List[str] = []
            ratios: List[float] = []

            if dom_cache is not None:
                for u in probe_urls:
                    ckey = (u, use_anonymous_ctx)
                    cached = None
                    if dom_cache_lock:
                        with dom_cache_lock:
                            cached = dom_cache.get(ckey)
                    else:
                        cached = dom_cache.get(ckey)
                    if cached is not None:
                        cache_hits += 1
                        if cached.get("is_blocked") and not allow_captcha_target:
                            any_blocked = True
                            if cached.get("blocked_reason"):
                                blocked_reasons.append(str(cached["blocked_reason"]))
                        elif cached.get("redirected"):
                            _add_redirect_warning(u, str(cached.get("redirect_target") or ""))
                        else:
                            merged_elements.extend(cached.get("elements") or [])
                            ratios.append(float(cached.get("compression_ratio_percent") or 0.0))
                    else:
                        missing_urls.append(u)
            else:
                missing_urls = list(probe_urls)

            if missing_urls:
                if log_cb:
                    log_cb(f"[DOM感知] 正在探测目标页面实时结构：{', '.join(missing_urls)}（缓存命中 {cache_hits} 页）")
                fresh_meta = probe_urls_dom(
                    urls=missing_urls,
                    timeout_sec=project.timeout_sec,
                    viewport_width=project.viewport_width,
                    viewport_height=project.viewport_height,
                    storage_state_path="" if use_anonymous_ctx else (project.storage_state_path or ""),
                    scan_mall_modals=("/mall" in project.base_url),
                )
                if fresh_meta.get("is_blocked") and not allow_captcha_target:
                    any_blocked = True
                    if fresh_meta.get("blocked_reason"):
                        blocked_reasons.append(str(fresh_meta["blocked_reason"]))
                else:
                    pages_info = fresh_meta.get("pages") or []
                    all_fresh_els = fresh_meta.get("elements") or []
                    if not pages_info:
                        merged_elements.extend([e for e in all_fresh_els if not e.get("redirected")])
                        ratios.append(float(fresh_meta.get("compression_ratio_percent") or 0.0))
                    else:
                        has_req_url_tag = any(bool(e.get("requested_url")) for e in all_fresh_els)
                        has_valid_page = False
                        for idx_u, u in enumerate(missing_urls):
                            p_info = next((p for p in pages_info if p.get("requested_url") == u), None)
                            if p_info is None and idx_u < len(pages_info):
                                p_info = pages_info[idx_u]
                            p_info = p_info or {}
                            p_title = str(p_info.get("title") or "")
                            p_blocked = bool(p_info.get("is_blocked"))
                            p_final = str(p_info.get("final_url") or p_info.get("url") or u)
                            if "redirected" in p_info:
                                p_redirected = bool(p_info.get("redirected"))
                            else:
                                p_redirected = (urlparse(u).path or "/") != (urlparse(p_final).path or "/")
                            p_target = str(p_info.get("redirect_target") or p_final)

                            if p_blocked and not allow_captcha_target:
                                continue

                            if p_redirected:
                                _add_redirect_warning(u, p_target)
                                if log_cb:
                                    log_cb(f"[DOM重定向剥离] {u} 发生路径重定向至 {p_target}，已剥离跳转后 DOM 并写入负缓存")
                                if dom_cache is not None:
                                    neg_entry = {
                                        "elements": [],
                                        "redirected": True,
                                        "redirect_target": p_target,
                                        "is_blocked": False,
                                        "blocked_reason": "",
                                        "compression_ratio_percent": 0.0,
                                    }
                                    if dom_cache_lock:
                                        with dom_cache_lock:
                                            dom_cache[(u, use_anonymous_ctx)] = neg_entry
                                    else:
                                        dom_cache[(u, use_anonymous_ctx)] = neg_entry
                                continue

                            has_valid_page = True
                            if has_req_url_tag:
                                u_els = [
                                    e for e in all_fresh_els
                                    if e.get("requested_url") == u and not e.get("redirected")
                                ]
                            elif len(missing_urls) == 1:
                                u_els = [e for e in all_fresh_els if not e.get("redirected")]
                            else:
                                u_els = [
                                    e for e in all_fresh_els
                                    if not e.get("redirected")
                                    and (
                                        (p_title and e.get("view_name") == p_title)
                                        or e.get("view_name") == u
                                        or e.get("in_iframe")
                                    )
                                ]
                            merged_elements.extend(u_els)

                            if dom_cache is not None:
                                pos_entry = {
                                    "elements": u_els,
                                    "compression_ratio_percent": fresh_meta.get("compression_ratio_percent", 0.0),
                                    "redirected": False,
                                    "redirect_target": "",
                                    "is_blocked": False,
                                    "blocked_reason": "",
                                }
                                if dom_cache_lock:
                                    with dom_cache_lock:
                                        dom_cache[(u, use_anonymous_ctx)] = pos_entry
                                else:
                                    dom_cache[(u, use_anonymous_ctx)] = pos_entry
                        if has_valid_page:
                            ratios.append(float(fresh_meta.get("compression_ratio_percent") or 0.0))
            elif log_cb:
                log_cb(f"[DOM缓存命中] 全部 {cache_hits} 个目标页复用批次实时 DOM 快照（0 浏览器冷启）")

            if any_blocked and not merged_elements and not redirect_warnings and not allow_captcha_target:
                dom_elements = []
                dom_meta["is_blocked"] = True
                dom_meta["blocked_reason"] = "; ".join(blocked_reasons[:2])
                if log_cb:
                    log_cb(
                        f"[DOM感知拦截提醒] 目标页命中安全验证拦截（{dom_meta['blocked_reason']}），已丢弃验证码页 DOM 以防污染脚本生成"
                    )
            else:
                dom_elements = merged_elements
                dom_meta["element_count"] = len(dom_elements)
                dom_meta["compression_ratio_percent"] = round(sum(ratios) / len(ratios), 2) if ratios else 0.0
                dom_meta["cache_hits"] = cache_hits
                dom_meta["redirect_warnings"] = list(redirect_warnings)
                if log_cb:
                    log_cb(
                        f"[DOM感知] 提取完成：目标页 {len(probe_urls)} 个（缓存命中 {cache_hits}），有效节点 {dom_meta['element_count']} 个，匹配精选定位 {len(user_locators)} 条"
                    )
        except Exception as exc:
            dom_elements = []
            if log_cb:
                log_cb(f"[DOM感知提醒] 实时页面探测异常（{exc}），将主要依赖用户自定义定位元素库与用例定位说明生成脚本")

    provider, llm_cfg = get_active_llm_provider(db)
    # 通用同源重写：仅在生成上下文中将用例残留的旧域名替换为当前 project.base_url，100% 保持原文档与数据库原文只读
    rewritten_requirement = rewrite_text_urls_to_base(requirement, project.base_url)
    rewritten_related_urls = rewrite_text_urls_to_base(str(case_meta.get("related_urls") or ""), project.base_url)
    rewritten_test_data = rewrite_text_urls_to_base(str(case_meta.get("test_data") or ""), project.base_url)
    rewritten_assertion = rewrite_text_urls_to_base(str(case_meta.get("assertion_design") or ""), project.base_url)

    # 提取 POST/PUT/DELETE/PATCH 端点（仅用于接口监听，严禁 page.goto）
    extract_api_fn = getattr(page_guard, "extract_api_endpoints", None)
    if callable(extract_api_fn):
        api_endpoints = extract_api_fn(
            base_url=project.base_url,
            related_urls=rewritten_related_urls,
            requirement=rewritten_requirement,
        )
    else:
        api_endpoints = []
        for seg in re.split(r"[;\n；]+|->", rewritten_related_urls or ""):
            m_api = re.match(r"^\s*(POST|PUT|DELETE|PATCH)\s+([^\s（(]+)", seg, re.I)
            if m_api:
                ep = m_api.group(2).strip()
                if ep and ep not in api_endpoints:
                    api_endpoints.append(ep)

    ctx_for_rank = f"{effective_module} {effective_title} {rewritten_requirement} {case_meta.get('key_locators', '')}"
    compact_locs = compact_locators_for_prompt(user_locators, max_items=loc_budget)
    compact_dom = compact_dom_for_prompt(dom_elements or [], max_items=45, ctx_text=ctx_for_rank)

    # 导入用例已具备完整结构化步骤时，自动启用仅输出 script_code 的精简输出模式以节约 ~35% 高价输出 Token
    has_existing_steps = False
    if existing_case and existing_case.structured_steps_json:
        try:
            parsed_steps = json.loads(existing_case.structured_steps_json)
            has_existing_steps = isinstance(parsed_steps, list) and len(parsed_steps) > 0
        except Exception:
            has_existing_steps = False
    active_sys_prompt = PROMPT_GEN_SCRIPT_ONLY_SYSTEM if has_existing_steps else PROMPT_GEN_SYSTEM

    compact_case_meta = {
        k: v
        for k, v in {
            "case_code": case_meta.get("case_code", ""),
            "case_type": case_meta.get("case_type", ""),
            "priority": case_meta.get("priority", ""),
            "related_urls": rewritten_related_urls,
            "test_data": rewritten_test_data,
            "key_locators": case_meta.get("key_locators", ""),
            "assertion_design": rewritten_assertion,
            "is_captcha_target": True if allow_captcha_target else None,
        }.items()
        if v not in ("", None)
    }

    has_storage_state = bool(
        getattr(project, "storage_state_path", "") and Path(project.storage_state_path).exists()
    )
    session_preauthenticated = bool(has_storage_state and not use_anonymous_ctx)

    prompt_payload: Dict[str, Any] = {
        "target_base_url": project.base_url,
        "target_urls": probe_urls,
        "session_preauthenticated": session_preauthenticated,
        "module_name": effective_module,
        "title": effective_title,
        "requirement": rewritten_requirement,
        "case_metadata": compact_case_meta,
        "user_locators_priority": compact_locs,
        "realtime_dom_elements": compact_dom,
    }
    if api_endpoints:
        prompt_payload["api_endpoints_no_goto"] = api_endpoints
    if redirect_warnings:
        prompt_payload["redirect_warnings"] = redirect_warnings

    # D3 凭据安全供给（选项 1 环境变量 + 选项 2 同项目 test_data 兜底，严禁明文密码入 Prompt/脚本/日志）
    needs_login_hint = use_anonymous_ctx or any(
        k in f"{effective_title} {rewritten_requirement}".lower()
        for k in ("登录", "退出", "重登", "注销", "login", "logout", "signin")
    )
    if needs_login_hint:
        proj_user = str(getattr(project, "test_account_user", "") or "").strip()
        proj_pwd = str(getattr(project, "test_account_password", "") or "").strip()
        if proj_user and proj_pwd:
            prompt_payload["test_credentials_env"] = {
                "configured": True,
                "env_vars": ["TARGET_TEST_USER", "TARGET_TEST_PASSWORD"],
                "usage": (
                    "项目已配置通用测试账号与密码并注入执行期环境变量；严禁硬编码或猜测明文凭据！"
                    "请通过 `from test_helpers import get_test_credentials` 调用 `test_user, test_pwd = get_test_credentials()` "
                    "（内部安全读取 `os.environ.get('TARGET_TEST_USER')` 与 `os.environ.get('TARGET_TEST_PASSWORD')`）。"
                ),
            }
        else:
            fallback_acc = _extract_fallback_test_account(
                db, project.id, exclude_case_id=existing_case.id if existing_case else None
            )
            if fallback_acc:
                prompt_payload["fallback_test_account_hint"] = {
                    "username": fallback_acc["username"],
                    "password": fallback_acc["password"],
                    "source": f"同项目用例《{fallback_acc['source_case_title']}》",
                    "note": "项目未配置通用账号；请优先使用当前用例自身 test_data，若未写明可参考此同项目正向测试账号。",
                }

    user_prompt = json.dumps(prompt_payload, ensure_ascii=False, separators=(",", ":"))

    gen_context = {
        "requirement": rewritten_requirement,
        "title": effective_title,
        "module_name": effective_module,
        "base_url": project.base_url,
        "target_urls": probe_urls,
        "dom_elements": dom_elements or [],
        "user_locators": user_locators,
    }

    gen_res = provider.chat_json(
        system_prompt=active_sys_prompt,
        user_prompt=user_prompt,
        task_kind="generate_script",
        context=gen_context,
        log_cb=log_cb,
    )

    script_code = str(gen_res.get("script_code") or "").strip()
    ast_check = validate_script_ast(script_code, strict_playwright_lint=True, allow_captcha_target=allow_captcha_target)

    # P0-5：若首次生成未通过 AST 安全白名单或 Playwright API 静态 Lint，自动反馈错误给 LLM 重试 1 次
    if not ast_check["safe"] and gen_res.get("mode") != "mock_offline":
        if log_cb:
            log_cb(f"[生成质量自纠] 首次生成未通过 AST/Playwright Lint（{'; '.join(ast_check['errors'])}），正在反馈错误自动重试 1 次...")
        retry_payload = {
            "target_base_url": project.base_url,
            "module_name": effective_module,
            "title": effective_title,
            "previous_invalid_script": script_code,
            "lint_errors_must_fix": ast_check["errors"],
            "fix_instruction": "请严格修复 lint_errors_must_fix 列出的所有错误（禁混合 CSS/text= 选择器、禁 expect_navigation/wait_for_response/expect(Response)/恒真标题正则、禁 expect_response 内仅调 page.request 死锁、禁 try/except ImportError 包裹 test_helpers），并重新输出完整合法 JSON。",
        }
        gen_res = provider.chat_json(
            system_prompt=active_sys_prompt,
            user_prompt=json.dumps(retry_payload, ensure_ascii=False, separators=(",", ":")),
            task_kind="generate_script",
            context=gen_context,
            log_cb=log_cb,
        )
        script_code = str(gen_res.get("script_code") or "").strip()
        ast_check = validate_script_ast(script_code, strict_playwright_lint=True, allow_captcha_target=allow_captcha_target)

    if not ast_check["safe"]:
        raise ScriptValidationError(f"生成的脚本未通过 AST 安全与 Playwright API 校验：{'; '.join(ast_check['errors'])}")

    sc = gen_res.get("structured_case") or {}
    duration = round(time.perf_counter() - start_ts, 2)

    def _persist_case() -> TestCase:
        if existing_case:
            case_obj = existing_case
            case_obj.llm_config_id = llm_cfg.id if llm_cfg else None
            case_obj.dom_snapshot_json = json.dumps((dom_elements or [])[:80], ensure_ascii=False)
            case_obj.script_code = script_code
            case_obj.script_stale = False
            case_obj.gen_duration_sec = duration
            if not case_obj.structured_steps_json or case_obj.structured_steps_json == "[]":
                case_obj.structured_steps_json = json.dumps(sc.get("steps", []), ensure_ascii=False)
            db.flush()
            save_script_version(db, case_obj, script_code, "ai_generate", f"AI 自动补全生成（耗时 {duration}s）")
        else:
            kept_module = effective_module if (effective_module and effective_module not in {"核心功能", "未分类"}) else (sc.get("module_name") or effective_module or "核心功能")
            case_obj = TestCase(
                project_id=project.id,
                llm_config_id=llm_cfg.id if llm_cfg else None,
                module_name=kept_module,
                title=sc.get("title") or title or requirement[:36],
                preconditions=sc.get("preconditions") or "",
                natural_requirement=requirement,
                dom_snapshot_json=json.dumps((dom_elements or [])[:80], ensure_ascii=False),
                structured_steps_json=json.dumps(sc.get("steps", []), ensure_ascii=False),
                expected_result=sc.get("expected_result") or "",
                script_code=script_code,
                script_stale=False,
                gen_duration_sec=duration,
                source_type="ai_generated",
            )
            db.add(case_obj)
            db.flush()
            save_script_version(db, case_obj, script_code, "ai_generate", f"AI 双产出初次生成（耗时 {duration}s）")

        db.commit()
        db.refresh(case_obj)
        return case_obj

    if db_lock:
        with db_lock:
            case_obj = _persist_case()
    else:
        case_obj = _persist_case()

    return {
        "case": case_obj,
        "ast_check": ast_check,
        "dom_meta": dom_meta,
        "used_user_locators": len(user_locators),
        "mode": gen_res.get("mode", "mock_offline"),
        "fallback_notice": gen_res.get("fallback_notice", ""),
    }
