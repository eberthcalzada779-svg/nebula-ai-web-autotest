"""后端核心能力自动化测试套件：覆盖 AST守卫、只读上传分析、日志滚动、强一致清理、7类ZIP、独立脚本与演示商城。"""

import ast
import hashlib
import io
import json
import sys
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

# 将 backend 加入模块搜索路径
BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.main import app
from app.database import SessionLocal
from app.models import TestRun, TestLog, TestCase, SystemSetting, UploadedDocument
from app.services.ast_guard import validate_script_ast
from app.services.log_manager import create_run_log, enforce_log_retention
from app.services.storage_cleaner import get_storage_summary, clean_storage_category
from app.services.export_packager import build_feedback_zip
from app.services.script_exporter import build_standalone_script
from app.config import ALLURE_REPORTS_DIR, ALLURE_RESULTS_DIR


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c


@pytest.fixture(scope="module")
def auth_headers(client: TestClient):
    res = client.post("/api/auth/login", json={"username": "admin", "password": "123456"})
    assert res.status_code == 200
    body = res.json()
    assert body["code"] == 0
    return {"Authorization": f"Bearer {body['data']['token']}"}


def test_01_ast_guard_whitelist():
    """验证合法 Playwright/Allure 脚本放行，恶意 os/subprocess/eval 100% 被拦截。"""
    good_code = """
import allure
import pytest
from playwright.sync_api import Page, expect

def test_ok(page: Page, target_base_url: str):
    page.goto(target_base_url)
    expect(page.locator("#mall-app")).to_be_visible()
"""
    res_good = validate_script_ast(good_code)
    assert res_good["safe"] is True
    assert "test_ok" in res_good["test_functions"]

    evil_cases = [
        "import os\ndef test_x(): os.system('calc')",
        "import subprocess\ndef test_x(): subprocess.run(['whoami'])",
        "def test_x(): eval('1+1')",
        "def test_x(): open('secret.txt', 'w').write('x')",
    ]
    for bad in evil_cases:
        res_bad = validate_script_ast(bad)
        assert res_bad["safe"] is False
        assert len(res_bad["errors"]) >= 1


def test_02_demo_mall_11_features_and_3_bugs(client: TestClient):
    """验证星云演示商城沙盒重置、注册登录、3个缺陷开关、优惠券、下单支付物流全链路。"""
    r = client.post("/api/mall/sandbox/reset", json={"keep_config": False})
    assert r.json()["code"] == 0

    # 正常模式空密码必须拒绝
    r_empty = client.post("/api/mall/auth/login", json={"username": "buyer01", "password": ""})
    assert r_empty.json()["code"] != 0

    # 开启缺陷2（空密码可登录）后应绕过
    client.post("/api/mall/sandbox/config", json={"bug_empty_password_login": True})
    r_bypass = client.post("/api/mall/auth/login", json={"username": "buyer01", "password": ""})
    assert r_bypass.json()["code"] == 0

    # 切回正常并测试优惠券与缺陷1
    client.post("/api/mall/sandbox/config", json={"bug_empty_password_login": False, "bug_coupon_no_discount": False})
    client.post("/api/mall/cart/add", json={"username": "buyer01", "product_id": 1, "quantity": 1})
    c_ok = client.post("/api/mall/cart/coupon", json={"username": "buyer01", "coupon_code": "SAVE30"}).json()["data"]
    assert c_ok["payable"] == 269.0

    # 开启缺陷1（优惠券未减价）
    client.post("/api/mall/sandbox/config", json={"bug_coupon_no_discount": True})
    c_bug = client.get("/api/mall/cart", params={"username": "buyer01"}).json()["data"]
    assert c_bug["payable"] == 299.0

    # 恢复干净状态并测试下单->支付->确认收货
    client.post("/api/mall/sandbox/reset", json={"keep_config": False})
    client.post("/api/mall/cart/add", json={"username": "buyer01", "product_id": 1, "quantity": 1})
    order = client.post("/api/mall/checkout", json={"username": "buyer01"}).json()["data"]
    assert order["status"] == "unpaid"
    paid = client.post("/api/mall/orders/pay", json={"username": "buyer01", "order_no": order["order_no"]}).json()["data"]
    assert paid["status"] == "shipped"
    done = client.post("/api/mall/orders/confirm", json={"username": "buyer01", "order_no": order["order_no"]}).json()["data"]
    assert done["status"] == "completed"


def test_03_readonly_upload_partial_tolerance_and_ai_analyze(client: TestClient, auth_headers: dict):
    """验证第35/36/38项：原始上传文档100%只读哈希不变、部分容错报错行号与AI预览推荐策略。"""
    projects = client.get("/api/projects", headers=auth_headers).json()["data"]
    pid = projects[0]["id"]

    # 构造一份含 2 条合法用例 + 1 条缺预期结果的错误用例 JSON
    raw_cases = [
        {
            "module_name": "结算与支付",
            "title": "核销SAVE30优惠券下单测试",
            "preconditions": "已重置商城",
            "steps": "1. 登录 buyer01\n2. 加购耳机\n3. 核销SAVE30并结算",
            "expected_result": "实付269.00下单成功",
        },
        {
            "module_name": "商品检索",
            "title": "异常残缺用例（故意漏写预期结果）",
            "steps": "搜索键盘",
            "expected_result": "",
        },
        {
            "module_name": "收货地址",
            "title": "新增默认收货地址测试",
            "steps": "打开收货地址填写姓名手机地址点击保存",
            "expected_result": "提示保存成功",
        },
    ]
    raw_bytes = json.dumps(raw_cases, ensure_ascii=False).encode("utf-8")
    expected_hash = hashlib.sha256(raw_bytes).hexdigest()

    res = client.post(
        f"/api/cases/upload-analyze?project_id={pid}&auto_ai_analyze=true",
        headers=auth_headers,
        files={"file": ("uploaded_cases.json", raw_bytes, "application/json")},
    )
    body = res.json()
    assert body["code"] == 0
    data = body["data"]
    assert data["total_rows"] == 3
    assert data["valid_rows"] == 2
    assert data["invalid_rows"] == 1
    assert data["validation_errors"][0]["row_no"] == 2
    assert data["file_sha256"] == expected_hash
    assert len(data["analysis"]["recommended_case_ids"]) >= 1

    # 校验磁盘只读原文件 SHA-256 100% 未被篡改，测试后清理临时插入数据避免污染正式库
    db = SessionLocal()
    try:
        doc = db.query(UploadedDocument).filter(UploadedDocument.id == data["document_id"]).first()
        assert doc is not None
        disk_bytes = Path(doc.readonly_file_path).read_bytes()
        assert hashlib.sha256(disk_bytes).hexdigest() == expected_hash
        for cid in [c["id"] for c in data["cases"]]:
            tc = db.query(TestCase).filter(TestCase.id == cid).first()
            if tc:
                db.delete(tc)
        if Path(doc.readonly_file_path).exists():
            Path(doc.readonly_file_path).unlink()
        db.delete(doc)
        db.commit()
    finally:
        db.close()


def test_04_locator_upload_and_standalone_script_export(client: TestClient, auth_headers: dict):
    """验证自定义定位元素上传容错 + 第37项零平台依赖独立 .py 脚本导出语法校验。"""
    projects = client.get("/api/projects", headers=auth_headers).json()["data"]
    pid = projects[0]["id"]

    loc_payload = [
        {"page_name": "首页", "element_name": "测试定位按钮", "locator_type": "testid", "locator_value": "search-btn"},
        {"page_name": "首页", "element_name": "非法类型错误行", "locator_type": "invalid_type", "locator_value": "xxx"},
    ]
    r = client.post(
        f"/api/locators/upload?project_id={pid}",
        headers=auth_headers,
        files={"file": ("my_locators.json", json.dumps(loc_payload).encode("utf-8"), "application/json")},
    ).json()
    assert r["code"] == 0
    assert r["data"]["valid_rows"] == 1
    assert r["data"]["invalid_rows"] == 1

    # 清理单元测试上传的临时定位与只读档案，避免污染正式库
    db = SessionLocal()
    try:
        from app.models import LocatorElement
        db.query(LocatorElement).filter(LocatorElement.source_doc_id == r["data"]["document_id"]).delete()
        doc = db.query(UploadedDocument).filter(UploadedDocument.id == r["data"]["document_id"]).first()
        if doc:
            if Path(doc.readonly_file_path).exists():
                Path(doc.readonly_file_path).unlink()
            db.delete(doc)
        db.commit()
    finally:
        db.close()

    # 下载某条已有脚本用例的独立可运行 .py 并验证 AST 语法与内联夹具存在
    cases = client.get(f"/api/cases?project_id={pid}", headers=auth_headers).json()["data"]
    scripted = next(c for c in cases if c["has_script"])
    dl = client.get(f"/api/cases/{scripted['id']}/standalone-script", headers=auth_headers)
    assert dl.status_code == 200
    py_text = dl.content.decode("utf-8")
    assert "def page()" in py_text
    assert "def target_base_url()" in py_text
    ast.parse(py_text)  # 确保零语法错误


def test_05_log_rotation_storage_cleanup_and_7type_zip(client: TestClient, auth_headers: dict):
    """验证日志上限滚动淘汰（不误删Allure）、强一致清理使Allure列表消失，以及7类自定义反馈ZIP。"""
    db = SessionLocal()
    try:
        case = db.query(TestCase).filter(TestCase.script_code != "").first()
        assert case is not None

        # 临时设置日志上限为 3 条，连续创建 5 条日志测试自动滚动淘汰最旧 2 条
        setting = db.query(SystemSetting).filter(SystemSetting.key == "max_log_retention").first()
        old_limit = setting.value
        setting.value = "3"
        db.commit()

        created_runs = []
        for idx in range(5):
            rc = f"RUN-UNITTEST-ROT-{idx}"
            rep_dir = ALLURE_REPORTS_DIR / rc
            rep_dir.mkdir(parents=True, exist_ok=True)
            (rep_dir / "index.html").write_text("<html><body>Mock Allure</body></html>", encoding="utf-8")
            run = TestRun(
                project_id=case.project_id,
                test_case_id=case.id,
                run_code=rc,
                status="passed",
                progress_percent=100,
                current_step="测试通过",
                executed_script_code=case.script_code,
                allure_report_dir=str(rep_dir),
                allure_exists=True,
            )
            db.add(run)
            db.commit()
            db.refresh(run)
            create_run_log(db, run)
            created_runs.append(run)

        # 验证仅保留最新 3 条物理 .log，最旧 2 条被 auto_rotated，且对应 Allure 报告未被误删！
        active_cnt = db.query(TestLog).filter(TestLog.file_exists == True).count()
        assert active_cnt == 3
        db.refresh(created_runs[0])
        assert created_runs[0].allure_exists is True
        assert (Path(created_runs[0].allure_report_dir) / "index.html").exists()

        # 验证 7 类自定义反馈 ZIP 打包（勾选日志 + 独立脚本 + 汇总表）
        zip_path = build_feedback_zip(
            db,
            [created_runs[-1].id],
            {
                "include_allure_offline": False,
                "include_test_log": True,
                "include_screenshots": False,
                "include_test_cases": True,
                "include_standalone_scripts": True,
                "include_scripts_diff": False,
                "include_summary_table": True,
            },
        )
        assert zip_path.exists()
        with zipfile.ZipFile(zip_path, "r") as zf:
            names = zf.namelist()
            assert any(n.startswith("02_测试运行日志/") for n in names)
            assert any(n.startswith("04_测试用例/") for n in names)
            assert any(n.startswith("05_独立可运行测试脚本/") for n in names)
            assert any(n.startswith("07_执行结果汇总表/") for n in names)
            assert "README_反馈包说明.txt" in names

        # 恢复默认 50 条上限
        setting.value = old_limit
        db.commit()

        # 验证强一致清理 Allure 报告：清理前报告中心可见，清理后磁盘归零且报告中心彻底消失！
        before = client.get("/api/reports/allure", headers=auth_headers).json()["data"]
        assert len(before) >= 5

        clean_res = client.post("/api/storage/clean", headers=auth_headers, json={"category": "allure_reports"}).json()
        assert clean_res["code"] == 0
        after = client.get("/api/reports/allure", headers=auth_headers).json()["data"]
        assert len(after) == 0

        # 清理测试临时记录保持数据库干净
        for r in created_runs:
            db.delete(db.query(TestRun).filter(TestRun.id == r.id).first())
        db.commit()
    finally:
        db.close()
