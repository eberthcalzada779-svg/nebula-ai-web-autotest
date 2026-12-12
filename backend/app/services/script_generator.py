"""AI 双产出脚本生成（PROMPT-GEN-01）与最近 10 版脚本快照版本管理服务。"""

import json
import time
from typing import Dict, Any, List, Optional, Callable
from sqlalchemy.orm import Session

from ..models import Project, TestCase, ScriptVersion
from .dom_extractor import probe_urls_dom
from .locator_manager import match_project_locators
from .llm_provider import get_active_llm_provider
from .ast_guard import validate_script_ast
from .page_guard import extract_target_urls, is_anonymous_target_case, is_captcha_target_case, rewrite_text_urls_to_base


class ScriptValidationError(ValueError):
    """AI 生成脚本未通过 AST 安全白名单或 Playwright Python API 静态防呆校验。"""


PROMPT_GEN_SYSTEM = """你是精通 Python + Playwright(sync_api) + pytest + allure-pytest 的高级测试开发工程师。
严格遵循以下规范生成双产出 JSON（严禁输出 Markdown 外的闲聊文字）：
1. 优先复用输入的 `user_locators_priority` 与用例自带的 `key_locators` / `assertion_design` / `test_data`，再结合 `realtime_dom_elements` 实时校验兜底；严禁生成绝对 XPath 与硬编码 time.sleep。
2. 脚本签名固定为 `def test_xxx(page: Page, target_base_url: str):`，若用例指定了具体目标页面 `target_urls`，请直接 `page.goto(...)` 访问该页面（而非死盯首页）；严禁硬编码与 `target_base_url` 不同的外部旧域名，所有页面与接口请求必须严格基于 `target_base_url` 同源拼接；若用例示例中的具体商品 ID（如 `/goods-294.html`）在当前站点可能不存在或无对应商品，请优先从首页/搜索页或 `realtime_dom_elements` 动态定位并点击真实存在的商品链接，切勿硬编码不存在的商品 ID；并用 `with allure.step("..."):` 包裹每一步操作。
3. 【Playwright Python 同步 API 与高频避坑白名单】：
   - `expect(...)` 仅允许传入 `Page` 或 `Locator`（严禁 `expect(context)`、`expect(response)`、`expect(...).to_have_status(...)`）；校验 HTTP 响应状态码必须用原生 `assert resp.status == 200`（或 `404`）。
   - 同步 API 不存在 `page.wait_for_response(...)`，严禁使用已废弃的 `page.expect_navigation(...)`！等待异步响应请用 `with page.expect_response(lambda r: "..." in r.url) as resp_info:`；等待页面跳转请直接点击后用 `expect(page).to_have_url(...)` 或 `page.wait_for_url(...)`。
   - 【严防 Strict mode 冲突与隐藏元素误命中】：必须优先使用 `user_locators_priority` 中已限定作用域的精准定位器（如 `form.form-validation-username input[name="accounts"]`）；若定位器可能匹配多节点或含隐藏/折叠菜单副本，务必加 `:visible` 或 `.first`（如 `page.locator('a[href$="/search/cid/1.html"]:visible').first`），下拉/分类菜单先 `hover()` 展开再点击。
   - 【自定义控件与新标签页】：若复选框/单选框被 UI 框架样式层（如 `am-ucheck-icons`）覆盖导致拦截点击，请使用 `.check(force=True)` 或点击其关联 `label`；若点击链接可能打开新标签页（`target="_blank"`），先判断 `link.get_attribute("target") == "_blank"` 时用 `with page.context.expect_page() as np_info:` 接管新页面再断言！
   - 【接口契约与真实跳转】：接口契约 / POST JSON 类用例直接使用 `page.request.post(...)` / `page.request.get(...)` 校验 JSON 响应字段，不必强凑 UI 表单；若正向注册/登录成功后站点自动重定向至 `/user/index.html`，应断言最终跳转目标而非死卡原表单 URL；涉及安全退出/会话销毁（`/logout.html`）的用例在独立匿名上下文中运行，务必先通过登录页用测试账号登录获取独立会话，再点击退出并验证访问受保护页面跳转登录页。
4. 【严防假阳性弱断言】：
   - 严禁生成 `expect(page).to_have_title(re.compile(r'.+'))` 这类恒真断言！
   - 除明确测试安全验证/验证码拦截页的用例外，必须在访问目标页后校验目标页面身份（URL 不含 `/__ngx_captcha/`，且断言目标页具体业务标题或核心业务元素可见），绝不可仅凭 `status == 200` 或无报错就放行通过。
5. 【模块与安全模块规范】：
   - 严禁改写输入的 `module_name`，`@allure.feature(...)` 必须与输入 `module_name` 保持一致。
   - 严禁导入 os/sys/subprocess/open/eval/requests/httpx 等危险模块；允许导入 pytest、allure、re、json、math、time、datetime、urllib.parse、base64、uuid、string、playwright.sync_api。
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
) -> Dict[str, Any]:
    """
    执行完整“多视图 DOM 提取 + 用户自定义定位元素优先融合 + AI 双产出生成 + AST 白名单校验 + 10版快照保存”。
    若传入 existing_case（如先上传的无脚本测试用例点击一键执行），则直接为该用例生成脚本并入库。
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

    # 按当前用例目标页 URL / 模块 / 标题相关性优先匹配项目自定义定位元素（不按字母序硬截断丢弃目标页元素）
    user_locators = match_project_locators(
        db,
        project.id,
        target_urls=probe_urls,
        module_name=effective_module,
        title=effective_title,
        requirement=requirement,
        max_items=100,
    )

    dom_meta: Dict[str, Any] = {"element_count": 0, "compression_ratio_percent": 0.0, "is_blocked": False, "blocked_reason": ""}
    if dom_elements is None:
        try:
            if log_cb:
                log_cb(f"[DOM感知] 正在探测目标页面实时结构：{', '.join(probe_urls)}")
            dom_meta = probe_urls_dom(
                urls=probe_urls,
                timeout_sec=project.timeout_sec,
                viewport_width=project.viewport_width,
                viewport_height=project.viewport_height,
                storage_state_path="" if use_anonymous_ctx else (project.storage_state_path or ""),
                scan_mall_modals=("/mall" in project.base_url),
            )
            if dom_meta.get("is_blocked") and not allow_captcha_target:
                dom_elements = []
                if log_cb:
                    log_cb(
                        f"[DOM感知拦截提醒] 目标页命中安全验证拦截（{dom_meta.get('blocked_reason')}），已丢弃验证码页 DOM 以防污染脚本生成；请先在项目管理页配置有效 storage_state"
                    )
            else:
                dom_elements = dom_meta["elements"]
                if log_cb:
                    log_cb(
                        f"[DOM感知] 提取完成：目标页 {len(probe_urls)} 个，有效交互节点 {dom_meta['element_count']} 个，DOM 压缩率 {dom_meta['compression_ratio_percent']}%，匹配用户自定义定位 {len(user_locators)} 条"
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

    prompt_payload: Dict[str, Any] = {
        "target_base_url": project.base_url,
        "target_urls": probe_urls,
        "module_name": effective_module,
        "title": effective_title,
        "requirement": rewritten_requirement,
        "case_metadata": {
            "case_code": case_meta.get("case_code", ""),
            "case_type": case_meta.get("case_type", ""),
            "design_method": case_meta.get("design_method", ""),
            "priority": case_meta.get("priority", ""),
            "related_urls": rewritten_related_urls,
            "test_data": rewritten_test_data,
            "key_locators": case_meta.get("key_locators", ""),
            "assertion_design": rewritten_assertion,
            "is_captcha_target": allow_captcha_target,
        },
        "user_locators_priority": user_locators[:100],
        "realtime_dom_elements": (dom_elements or [])[:100],
    }
    user_prompt = json.dumps(prompt_payload, ensure_ascii=False)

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
        system_prompt=PROMPT_GEN_SYSTEM,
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
            **prompt_payload,
            "previous_invalid_script": script_code,
            "lint_errors_must_fix": ast_check["errors"],
            "fix_instruction": "请严格修复 lint_errors_must_fix 列出的所有错误，严禁使用 wait_for_response / expect(Response) / expect(context) / 恒真标题正则，并重新输出完整合法 JSON。",
        }
        gen_res = provider.chat_json(
            system_prompt=PROMPT_GEN_SYSTEM,
            user_prompt=json.dumps(retry_payload, ensure_ascii=False),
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

    return {
        "case": case_obj,
        "ast_check": ast_check,
        "dom_meta": dom_meta,
        "used_user_locators": len(user_locators),
        "mode": gen_res.get("mode", "mock_offline"),
        "fallback_notice": gen_res.get("fallback_notice", ""),
    }
