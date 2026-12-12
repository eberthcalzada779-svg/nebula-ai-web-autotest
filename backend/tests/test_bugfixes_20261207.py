"""2026-12-07 审查报告全量闭环修复专项自动化回归测试套件（P0 + P1 + P2）。"""

import ast
import io
import json
import sys
from pathlib import Path

import openpyxl
import pytest
from fastapi.testclient import TestClient

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.main import app
from app.database import SessionLocal
from app.models import Project, TestCase, TestRun, UploadedDocument
from app.services.ast_guard import validate_script_ast
from app.services.llm_provider import OfflineSmartProvider
from app.services.log_manager import create_run_log, append_structured_diagnosis_footer
from app.services.page_guard import (
    is_blocked_page,
    detect_blocked_in_output,
    is_captcha_target_case,
    extract_target_urls,
    build_health_check_url,
)
from app.services.script_exporter import build_standalone_script


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c


@pytest.fixture(scope="module")
def auth_headers(client: TestClient):
    res = client.post("/api/auth/login", json={"username": "admin", "password": "123456"})
    assert res.status_code == 200 and res.json()["code"] == 0
    return {"Authorization": f"Bearer {res.json()['data']['token']}"}


def test_bf01_ast_base64_and_playwright_api_lint():
    """验证 P0-5 / P0-6：base64 等安全库放行；Playwright API 误用与恒真弱断言 100% 被静态 Lint 拦截。"""
    good_base64_code = """
import base64
import json
import re
import allure
import pytest
from playwright.sync_api import Page, expect

def test_batchbuy_data_spec(page: Page, target_base_url: str):
    page.goto(target_base_url + "goods-234.html")
    raw = base64.b64decode("W3sia2V5IjoiY29sb3IifV0=").decode("utf-8")
    obj = json.loads(raw)
    assert isinstance(obj, list) and len(obj) == 1
"""
    res_ok = validate_script_ast(good_base64_code)
    assert res_ok["safe"] is True, res_ok

    bad_scripts = [
        # B类：wait_for_response 误用
        """
from playwright.sync_api import Page
def test_bad_wait(page: Page, target_base_url: str):
    resp = page.wait_for_response(lambda r: "search-goods" in r.url)
    assert resp.status == 200
""",
        # B类：expect(response).to_have_status
        """
from playwright.sync_api import Page, expect
def test_bad_resp_expect(page: Page, target_base_url: str):
    response = page.goto(target_base_url)
    expect(response).to_have_status(200)
""",
        # B类：expect(context)
        """
from playwright.sync_api import Page, expect
def test_bad_ctx(page: Page, target_base_url: str):
    context = page.context
    expect(context).to_be_truthy()
""",
        # F类：恒真标题弱断言
        """
import re
from playwright.sync_api import Page, expect
def test_weak_title(page: Page, target_base_url: str):
    page.goto(target_base_url)
    expect(page).to_have_title(re.compile(r".+"))
""",
        # 无任何断言的空壳用例
        """
from playwright.sync_api import Page
def test_no_assert(page: Page, target_base_url: str):
    page.goto(target_base_url)
""",
    ]
    for code in bad_scripts:
        res = validate_script_ast(code)
        assert res["safe"] is False, f"应被静态 Lint 拦截但未拦截：\n{code}"
        assert len(res["lint_errors"]) >= 1


def test_bf02_page_guard_and_target_url_extraction():
    """验证 P0-2 / P0-3：通用安全验证识别、验证码专项用例豁免与用例关联 URL 精准提取。"""
    blk, reason = is_blocked_page(url="https://d2.shopxo.vip/__ngx_captcha/?next=%2Fcart.html", title="安全验证")
    assert blk is True and "安全验证" in reason

    blk_dom, _ = is_blocked_page(
        url="https://example.com/",
        title="首页",
        dom_elements=[{"id": "refresh"}, {"id": "retry"}, {"id": "done"}],
    )
    assert blk_dom is True

    ok_blk, _ = is_blocked_page(url="http://127.0.0.1:8000/mall/", title="星云演示商城", body_text="欢迎选购")
    assert ok_blk is False

    # 验证码专项用例必须豁免，常规业务用例不得豁免
    assert is_captcha_target_case("无验证Cookie冷启动首页-触发Nginx安全验证拦截", "访问首页跳转 /__ngx_captcha/") is True
    assert is_captcha_target_case("网关安全验证挑战与拼图接口 HTTP 200 及图像协议契约校验", "POST /__ngx_captcha/challenge") is True
    assert is_captcha_target_case("购物车点击删除并确认成功移除临时商品", "访问 /cart.html 删除临时商品") is False

    # 关联 URL 提取应优先返回 GET 页面并过滤 POST、占位符、404 探测页
    urls = extract_target_urls(
        base_url="https://d2.shopxo.vip/",
        related_urls="GET /login.html; POST /user/login.html; GET https://d2.shopxo.vip/goods-294.html",
    )
    assert urls == ["https://d2.shopxo.vip/login.html", "https://d2.shopxo.vip/goods-294.html"]

    urls_fallback = extract_target_urls(base_url="https://d2.shopxo.vip/", related_urls="POST /cart/stock.html")
    assert urls_fallback == ["https://d2.shopxo.vip/"]

    assert build_health_check_url("https://d2.shopxo.vip/", "/user/index.html") == "https://d2.shopxo.vip/user/index.html"


def test_bf03_diagnose_priority_and_self_heal_stop_on_captcha():
    """验证 P1-7 / P1-8：验证码页同时出现 AssertionError 时必须归 env_blocked（绝不判 site_bug），且自愈立即熔断。"""
    prov = OfflineSmartProvider()

    mixed_err = (
        "AssertionError: Locator expected to be visible\n"
        "Actual value: https://d2.shopxo.vip/__ngx_captcha/?next=%2Fcart.html\n"
        "安全验证 请算出图中的结果"
    )
    diag = prov.chat_json("", "", "diagnose_failure", context={"error_output": mixed_err})
    assert diag["failure_category"] == "env_blocked"

    heal = prov.chat_json(
        "",
        "",
        "self_heal",
        context={
            "old_script": "def test_x(page): pass",
            "dom_elements": [{"id": "refresh"}, {"id": "retry"}, {"id": "done"}],
        },
    )
    assert heal["can_heal"] is False
    assert heal.get("blocked_by_captcha") is True


def test_bf04_log_footer_cancelled_and_blocked_labels():
    """验证修复 log_manager.py：cancelled / paused / blocked 绝不再打印为『正常通过（无错误）』。"""
    db = SessionLocal()
    created_run_ids = []
    try:
        proj = db.query(Project).first()
        tc = db.query(TestCase).filter(TestCase.project_id == proj.id).first()
        for st, cat, expected_kw in [
            ("cancelled", "none", "已强制终止"),
            ("paused", "none", "已安全暂停"),
            ("blocked", "env_blocked", "安全验证拦截"),
        ]:
            r = TestRun(
                project_id=proj.id,
                test_case_id=tc.id,
                batch_id="BATCH-TEST-LABEL",
                run_code=f"RUN-TEST-LABEL-{st.upper()}",
                status=st,
                failure_category=cat,
                duration_sec=0.1,
            )
            db.add(r)
            db.commit()
            db.refresh(r)
            created_run_ids.append(r.id)

            le = create_run_log(db, r)
            append_structured_diagnosis_footer(db, r, le)
            content = Path(le.file_path).read_text(encoding="utf-8")
            assert expected_kw in content
            assert "正常通过（无错误）" not in content
            Path(le.file_path).unlink(missing_ok=True)
    finally:
        for rid in created_run_ids:
            row = db.query(TestRun).filter(TestRun.id == rid).first()
            if row:
                db.delete(row)
        db.commit()
        db.close()


def test_bf05_upload_idempotent_dedup_and_preserve_module(client: TestClient, auth_headers: dict):
    """验证 P1-9 / P1-10：同一项目重复上传相同 Excel 幂等去重不翻倍，且严格保留原表所属模块与自动化可行性。"""
    p_res = client.post(
        "/api/projects",
        json={
            "name": "临时去重验证项目_20261207",
            "base_url": "https://example.com/",
            "health_check_path": "/user/index.html",
        },
        headers=auth_headers,
    ).json()
    assert p_res["code"] == 0
    pid = p_res["data"]["id"]
    assert p_res["data"]["health_check_path"] == "/user/index.html"

    # 构造带完整专业列的 Excel
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append([
        "序号", "用例编号", "所属模块", "用例标题", "优先级", "前置条件", "测试步骤",
        "预期结果", "自动化可行性", "关联 URL/接口",
    ])
    ws.append([
        1, "TC-T01-001", "M01 用户认证、会话与权限", "登录页空值校验", "P0", "已过检",
        "1) 打开 /login.html\n2) 空值点击提交", "停留登录页并提示必填", "全自动", "GET /login.html",
    ])
    ws.append([
        2, "TC-T05-012", "M05 收货地址与订单结算", "第三方支付跳转人工复核", "P3", "隔离环境",
        "1) 人工核验支付渠道", "未产生真实资金扣款", "仅手工", "GET /buy.html",
    ])
    buf = io.BytesIO()
    wb.save(buf)
    xlsx_bytes = buf.getvalue()

    try:
        # 连续上传两次同一份文件
        r1 = client.post(
            f"/api/cases/upload-analyze?project_id={pid}&auto_ai_analyze=false",
            files={"file": ("dedup_test.xlsx", xlsx_bytes, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
            headers=auth_headers,
        ).json()
        assert r1["code"] == 0
        assert r1["data"]["inserted_count"] == 2
        assert r1["data"]["is_duplicate_upload"] is False

        r2 = client.post(
            f"/api/cases/upload-analyze?project_id={pid}&auto_ai_analyze=false",
            files={"file": ("dedup_test.xlsx", xlsx_bytes, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
            headers=auth_headers,
        ).json()
        assert r2["code"] == 0
        assert r2["data"]["is_duplicate_upload"] is True
        assert r2["data"]["inserted_count"] == 0
        assert r2["data"]["updated_count"] == 2

        cases = client.get(f"/api/cases?project_id={pid}", headers=auth_headers).json()["data"]
        assert len(cases) == 2
        mod_map = {c["title"]: c["module_name"] for c in cases}
        assert mod_map["登录页空值校验"] == "M01 用户认证、会话与权限"
        assert mod_map["第三方支付跳转人工复核"] == "M05 收货地址与订单结算"

        manual_case = next(c for c in cases if c["title"] == "第三方支付跳转人工复核")
        assert manual_case["ai_recommend"]["recommend_run"] is False
        assert manual_case["ai_recommend"]["related_urls"] == "GET /buy.html"
    finally:
        # 清理只读物理文件与临时项目
        db = SessionLocal()
        try:
            for d in db.query(UploadedDocument).filter(UploadedDocument.project_id == pid).all():
                Path(d.readonly_file_path).unlink(missing_ok=True)
        finally:
            db.close()
        client.delete(f"/api/projects/{pid}", headers=auth_headers)


def test_bf06_dashboard_metrics_and_standalone_export(client: TestClient, auth_headers: dict):
    """验证 P2-14：看板返回有效执行率与拦截计数；独立脚本内联防拦截守卫且语法合法。"""
    stats = client.get("/api/dashboard/stats", headers=auth_headers).json()["data"]
    assert "effective_exec_rate_percent" in stats
    assert "blocked_count" in stats
    assert "环境拦截(blocked)" in stats["category_distribution"]

    db = SessionLocal()
    try:
        tc = db.query(TestCase).filter(TestCase.project_id == 1).first()
        code = build_standalone_script(tc, tc.project)
        assert "assert_page_not_blocked" in code
        ast.parse(code)
    finally:
        db.close()


def test_bf07_batch_delete_runs_and_cases_completely(client: TestClient, auth_headers: dict):
    """验证 2026-12-08 批量彻底删除执行记录与测试用例：DB 级联 + 物理文件全清 + 共享批次 Allure 智能回收。"""
    from app.config import (
        ALLURE_OFFLINE_DIR,
        ALLURE_REPORTS_DIR,
        ALLURE_RESULTS_DIR,
        GENERATED_TESTS_DIR,
        LOGS_DIR,
        SCREENSHOTS_DIR,
    )
    from app.models import ScriptVersion, TestLog, HealingLog

    # 1. 创建隔离测试项目与 3 条测试用用例
    p_res = client.post(
        "/api/projects",
        json={"name": "临时批量删除验证项目_20261208", "base_url": "https://example.com/"},
        headers=auth_headers,
    ).json()
    assert p_res["code"] == 0
    pid = p_res["data"]["id"]

    db = SessionLocal()
    batch_id = "BATCH-TEST-PURGE-20261208"
    shared_rep = ALLURE_REPORTS_DIR / batch_id
    shared_res = ALLURE_RESULTS_DIR / batch_id
    shared_off = ALLURE_OFFLINE_DIR / f"Allure离线报告_{batch_id}.html"
    created_paths = []
    try:
        tcs = []
        for i in range(1, 4):
            tc = TestCase(
                project_id=pid,
                module_name="批量删除测试",
                title=f"临时批量删除用例_{i}",
                expected_result="ok",
                script_code="def test_x(): assert True",
            )
            db.add(tc)
            db.flush()
            db.add(ScriptVersion(test_case_id=tc.id, version_no=1, change_source="manual_edit", script_code=tc.script_code))
            tcs.append(tc)

        shared_rep.mkdir(parents=True, exist_ok=True)
        (shared_rep / "index.html").write_text("<html>batch</html>", encoding="utf-8")
        shared_res.mkdir(parents=True, exist_ok=True)
        (shared_res / "a-result.json").write_text("{}", encoding="utf-8")
        shared_off.write_text("<html>offline</html>", encoding="utf-8")

        runs = []
        for idx, tc in enumerate(tcs, start=1):
            rc = f"RUN-TEST-PURGE-0{idx}"
            log_p = LOGS_DIR / f"{rc}.log"
            log_p.write_text("test log", encoding="utf-8")
            shot_dir = SCREENSHOTS_DIR / rc
            shot_dir.mkdir(parents=True, exist_ok=True)
            shot_f = shot_dir / "final.png"
            shot_f.write_bytes(b"png")
            gen_dir = GENERATED_TESTS_DIR / rc
            gen_dir.mkdir(parents=True, exist_ok=True)
            (gen_dir / "test_x.py").write_text("pass", encoding="utf-8")
            created_paths.append((rc, log_p, shot_dir, gen_dir))

            r = TestRun(
                project_id=pid,
                test_case_id=tc.id,
                batch_id=batch_id,
                run_code=rc,
                status="failed",
                failure_category="env_error",
                screenshots_json=json.dumps([str(shot_f)]),
                screenshots_exist=True,
                allure_results_dir=str(shared_res),
                allure_report_dir=str(shared_rep),
                allure_single_file_path=str(shared_off),
                allure_exists=True,
                allure_single_exists=True,
            )
            db.add(r)
            db.flush()
            db.add(TestLog(test_run_id=r.id, file_path=str(log_p), file_size_bytes=8, file_exists=True))
            db.add(HealingLog(test_run_id=r.id, failed_locator="#a", suggested_locator="#b", is_success=False))
            runs.append(r)

        db.commit()
        run_ids = [r.id for r in runs]
        case_ids = [t.id for t in tcs]
    finally:
        db.close()

    try:
        # 2. 先批量删除前 2 条执行记录 -> 共享批次目录仍有第 3 条引用，不应被误删；前 2 条独享物理产物必须已清
        res_del_runs = client.post(
            "/api/runs/batch-delete",
            json={"run_ids": run_ids[:2]},
            headers=auth_headers,
        ).json()
        assert res_del_runs["code"] == 0
        assert res_del_runs["data"]["deleted_count"] == 2
        assert res_del_runs["data"]["removed_artifacts"] >= 6

        for _, log_p, shot_dir, gen_dir in created_paths[:2]:
            assert not log_p.exists()
            assert not shot_dir.exists()
            assert not gen_dir.exists()
        assert shared_rep.exists() and shared_res.exists() and shared_off.exists()

        # 3. 批量删除全部 3 条测试用例 -> 连带清除第 3 条执行记录、所有 ScriptVersion 及空批次共享 Allure 目录
        res_del_cases = client.post(
            "/api/cases/batch-delete",
            json={"case_ids": case_ids},
            headers=auth_headers,
        ).json()
        assert res_del_cases["code"] == 0
        assert res_del_cases["data"]["deleted_case_count"] == 3
        assert res_del_cases["data"]["deleted_run_count"] == 1

        # 核验第 3 条独享产物与已清空的批次共享 Allure 产物均 100% 物理消失
        _, log3, shot3, gen3 = created_paths[2]
        assert not log3.exists() and not shot3.exists() and not gen3.exists()
        assert not shared_rep.exists() and not shared_res.exists() and not shared_off.exists()

        # 核验数据库零残留
        db2 = SessionLocal()
        try:
            assert db2.query(TestCase).filter(TestCase.project_id == pid).count() == 0
            assert db2.query(TestRun).filter(TestRun.project_id == pid).count() == 0
            assert db2.query(ScriptVersion).filter(ScriptVersion.test_case_id.in_(case_ids)).count() == 0
            assert db2.query(TestLog).filter(TestLog.test_run_id.in_(run_ids)).count() == 0
            assert db2.query(HealingLog).filter(HealingLog.test_run_id.in_(run_ids)).count() == 0
        finally:
            db2.close()
    finally:
        client.delete(f"/api/projects/{pid}", headers=auth_headers)

