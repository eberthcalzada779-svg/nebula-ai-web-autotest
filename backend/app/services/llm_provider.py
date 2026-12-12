"""大模型接入策略模式（BaseLLMProvider）+ 串行限流与 429 指数退避重试 + 离线智能兜底引擎。"""

import json
import re
import threading
import time
from abc import ABC, abstractmethod
from typing import Dict, Any, List, Optional, Callable

import httpx
from sqlalchemy.orm import Session

from ..models import LLMConfig
from ..core_utils import get_setting_float, get_setting_int, get_setting_bool
from .page_guard import is_blocked_page, detect_blocked_in_output

# 全局串行并发锁与上次调用时间戳（第 33 项防 429 限流核心）
_LLM_SERIAL_LOCK = threading.Lock()
_LAST_LLM_CALL_TS = 0.0


class BaseLLMProvider(ABC):
    """大模型统一策略接口。"""

    @abstractmethod
    def chat_json(
        self,
        system_prompt: str,
        user_prompt: str,
        task_kind: str,
        context: Optional[Dict[str, Any]] = None,
        log_cb: Optional[Callable[[str], None]] = None,
    ) -> Dict[str, Any]:
        """发起结构化 JSON 推理请求。"""


class OfflineSmartProvider(BaseLLMProvider):
    """内置高拟真离线演示兜底引擎（支持演示商城全部场景生成、用例分析、V1->V2 自愈与五维归因）。"""

    def chat_json(
        self,
        system_prompt: str,
        user_prompt: str,
        task_kind: str,
        context: Optional[Dict[str, Any]] = None,
        log_cb: Optional[Callable[[str], None]] = None,
    ) -> Dict[str, Any]:
        ctx = context or {}
        if log_cb:
            log_cb(f"[离线智能引擎] 正在执行本地推理任务：{task_kind}")
        if task_kind == "analyze_cases":
            return self._offline_analyze_cases(ctx)
        if task_kind == "generate_script":
            return self._offline_generate_script(ctx)
        if task_kind == "self_heal":
            return self._offline_self_heal(ctx)
        if task_kind == "diagnose_failure":
            return self._offline_diagnose(ctx)
        return {"ok": True, "mode": "mock_offline"}

    def _offline_analyze_cases(self, ctx: Dict[str, Any]) -> Dict[str, Any]:
        rows: List[Dict[str, Any]] = ctx.get("cases", [])
        analyzed = []
        modules_summary: Dict[str, int] = {}
        recommended_ids: List[int] = []

        core_keywords = ["登录", "注册", "购物车", "下单", "结算", "支付", "优惠券", "搜索"]
        for item in rows:
            title = str(item.get("title") or "")
            steps = str(item.get("steps") or "")
            expected = str(item.get("expected_result") or "")
            module = str(item.get("module_name") or "").strip()

            if not module or module == "未分类":
                if any(k in title + steps for k in ["登录", "注册", "密码"]):
                    module = "用户认证模块"
                elif any(k in title + steps for k in ["购物车", "加购", "数量"]):
                    module = "购物车模块"
                elif any(k in title + steps for k in ["优惠券", "下单", "结算", "支付"]):
                    module = "结算与支付模块"
                elif any(k in title + steps for k in ["订单", "物流", "收货"]):
                    module = "订单与物流模块"
                elif any(k in title + steps for k in ["地址"]):
                    module = "收货地址模块"
                elif any(k in title + steps for k in ["评价", "评论", "详情", "搜索"]):
                    module = "商品浏览与评价模块"
                else:
                    module = "通用功能模块"

            modules_summary[module] = modules_summary.get(module, 0) + 1

            warnings = []
            if len(steps.strip()) < 6:
                warnings.append("操作步骤描述过短，建议补充具体点击与输入数据")
            if len(expected.strip()) < 4:
                warnings.append("预期结果过于模糊，建议明确页面可见文本或金额断言值")

            is_core = any(k in title + steps for k in core_keywords)
            priority = "P0" if any(k in title + steps for k in ["登录", "结算", "下单", "支付", "优惠券"]) else ("P1" if is_core else "P2")
            recommend_run = priority in ("P0", "P1")
            if recommend_run:
                recommended_ids.append(item["temp_index"])

            analyzed.append(
                {
                    "temp_index": item["temp_index"],
                    "module_name": module,
                    "priority": priority,
                    "recommend_run": recommend_run,
                    "recommend_reason": (
                        "核心主链路高风险业务，建议优先冒烟回归"
                        if priority == "P0"
                        else ("高频基础业务场景，建议纳入常规回归" if priority == "P1" else "辅助扩展场景，可按需手动勾选")
                    ),
                    "quality_warnings": warnings,
                }
            )

        return {
            "mode": "mock_offline",
            "summary": f"已完成 {len(rows)} 条上传测试用例智能体检（离线规则引擎），覆盖 {len(modules_summary)} 个功能模块，建议优先执行 {len(recommended_ids)} 条核心用例。",
            "recommended_strategy": "建议先勾选 AI 推荐的 P0/P1 核心主链路快速验证，再按需执行全量或指定功能模块回归。",
            "modules_summary": modules_summary,
            "items": analyzed,
        }

    def _offline_generate_script(self, ctx: Dict[str, Any]) -> Dict[str, Any]:
        req = str(ctx.get("requirement") or "")
        title = str(ctx.get("title") or req[:36] or "AI自动生成的Web端测试用例")
        module_name = str(ctx.get("module_name") or "核心功能")
        base_url = str(ctx.get("base_url") or "http://127.0.0.1:8000/mall")
        dom_elements: List[Dict[str, Any]] = ctx.get("dom_elements") or []
        user_locators: List[Dict[str, Any]] = ctx.get("user_locators") or []

        # 判断当前实时页面 DOM 是否处于 V2 版本（检测 v2- 前缀 testid）
        dom_testids = {e.get("testid", "") for e in dom_elements if e.get("testid")}
        is_v2_dom = any(t.startswith("v2-") for t in dom_testids)

        def pick_tid(el_keyword: str, v1_tid: str, v2_tid: str) -> str:
            # 1. 优先复用用户定位元素库
            for loc in user_locators:
                if el_keyword in str(loc.get("element_name", "")) and loc.get("locator_type") == "testid":
                    val = str(loc.get("locator_value", "")).strip()
                    if val and (not dom_testids or val in dom_testids):
                        return val
            # 2. 实时 DOM 兜底
            if is_v2_dom and v2_tid in dom_testids:
                return v2_tid
            return v1_tid

        login_entry = pick_tid("登录入口", "nav-login-btn", "v2-signin-entry")
        login_user = pick_tid("用户名", "login-username", "v2-account-input")
        login_pass = pick_tid("密码", "login-password", "v2-secret-input")
        login_btn = pick_tid("登录按钮", "login-submit-btn", "v2-signin-go")
        search_inp = pick_tid("搜索框", "search-input", "v2-search-field")
        search_btn = pick_tid("搜索按钮", "search-btn", "v2-do-search")
        add_cart_1 = pick_tid("加入购物车", "add-cart-1", "v2-quick-buy-1")
        nav_cart = pick_tid("购物车", "nav-cart-btn", "v2-bag-trigger")
        apply_coupon = pick_tid("应用优惠券", "apply-coupon-btn", "v2-coupon-verify-btn")
        checkout_btn = pick_tid("结算下单", "checkout-submit-btn", "v2-confirm-order-btn")
        detail_btn_2 = "v2-item-view-2" if is_v2_dom else "detail-btn-2"

        safe_func = "test_ai_" + re.sub(r"[^a-zA-Z0-9]+", "_", f"{int(time.time()) % 100000}")
        steps_list: List[Dict[str, Any]] = []
        body_lines: List[str] = [
            f'    with allure.step("1. 访问目标页面：{base_url}"):',
            '        page.goto(target_base_url, wait_until="domcontentloaded")',
        ]
        step_idx = 2

        if "/mall" in base_url:
            body_lines.append('        expect(page.locator("#mall-app")).to_be_visible()')
            steps_list.append({"step": 1, "action": f"访问演示商城 {base_url}", "expected": "商城首页正常渲染"})

            if "空密码" in req:
                body_lines.extend(
                    [
                        f'    with allure.step("{step_idx}. 尝试使用空密码登录验证安全拦截"):',
                        f'        page.get_by_test_id("{login_entry}").click()',
                        f'        page.get_by_test_id("{login_user}").fill("buyer01")',
                        f'        page.get_by_test_id("{login_pass}").fill("")',
                        f'        page.get_by_test_id("{login_btn}").click()',
                        '        expect(page.get_by_test_id("toast-banner")).to_contain_text("密码不能为空")',
                    ]
                )
                steps_list.append({"step": step_idx, "action": "输入 buyer01 与空密码点击登录", "expected": "系统拦截并提示密码不能为空"})
                expected_summary = "空密码登录必须被拦截并提示错误"
            elif "负数量" in req or "负数" in req:
                body_lines.extend(
                    [
                        f'    with allure.step("{step_idx}. 加入购物车并尝试输入负数数量 -2"):',
                        f'        page.get_by_test_id("{add_cart_1}").click()',
                        f'        page.get_by_test_id("{nav_cart}").click()',
                        '        page.get_by_test_id("cart-qty-1").fill("-2")',
                        '        page.get_by_test_id("cart-qty-1").dispatch_event("change")',
                        '        expect(page.get_by_test_id("toast-banner")).to_contain_text("不能为负数")',
                    ]
                )
                steps_list.append({"step": step_idx, "action": "加购后修改数量为 -2", "expected": "提示商品数量不能为负数"})
                expected_summary = "购物车不允许输入负数数量"
            elif any(k in req for k in ["优惠券", "SAVE30", "结算", "下单", "加购", "购物车"]):
                body_lines.extend(
                    [
                        f'    with allure.step("{step_idx}. 登录演示商城账号 buyer01"):',
                        f'        page.get_by_test_id("{login_entry}").click()',
                        f'        page.get_by_test_id("{login_user}").fill("buyer01")',
                        f'        page.get_by_test_id("{login_pass}").fill("123456")',
                        f'        page.get_by_test_id("{login_btn}").click()',
                        '        expect(page.get_by_test_id("current-user-badge")).to_contain_text("buyer01")',
                    ]
                )
                steps_list.append({"step": step_idx, "action": "登录 buyer01/123456", "expected": "顶栏展示已登录用户 buyer01"})
                step_idx += 1
                body_lines.extend(
                    [
                        f'    with allure.step("{step_idx}. 搜索耳机并加入购物车"):',
                        f'        page.get_by_test_id("{search_inp}").fill("耳机")',
                        f'        page.get_by_test_id("{search_btn}").click()',
                        f'        page.get_by_test_id("{add_cart_1}").click()',
                        '        expect(page.get_by_test_id("cart-count-badge")).to_have_text("1")',
                    ]
                )
                steps_list.append({"step": step_idx, "action": "搜索耳机并加入购物车", "expected": "购物车数量角标更新为 1"})
                step_idx += 1
                body_lines.extend(
                    [
                        f'    with allure.step("{step_idx}. 进入购物车核销满减优惠券 SAVE30 并校验实付金额"):',
                        f'        page.get_by_test_id("{nav_cart}").click()',
                        '        page.get_by_test_id("coupon-input").fill("SAVE30")',
                        f'        page.get_by_test_id("{apply_coupon}").click()',
                        '        expect(page.get_by_test_id("cart-payable-amount")).to_contain_text("269.00")',
                    ]
                )
                steps_list.append({"step": step_idx, "action": "核销优惠码 SAVE30", "expected": "应付总额准确减扣为 269.00"})
                step_idx += 1
                body_lines.extend(
                    [
                        f'    with allure.step("{step_idx}. 点击去结算下单并确认下单成功"):',
                        f'        page.get_by_test_id("{checkout_btn}").click()',
                        '        expect(page.get_by_test_id("toast-banner")).to_contain_text("下单成功")',
                    ]
                )
                steps_list.append({"step": step_idx, "action": "点击提交结算下单", "expected": "提示下单成功并生成订单号"})
                expected_summary = "登录加购核销 SAVE30 后应付 269.00 并成功下单"
            elif any(k in req for k in ["地址"]):
                body_lines.extend(
                    [
                        f'    with allure.step("{step_idx}. 打开收货地址弹窗并新增一条默认地址"):',
                        '        page.get_by_test_id("nav-address-btn").click()',
                        '        page.get_by_test_id("addr-receiver").fill("李同学")',
                        '        page.get_by_test_id("addr-phone").fill("13912345678")',
                        '        page.get_by_test_id("addr-detail").fill("创新创业楼 508 室")',
                        '        page.get_by_test_id("addr-submit-btn").click()',
                        '        expect(page.get_by_test_id("toast-banner")).to_contain_text("保存成功")',
                    ]
                )
                steps_list.append({"step": step_idx, "action": "填写新收货地址并保存", "expected": "提示收货地址保存成功"})
                expected_summary = "成功新增并显示默认收货地址"
            elif any(k in req for k in ["订单", "物流", "支付", "收货"]):
                body_lines.extend(
                    [
                        f'    with allure.step("{step_idx}. 打开我的订单查看历史订单与物流轨迹"):',
                        '        page.get_by_test_id("nav-orders-btn").click()',
                        '        expect(page.locator(".order-card").first).to_be_visible()',
                        '        expect(page.locator(".logistics-list").first).to_be_visible()',
                    ]
                )
                steps_list.append({"step": step_idx, "action": "打开我的订单弹窗", "expected": "展示订单卡片与物流轨迹列表"})
                expected_summary = "订单与物流追踪信息正常展示"
            elif any(k in req for k in ["搜索", "键盘", "详情", "评论", "评价"]):
                body_lines.extend(
                    [
                        f'    with allure.step("{step_idx}. 关键词检索机械键盘并打开详情与评价区"):',
                        f'        page.get_by_test_id("{search_inp}").fill("键盘")',
                        f'        page.get_by_test_id("{search_btn}").click()',
                        '        expect(page.locator(".product-card").first).to_contain_text("机械键盘")',
                        f'        page.get_by_test_id("{detail_btn_2}").click()',
                        '        expect(page.get_by_test_id("detail-modal-title")).to_contain_text("机械键盘")',
                        '        expect(page.get_by_test_id("detail-review-list")).to_be_visible()',
                    ]
                )
                steps_list.append({"step": step_idx, "action": "搜索键盘并进入详情查看评论", "expected": "精准命中机械键盘并显示评论列表"})
                expected_summary = "搜索结果与商品详情评价区展示完整"
            else:
                body_lines.extend(
                    [
                        f'    with allure.step("{step_idx}. 登录星云演示商城验证核心入口可用"):',
                        f'        page.get_by_test_id("{login_entry}").click()',
                        f'        page.get_by_test_id("{login_user}").fill("buyer01")',
                        f'        page.get_by_test_id("{login_pass}").fill("123456")',
                        f'        page.get_by_test_id("{login_btn}").click()',
                        '        expect(page.get_by_test_id("current-user-badge")).to_contain_text("buyer01")',
                    ]
                )
                steps_list.append({"step": step_idx, "action": "使用默认测试账号登录商城", "expected": "成功显示当前登录用户标识"})
                expected_summary = "演示商城首页与核心登录链路正常"
        else:
            # 任意外部 URL 通用精简脚本生成
            steps_list.append({"step": 1, "action": f"访问外部被测站点 {base_url}", "expected": "页面主体加载成功且无空白"})
            body_lines.append('        expect(page.locator("body")).to_be_visible()')
            if dom_elements:
                first_btn = next((e for e in dom_elements if e.get("tag") in ("button", "a") and e.get("suggested_locator")), None)
                if first_btn:
                    body_lines.extend(
                        [
                            f'    with allure.step("{step_idx}. 校验采集到的关键交互元素可见"):',
                            f'        expect(page.{first_btn["suggested_locator"]}.first).to_be_visible()',
                        ]
                    )
                    steps_list.append({"step": step_idx, "action": f"校验关键元素 {first_btn.get('text') or first_btn['suggested_locator']} 可见", "expected": "元素正常渲染"})
            expected_summary = f"目标站点 {base_url} 页面加载正常且核心交互元素可见"

        script = "\n".join(
            [
                "import allure",
                "import pytest",
                "from playwright.sync_api import Page, expect",
                "",
                "",
                f'@allure.feature("{module_name}")',
                f'@allure.title("{title}")',
                f"def {safe_func}(page: Page, target_base_url: str):",
                *body_lines,
                "",
            ]
        )

        return {
            "structured_case": {
                "title": title,
                "module_name": module_name,
                "preconditions": "被测页面可正常访问，测试数据已准备就绪",
                "steps": steps_list,
                "expected_result": expected_summary,
            },
            "script_code": script,
            "used_user_locators": len(user_locators),
            "mode": "mock_offline",
        }

    def _offline_self_heal(self, ctx: Dict[str, Any]) -> Dict[str, Any]:
        old_script = str(ctx.get("old_script") or "")
        dom_elements: List[Dict[str, Any]] = ctx.get("dom_elements") or []
        dom_blocked, block_reason = is_blocked_page(dom_elements=dom_elements)
        if dom_blocked:
            return {
                "can_heal": False,
                "blocked_by_captcha": True,
                "patched_script": old_script,
                "failed_locator": ctx.get("failed_locator", ""),
                "suggested_locator": "",
                "heal_reason": f"检测到实时页面已落入安全验证/验证码拦截页（{block_reason}），已立即终止自愈避免空转。",
                "doc_revision_advice": "请先在【项目管理】页配置有效的 storage_state.json 登录态后重新执行，无需修改原始用例或定位文档。",
            }
        dom_testids = {e.get("testid", "") for e in dom_elements if e.get("testid")}

        # V1 -> V2 及反向语义映射字典，模拟大模型结合实时 DOM 的最小化定位修复
        v1_to_v2 = {
            "nav-login-btn": "v2-signin-entry",
            "login-username": "v2-account-input",
            "login-password": "v2-secret-input",
            "login-submit-btn": "v2-signin-go",
            "search-input": "v2-search-field",
            "search-btn": "v2-do-search",
            "add-cart-1": "v2-quick-buy-1",
            "add-cart-2": "v2-quick-buy-2",
            "detail-btn-1": "v2-item-view-1",
            "detail-btn-2": "v2-item-view-2",
            "nav-cart-btn": "v2-bag-trigger",
            "apply-coupon-btn": "v2-coupon-verify-btn",
            "checkout-submit-btn": "v2-confirm-order-btn",
        }
        v2_to_v1 = {v: k for k, v in v1_to_v2.items()}

        patched = old_script
        replacements = []
        is_v2_now = any(t.startswith("v2-") for t in dom_testids)
        mapping = v1_to_v2 if is_v2_now else v2_to_v1
        for old_tid, new_tid in mapping.items():
            if f'"{old_tid}"' in patched and old_tid not in dom_testids:
                patched = patched.replace(f'"{old_tid}"', f'"{new_tid}"')
                replacements.append((old_tid, new_tid))

        if not replacements:
            return {
                "can_heal": False,
                "patched_script": old_script,
                "failed_locator": ctx.get("failed_locator", ""),
                "suggested_locator": "",
                "heal_reason": "未在实时 DOM 中找到明确可替代的新语义定位器，疑似用户自定义定位错误或目标页面未渲染",
                "doc_revision_advice": "请核对您上传的定位元素文档中的选择器名称与目标网页实际 DOM 是否一致，修正后重新上传（平台未修改您的原文档）。",
            }

        desc_pairs = "；".join([f"`{a}` -> `{b}`" for a, b in replacements])
        first_old, first_new = replacements[0]
        return {
            "can_heal": True,
            "patched_script": patched,
            "failed_locator": first_old,
            "suggested_locator": first_new,
            "heal_reason": f"检测到前端页面已改版导致原定位器失效，结合最新实时 DOM 自动完成最小化定位自愈（严禁修改业务断言）：{desc_pairs}。",
            "doc_revision_advice": f"【原文档只读保护提醒】平台未修改您上传的原始定位文档。建议您自行打开原定位文档，将以下失效定位器更新为最新值：{desc_pairs}。",
        }

    def _offline_diagnose(self, ctx: Dict[str, Any]) -> Dict[str, Any]:
        """严格按优先级归因：env_blocked → env_error → locator_doc_error → case_doc_error → site_bug。"""
        err = str(ctx.get("error_output") or "")
        # 1. 最高优先级：网关安全验证/验证码拦截（绝不误判为 site_bug 或 locator_doc_error）
        blocked, block_reason = detect_blocked_in_output(err)
        if blocked:
            return {
                "failure_category": "env_blocked",
                "diagnosis": f"【环境/网关安全验证拦截】{block_reason}。未配置有效会话或登录态已过期，测试未能进入真实业务页面，不计入业务失败。",
                "doc_revision_advice": "请前往【项目管理】点击“捕获登录态”完成人工过检或上传有效 storage_state.json 后重跑（平台未修改您的原文档）。",
            }
        # 2. 网络、404、看门狗硬超时与外部限流异常
        if (
            "接口或资源不存在" in err
            or '"code":404' in err
            or "ERR_CONNECTION_REFUSED" in err
            or "net::ERR" in err
            or "429" in err
            or "硬超时看门狗" in err
        ):
            return {
                "failure_category": "env_error",
                "diagnosis": f"【目标地址 404 或网络环境异常】页面返回 404 资源不存在、服务不可达、硬超时熔断或外部接口触发限流。错误摘录：{err[-280:]}",
                "doc_revision_advice": "请核对项目配置中的被测目标 URL 是否正确且服务正常运行，无需修改测试用例文档。",
            }
        # 3. 定位元素失效或定位文档错误
        if "TimeoutError" in err or "waiting for locator" in err or "strict mode violation" in err:
            return {
                "failure_category": "locator_doc_error",
                "diagnosis": f"【定位元素失效或定位文档错误】Playwright 在超时时间内未匹配到目标定位元素（或存在重复命中）。错误摘录：{err[-320:]}",
                "doc_revision_advice": "请检查您上传的定位元素文档中对应元素的 locator_type/locator_value 是否拼写错误或页面结构已变动（平台未修改您的原文档）。",
            }
        # 4. 脚本 API 误用、AST 校验失败或用例编写异常
        if (
            "AST 安全" in err
            or "Playwright API" in err
            or "Unsupported type:" in err
            or "AttributeError:" in err
            or "SyntaxError" in err
            or "NameError" in err
        ):
            return {
                "failure_category": "case_doc_error",
                "diagnosis": f"【脚本语法/API 校验或用例编写异常】执行前校验或脚本调用方式异常：{err[-320:]}",
                "doc_revision_advice": "建议重新生成脚本并核对用例文档中的步骤、断言设计与接口路径（平台未修改原文档）。",
            }
        # 5. 业务断言未通过（仅在排除拦截与环境/定位/语法异常后才判 site_bug）
        if "AssertionError" in err or "Locator expected to" in err:
            if "269.00" in err or "cart-payable-amount" in err:
                return {
                    "failure_category": "site_bug",
                    "diagnosis": "【被测网站真实缺陷】优惠券 SAVE30 核销后应付金额未按预期扣减 30 元（预期含 269.00，实际保持原价），命中结算优惠计算逻辑 Bug。",
                    "doc_revision_advice": "您的测试用例与定位文档均准确无误，无需修改文档；请将该问题作为真实网站 Bug 反馈给开发修复。",
                }
            if "密码不能为空" in err:
                return {
                    "failure_category": "site_bug",
                    "diagnosis": "【被测网站真实缺陷】空密码登录请求未被后端拦截，存在身份认证绕过漏洞。",
                    "doc_revision_advice": "测试用例编写正确，属于被测站点安全校验缺陷，建议提交缺陷单。",
                }
            if "不能为负数" in err:
                return {
                    "failure_category": "site_bug",
                    "diagnosis": "【被测网站真实缺陷】购物车允许提交负数数量，未触发数量边界校验拦截。",
                    "doc_revision_advice": "测试用例断言有效，请修复被测商城购物车数量校验接口。",
                }
            return {
                "failure_category": "site_bug",
                "diagnosis": f"【业务断言未通过】页面交互定位均成功，但实际页面状态/文本与测试用例预期结果不一致。关键错误摘录：{err[-320:]}",
                "doc_revision_advice": "请核对：若业务需求已变更请自行更新原始测试用例文档的“预期结果”列；否则为被测站点真实功能缺陷。",
            }
        return {
            "failure_category": "case_doc_error",
            "diagnosis": f"【疑似测试用例步骤或前置条件异常】执行过程发生运行时异常：{err[-320:]}",
            "doc_revision_advice": "请结合上方测试日志检查原始测试用例文档中的前置条件、测试数据及操作顺序是否完整无误（平台未修改原文档）。",
        }


class OpenAICompatProvider(BaseLLMProvider):
    """支持 OpenAI 兼容协议的大模型适配器，内置串行并发锁 + 最小间隔节流 + 429 指数退避重试 + 自动降级。"""

    def __init__(self, cfg: LLMConfig, db: Session):
        self.cfg = cfg
        self.db = db
        self.offline = OfflineSmartProvider()

    def chat_json(
        self,
        system_prompt: str,
        user_prompt: str,
        task_kind: str,
        context: Optional[Dict[str, Any]] = None,
        log_cb: Optional[Callable[[str], None]] = None,
    ) -> Dict[str, Any]:
        global _LAST_LLM_CALL_TS
        min_interval = get_setting_float(self.db, "llm_min_interval_sec", 2.0)
        max_retries = max(1, get_setting_int(self.db, "llm_max_retries", 3))
        auto_fallback = get_setting_bool(self.db, "llm_auto_fallback_offline", True)

        if not self.cfg.api_key or not self.cfg.base_url:
            if auto_fallback:
                if log_cb:
                    log_cb("[LLM保护] 当前模型未配置 API Key，自动平滑降级到离线智能引擎")
                return self.offline.chat_json(system_prompt, user_prompt, task_kind, context, log_cb)
            raise RuntimeError("当前激活的大模型未填写 API Key 或 Base URL，请前往系统设置页完善")

        endpoint = self.cfg.base_url.rstrip("/") + "/chat/completions"
        headers = {
            "Authorization": f"Bearer {self.cfg.api_key}",
            "Content-Type": "application/json",
            "Accept-Encoding": "identity",
        }
        backoff_plan = [2, 4, 8]
        last_err: Optional[Exception] = None

        for attempt in range(max_retries + 1):
            try:
                with _LLM_SERIAL_LOCK:
                    elapsed = time.time() - _LAST_LLM_CALL_TS
                    if elapsed < min_interval:
                        wait_s = round(min_interval - elapsed, 2)
                        if log_cb:
                            log_cb(f"[API限流保护] 节流冷却等待 {wait_s}s 后发起大模型请求（模型：{self.cfg.model_name}）")
                        time.sleep(wait_s)
                    with httpx.Client(timeout=60.0) as http_cli:
                        resp = http_cli.post(
                            endpoint,
                            headers=headers,
                            json={
                                "model": self.cfg.model_name,
                                "temperature": 0.2,
                                "messages": [
                                    {"role": "system", "content": system_prompt},
                                    {"role": "user", "content": user_prompt},
                                ],
                            },
                        )
                    _LAST_LLM_CALL_TS = time.time()

                if resp.status_code >= 400:
                    raise RuntimeError(f"HTTP {resp.status_code}: {resp.text[:300]}")
                resp_json = resp.json()
                content = (resp_json["choices"][0]["message"]["content"] or "").strip()
                parsed = _extract_json_object(content)
                if parsed is not None:
                    parsed.setdefault("mode", "openai_compat")
                    return parsed
                raise ValueError(f"模型未返回合法 JSON 结构，原始输出片段：{content[:200]}")
            except Exception as exc:
                last_err = exc
                err_str = str(exc)
                is_retryable = any(k in err_str.lower() for k in ["429", "rate limit", "timeout", "timed out", "502", "503", "connection"])
                if attempt < max_retries and is_retryable:
                    delay = backoff_plan[min(attempt, len(backoff_plan) - 1)]
                    if log_cb:
                        log_cb(f"[API防429退避] 第 {attempt + 1}/{max_retries} 次请求受限或超时（{err_str[:100]}），将在 {delay}s 后自动重试...")
                    time.sleep(delay)
                    continue
                break

        if auto_fallback:
            if log_cb:
                log_cb(f"[LLM自动降级] 远程大模型调用失败（{str(last_err)[:120]}），已启用离线演示兜底引擎保障任务不中断")
            res = self.offline.chat_json(system_prompt, user_prompt, task_kind, context, log_cb)
            res["fallback_notice"] = f"远程 API 异常已自动降级：{str(last_err)[:120]}"
            return res

        raise RuntimeError(f"大模型 API 调用失败（已重试 {max_retries} 次）：{last_err}")


def _extract_json_object(raw_text: str) -> Optional[Dict[str, Any]]:
    """兼容 Markdown 代码块包裹的 JSON 提取器。"""
    text = raw_text.strip()
    m = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.S)
    if m:
        text = m.group(1).strip()
    try:
        obj = json.loads(text)
        return obj if isinstance(obj, dict) else None
    except Exception:
        start = text.find("{")
        end = text.rfind("}")
        if start != -1 and end > start:
            try:
                obj = json.loads(text[start : end + 1])
                return obj if isinstance(obj, dict) else None
            except Exception:
                return None
    return None


def get_active_llm_provider(db: Session) -> tuple[BaseLLMProvider, Optional[LLMConfig]]:
    """根据当前激活的模型配置返回对应策略实例。"""
    cfg = db.query(LLMConfig).filter(LLMConfig.is_active == True).first()
    if not cfg or cfg.provider_mode == "mock_offline":
        return OfflineSmartProvider(), cfg
    return OpenAICompatProvider(cfg, db), cfg
