"""数据库启动种子数据初始化与异常重启任务自恢复模块。"""

import json
import secrets
from sqlalchemy.orm import Session

from .models import (
    User,
    SystemSetting,
    LLMConfig,
    Project,
    LocatorElement,
    TestCase,
    ScriptVersion,
    TestRun,
)
from .core_utils import hash_password


DEFAULT_SETTINGS = [
    ("max_log_retention", "300", "测试日志最大保存条数上限（支持 5~1000 自定义）"),
    ("llm_min_interval_sec", "2.0", "大模型 API 最小串行调用间隔（秒），防止触发 429 限流"),
    ("llm_max_retries", "3", "大模型遇 429/超时最大指数退避重试次数"),
    ("llm_auto_fallback_offline", "true", "大模型连续限流或断网时自动平滑降级到离线演示兜底"),
    ("single_case_timeout_sec", "120", "单条测试用例执行硬超时看门狗阈值（秒）"),
    ("default_slow_mo_ms", "200", "默认测试速度模式（0极速 / 200标准稳健 / 600答辩慢动作）"),
    ("default_cooldown_sec", "0.5", "批量执行用例间默认冷却间隔（秒）"),
]


DEFAULT_LLM_TEMPLATES = [
    {
        "name": "内置离线智能演示引擎（免Key答辩兜底）",
        "provider_mode": "mock_offline",
        "base_url": "local://offline-smart-engine",
        "api_key": "",
        "model_name": "offline-smart-v1",
        "is_active": True,
    },
    {
        "name": "DeepSeek 官方兼容接口",
        "provider_mode": "openai_compat",
        "base_url": "https://api.deepseek.com/v1",
        "api_key": "",
        "model_name": "deepseek-chat",
        "is_active": False,
    },
    {
        "name": "阿里通义千问（DashScope 兼容）",
        "provider_mode": "openai_compat",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "api_key": "",
        "model_name": "qwen-plus",
        "is_active": False,
    },
    {
        "name": "智谱 GLM（BigModel 兼容）",
        "provider_mode": "openai_compat",
        "base_url": "https://open.bigmodel.cn/api/paas/v4",
        "api_key": "",
        "model_name": "glm-4-flash",
        "is_active": False,
    },
    {
        "name": "本地 Ollama 私有模型",
        "provider_mode": "openai_compat",
        "base_url": "http://127.0.0.1:11434/v1",
        "api_key": "ollama",
        "model_name": "qwen2.5-coder:7b",
        "is_active": False,
    },
]


DEFAULT_LOCATORS = [
    ("登录弹窗", "/mall", "导航登录入口", "testid", "nav-login-btn", "顶栏打开登录/注册弹窗按钮"),
    ("登录弹窗", "/mall", "用户名输入框", "testid", "login-username", "商城账号输入框"),
    ("登录弹窗", "/mall", "密码输入框", "testid", "login-password", "商城密码输入框"),
    ("登录弹窗", "/mall", "立即登录按钮", "testid", "login-submit-btn", "提交登录表单按钮"),
    ("商品首页", "/mall", "商品搜索框", "testid", "search-input", "顶部商品关键词搜索框"),
    ("商品首页", "/mall", "搜索按钮", "testid", "search-btn", "执行商品搜索按钮"),
    ("商品首页", "/mall", "首个商品加入购物车", "testid", "add-cart-1", "无线降噪耳机加入购物车按钮"),
    ("购物车与结算", "/mall", "打开购物车", "testid", "nav-cart-btn", "顶栏购物车按钮"),
    ("购物车与结算", "/mall", "优惠券输入框", "testid", "coupon-input", "填写满减优惠码如 SAVE30"),
    ("购物车与结算", "/mall", "应用优惠券按钮", "testid", "apply-coupon-btn", "校验并抵扣优惠券金额"),
    ("购物车与结算", "/mall", "去结算下单按钮", "testid", "checkout-submit-btn", "创建订单按钮"),
    ("订单与物流", "/mall", "我的订单入口", "testid", "nav-orders-btn", "查看订单列表、支付与物流"),
    ("收货地址", "/mall", "收货地址入口", "testid", "nav-address-btn", "管理收货地址弹窗"),
]


DEFAULT_CASE_SCRIPT_LOGIN_CART = '''import allure
import pytest
from playwright.sync_api import Page, expect


@allure.feature("星云演示商城")
@allure.story("核心购物结算链路")
@allure.title("用户登录并加购耳机使用优惠券结算下单")
def test_mall_login_cart_coupon_checkout(page: Page, target_base_url: str):
    with allure.step("1. 打开星云演示商城首页"):
        page.goto(target_base_url, wait_until="domcontentloaded")
        expect(page.locator("#mall-app")).to_be_visible()

    with allure.step("2. 使用测试账号登录商城"):
        page.get_by_test_id("nav-login-btn").click()
        page.get_by_test_id("login-username").fill("buyer01")
        page.get_by_test_id("login-password").fill("123456")
        page.get_by_test_id("login-submit-btn").click()
        expect(page.get_by_test_id("current-user-badge")).to_contain_text("buyer01")

    with allure.step("3. 搜索耳机并加入购物车"):
        page.get_by_test_id("search-input").fill("耳机")
        page.get_by_test_id("search-btn").click()
        page.get_by_test_id("add-cart-1").click()
        expect(page.get_by_test_id("cart-count-badge")).to_have_text("1")

    with allure.step("4. 进入购物车核销满200减30优惠券 SAVE30 并校验应付金额"):
        page.get_by_test_id("nav-cart-btn").click()
        page.get_by_test_id("coupon-input").fill("SAVE30")
        page.get_by_test_id("apply-coupon-btn").click()
        expect(page.get_by_test_id("cart-payable-amount")).to_contain_text("269.00")

    with allure.step("5. 提交结算订单并核对订单生成"):
        page.get_by_test_id("checkout-submit-btn").click()
        expect(page.get_by_test_id("toast-banner")).to_contain_text("下单成功")
'''


DEFAULT_CASE_SCRIPT_SEARCH = '''import allure
import pytest
from playwright.sync_api import Page, expect


@allure.feature("星云演示商城")
@allure.story("商品检索")
@allure.title("关键词搜索机械键盘并查看商品详情与评论")
def test_mall_search_and_detail(page: Page, target_base_url: str):
    with allure.step("1. 打开演示商城首页"):
        page.goto(target_base_url, wait_until="domcontentloaded")

    with allure.step("2. 输入关键词检索商品"):
        page.get_by_test_id("search-input").fill("键盘")
        page.get_by_test_id("search-btn").click()
        expect(page.locator(".product-card")).to_have_count(1)
        expect(page.locator(".product-card").first).to_contain_text("机械键盘")

    with allure.step("3. 打开商品详情抽屉核对价格与评论区"):
        page.get_by_test_id("detail-btn-2").click()
        expect(page.get_by_test_id("detail-modal-title")).to_contain_text("机械键盘")
        expect(page.get_by_test_id("detail-review-list")).to_be_visible()
'''


def init_seed_data(db: Session) -> None:
    """幂等初始化平台基础数据，并执行后端重启后的异常任务自恢复。"""
    # 1. 初始化系统参数与持久化 JWT 密钥
    for key, val, desc in DEFAULT_SETTINGS:
        if not db.query(SystemSetting).filter(SystemSetting.key == key).first():
            db.add(SystemSetting(key=key, value=val, description=desc))
    if not db.query(SystemSetting).filter(SystemSetting.key == "jwt_secret").first():
        db.add(
            SystemSetting(
                key="jwt_secret",
                value=secrets.token_urlsafe(48),
                description="平台 JWT 无状态认证持久化签名密钥",
            )
        )
    db.commit()

    # 2. 初始化默认管理员账号
    admin = db.query(User).filter(User.username == "admin").first()
    if not admin:
        admin = User(username="admin", password_hash=hash_password("123456"), role="admin")
        db.add(admin)
        db.commit()
        db.refresh(admin)

    # 3. 初始化大模型配置模板
    if db.query(LLMConfig).count() == 0:
        for item in DEFAULT_LLM_TEMPLATES:
            db.add(LLMConfig(**item))
        db.commit()

    active_llm = db.query(LLMConfig).filter(LLMConfig.is_active == True).first()

    # 4. 初始化默认演示商城项目、定位库与两条示例用例
    mall_project = db.query(Project).filter(Project.name == "星云演示商城（内置毕业设计靶场）").first()
    if not mall_project:
        mall_project = Project(
            owner_id=admin.id,
            name="星云演示商城（内置毕业设计靶场）",
            base_url="http://127.0.0.1:8000/mall/",
            timeout_sec=30,
            viewport_width=1280,
            viewport_height=720,
            description="对标学长表4-1全量11个商城模块，内置 V1/V2 前端改版与 3 个可控缺陷开关，支持一键沙盒重置。",
        )
        db.add(mall_project)
        db.commit()
        db.refresh(mall_project)

        for page_name, url_pat, el_name, loc_type, loc_val, desc in DEFAULT_LOCATORS:
            db.add(
                LocatorElement(
                    project_id=mall_project.id,
                    page_name=page_name,
                    page_url_pattern=url_pat,
                    element_name=el_name,
                    locator_type=loc_type,
                    locator_value=loc_val,
                    description=desc,
                    source_file="系统预置标准定位集",
                )
            )

        case1 = TestCase(
            project_id=mall_project.id,
            llm_config_id=active_llm.id if active_llm else None,
            module_name="购物车与结算",
            title="登录加购耳机并核销SAVE30满减券下单（核心链路）",
            preconditions="演示商城已重置至初始状态，存在账号 buyer01/123456 与满200减30券 SAVE30",
            natural_requirement="打开星云演示商城，登录 buyer01/123456，搜索耳机并加入购物车，进入购物车输入优惠券 SAVE30 核销，验证应付金额为 269.00 后点击提交下单。",
            structured_steps_json=json.dumps(
                [
                    {"step": 1, "action": "访问星云演示商城首页", "expected": "页面主体正常加载"},
                    {"step": 2, "action": "使用 buyer01 / 123456 登录", "expected": "顶栏显示当前登录用户 buyer01"},
                    {"step": 3, "action": "搜索“耳机”并加入购物车", "expected": "购物车角标变为 1"},
                    {"step": 4, "action": "进入购物车应用优惠码 SAVE30", "expected": "应付金额由 299.00 减至 269.00"},
                    {"step": 5, "action": "点击提交结算订单", "expected": "提示下单成功并生成订单"},
                ],
                ensure_ascii=False,
            ),
            expected_result="核销优惠券后应付 269.00 元，成功创建订单",
            script_code=DEFAULT_CASE_SCRIPT_LOGIN_CART,
            gen_duration_sec=1.8,
            source_type="ai_generated",
        )
        case2 = TestCase(
            project_id=mall_project.id,
            llm_config_id=active_llm.id if active_llm else None,
            module_name="商品检索",
            title="关键词搜索机械键盘并查看商品详情与评论区",
            preconditions="演示商城商品目录正常加载",
            natural_requirement="在首页搜索框输入“键盘”并点击搜索，确认仅匹配到机械键盘，点击查看详情并校验详情标题与评论列表可见。",
            structured_steps_json=json.dumps(
                [
                    {"step": 1, "action": "打开演示商城首页", "expected": "展示全部商品列表"},
                    {"step": 2, "action": "搜索“键盘”", "expected": "结果列表仅包含 1 件机械键盘商品"},
                    {"step": 3, "action": "点击商品详情按钮", "expected": "弹出详情抽屉并展示价格与评论区"},
                ],
                ensure_ascii=False,
            ),
            expected_result="精准检索到机械键盘且详情与评论区展示正常",
            script_code=DEFAULT_CASE_SCRIPT_SEARCH,
            gen_duration_sec=1.2,
            source_type="ai_generated",
        )
        db.add_all([case1, case2])
        db.commit()
        db.refresh(case1)
        db.refresh(case2)

        db.add_all(
            [
                ScriptVersion(
                    test_case_id=case1.id,
                    version_no=1,
                    change_source="ai_generate",
                    change_note="系统预置核心链路初始版本",
                    script_code=case1.script_code,
                ),
                ScriptVersion(
                    test_case_id=case2.id,
                    version_no=1,
                    change_source="ai_generate",
                    change_note="系统预置检索链路初始版本",
                    script_code=case2.script_code,
                ),
            ]
        )
        db.commit()

    # 顺带自动修复已有数据库中无尾斜杠的内置演示商城地址
    if mall_project and mall_project.base_url == "http://127.0.0.1:8000/mall":
        mall_project.base_url = "http://127.0.0.1:8000/mall/"
        db.commit()

    # 5. 第 32 项高可靠自恢复：后端重启时，自动将遗留的 running/pending 执行记录复位为 interrupted
    stale_runs = db.query(TestRun).filter(TestRun.status.in_(["running"])).all()
    if stale_runs:
        for run in stale_runs:
            run.status = "interrupted"
            run.current_step = "后端重启自动恢复：任务已安全中断，可一键续跑"
        db.commit()
