"""2026-12-08 反馈包可交付性审查（R-08 ~ R-13）系统性框架加固专项自动化测试套件。"""

import io
import json
import sys
import zipfile
from pathlib import Path

import openpyxl
import pytest
from fastapi.testclient import TestClient

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.main import app
from app.database import SessionLocal
from app.models import Project, TestCase, TestRun, TestLog
from app.services.page_guard import is_captcha_target_case
from app.services.script_exporter import build_standalone_script, inspect_script_code
from app.services.test_runner import (
    ExecutionCoordinator,
    enforce_run_status_invariants,
    _pytest_finished_with_summary,
)
from app.services.export_packager import export_runs_table_bytes, build_feedback_zip
from app.config import ALLURE_RESULTS_DIR, LOGS_DIR, SCREENSHOTS_DIR


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c


@pytest.fixture(scope="module")
def auth_headers(client: TestClient):
    res = client.post("/api/auth/login", json={"username": "admin", "password": "123456"})
    assert res.status_code == 200 and res.json()["code"] == 0
    return {"Authorization": f"Bearer {res.json()['data']['token']}"}


def test_fh01_captcha_whitelist_precision_on_shopxo_cases():
    """验证 P1-5：废除过宽正则后，105153 批普通登录/注册/路由用例 0 误豁免，仅精准豁免真正的网关安全验证契约用例。"""
    # 必须命中豁免的 2 条网关安全验证专项用例
    assert is_captcha_target_case(
        "无验证Cookie冷启动首页-触发Nginx安全验证拦截",
        "访问首页触发 /__ngx_captcha/",
        {"related_urls": "GET https://d2.shopxo.vip/__ngx_captcha/?next=%2F"},
    ) is True
    assert is_captcha_target_case(
        "网关安全验证挑战与拼图接口 HTTP 200 及图像协议契约校验",
        "监听 /__ngx_captcha/challenge",
        {"related_urls": "POST /__ngx_captcha/challenge; GET /__ngx_captcha/puzzle?id=<id>"},
    ) is True

    # 绝不可误命中豁免的普通业务用例（原 105153 批误命中样例）
    normal_cases = [
        ("账号密码登录页-正确凭据与4位图形验证码正向登录成功", "GET /login.html; POST /user/login.html"),
        ("登录页三种认证方式Tab互斥切换验证", "GET /login.html"),
        ("首页未登录态顶部认证与第三方微信/QQ入口及路由校验", "GET /; GET /login.html"),
        ("无效简写路由 /user.html 与 /order.html Nginx HTTP 404 状态码契约校验", "GET /user.html; GET /order.html"),
        ("登录与注册图形验证码图片接口 HTTP 200 及图像渲染契约校验", "GET /user/userverifyentry/type/user_login.html"),
        ("注册页-多条件组合判定表（协议未勾选/验证码不足/全合规）提交控制", "GET /regster.html"),
    ]
    for title, rel in normal_cases:
        assert is_captcha_target_case(title, f"步骤涉及验证码接口与拦截：{title}", {"related_urls": rel}) is False, f"误豁免：{title}"


def test_fh02_state_machine_invariants_and_force_stop_protection():
    """验证 P0-2 / P1-6：终态不可逆、pytest 已自然结束时强制终止不得覆盖终态、env_blocked 强制同步 blocked。"""
    # 1. pytest 已输出终态摘要 -> 强制终止不可覆盖
    assert _pytest_finished_with_summary("===== 1 failed in 2.90s =====", rc=1, timed_out=False) is True
    assert _pytest_finished_with_summary("===== 1 passed in 1.15s =====", rc=0, timed_out=False) is True
    assert _pytest_finished_with_summary("collecting ... killed", rc=-1, timed_out=False) is False
    assert _pytest_finished_with_summary("===== 1 failed in 2.90s =====", rc=1, timed_out=True) is False

    # 2. 状态/归因不变量：env_blocked 必须收敛为 status='blocked' 且进度=0
    dummy = TestRun(status="failed", failure_category="env_blocked", progress_percent=100)
    enforce_run_status_invariants(dummy)
    assert dummy.status == "blocked"
    assert dummy.failure_category == "env_blocked"
    assert dummy.progress_percent == 0


def test_fh03_script_exporter_blocks_empty_shell_and_renders_real_filename():
    """验证 P0-3：禁止导出 0 个 test_* 函数的空壳脚本；合法脚本 docstring 必须渲染真实文件名。"""
    empty_tc = TestCase(id=999, module_name="M04", title="空壳测试", script_code="")
    assert inspect_script_code("")["test_func_count"] == 0
    with pytest.raises(ValueError, match="禁止导出空壳"):
        build_standalone_script(empty_tc, None, None, None, output_filename="test_run_demo.py")

    valid_code = """
import pytest
from playwright.sync_api import Page, expect

def test_real_case(page: Page, target_base_url: str):
    page.goto(target_base_url)
    expect(page.locator("#app")).to_be_visible()
    assert True
"""
    insp = inspect_script_code(valid_code)
    assert insp["valid_syntax"] is True and insp["test_func_count"] == 1 and insp["assert_count"] == 2

    valid_tc = TestCase(id=998, module_name="M04", title="真实脚本导出", script_code=valid_code)
    exported = build_standalone_script(valid_tc, None, None, None, output_filename="test_run_20261208_01.py")
    assert "pytest -p no:playwright test_run_20261208_01.py -v -s" in exported


def test_fh04_reconcile_batch_allure_db_and_feedback_zip_subset_alignment(client: TestClient, auth_headers: dict):
    """验证 P0-1 / P0-2 / P0-3 / P1-9 / P2-8 / P2-10 / P2-11：批次收尾对账 + 子集 Allure 对齐 + 00_索引.md + reproduce.md + 07表扩展 + 防空壳。"""
    p_res = client.post(
        "/api/projects",
        json={"name": "临时框架对账验收项目_20261208", "base_url": "https://example.com/", "health_check_path": "/user/index.html"},
        headers=auth_headers,
    ).json()
    pid = p_res["data"]["id"]

    batch_id = "BATCH-TEST-RECONCILE-20261208"
    suite_dir = ALLURE_RESULTS_DIR / batch_id
    suite_dir.mkdir(parents=True, exist_ok=True)
    zip_out = None

    db = SessionLocal()
    created_logs = []
    created_shots = []
    try:
        # 构造 3 条同批次用例：1 条真实 passed、1 条 blocked（无脚本+有拦截截图）、1 条被误标 cancelled 但 Allure 为 failed（测试自动对账回填！）
        valid_script = "from playwright.sync_api import Page\ndef test_ok(page: Page, target_base_url: str):\n    assert 1 == 1\n"
        tcs = []
        for i, sc in enumerate([valid_script, "", valid_script], start=1):
            tc = TestCase(project_id=pid, source_row_no=i + 1, module_name=f"M0{i}", title=f"对账用例_{i}", expected_result="ok", script_code=sc)
            db.add(tc)
            db.flush()
            tcs.append(tc)

        runs = []
        configs = [
            ("RUN-REC-01", "passed", "none", valid_script, 100, "passed"),
            ("RUN-REC-02", "blocked", "env_blocked", "", 0, "skipped"),
            ("RUN-REC-03", "cancelled", "none", valid_script, 0, "failed"),
        ]
        for idx, (rc, st, cat, sc, prog, al_st) in enumerate(configs):
            log_p = LOGS_DIR / f"{rc}.log"
            log_p.write_text(f"log for {rc}", encoding="utf-8")
            created_logs.append(log_p)

            shot_p = SCREENSHOTS_DIR / rc / "evidence.png"
            shot_p.parent.mkdir(parents=True, exist_ok=True)
            shot_p.write_bytes(b"\x89PNG\r\n\x1a\n")
            created_shots.append(shot_p.parent)

            r = TestRun(
                project_id=pid,
                test_case_id=tcs[idx].id,
                batch_id=batch_id,
                run_code=rc,
                status=st,
                failure_category=cat,
                progress_percent=prog,
                executed_script_code=sc,
                screenshots_json=json.dumps([str(shot_p)]),
                screenshots_exist=True,
                allure_results_dir=str(suite_dir),
            )
            db.add(r)
            db.flush()
            db.add(TestLog(test_run_id=r.id, file_path=str(log_p), file_size_bytes=12, file_exists=True))
            runs.append(r)

            # 写入对应 Allure result.json（带 run_code 标签）
            (suite_dir / f"{rc}-result.json").write_text(
                json.dumps(
                    {
                        "uuid": rc,
                        "name": tcs[idx].title,
                        "fullName": f"{rc}#{tcs[idx].title}",
                        "status": al_st,
                        "statusDetails": {"message": "normal assert fail" if al_st == "failed" else ""},
                        "stage": "finished",
                        "start": 1000,
                        "stop": 2000,
                        "labels": [{"name": "run_code", "value": rc}, {"name": "feature", "value": tcs[idx].module_name}],
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
        db.commit()

        # 1. 验证批次收尾 Allure → DB 自动对账：RUN-REC-03 从 cancelled 被自动回填为 failed！
        fixed = ExecutionCoordinator.reconcile_batch_allure_db(db, batch_id, suite_dir)
        assert fixed >= 1
        db.refresh(runs[2])
        assert runs[2].status == "failed"

        # 2. 验证 07 汇总表新增列与 blocked 进度 N/A
        tb_bytes, _, _ = export_runs_table_bytes(db, runs, fmt="xlsx")
        wb = openpyxl.load_workbook(io.BytesIO(tb_bytes))
        ws = wb.active
        hdrs = [ws.cell(1, c).value for c in range(1, ws.max_column + 1)]
        assert "是否真实执行" in hdrs and "断言数" in hdrs and "自愈轮次" in hdrs
        prog_col = hdrs.index("进度(%)") + 1
        real_col = hdrs.index("是否真实执行") + 1
        # 第 3 行是 RUN-REC-02 (blocked)
        assert ws.cell(3, real_col).value == "否"
        assert ws.cell(3, prog_col).value == "N/A"

        # 3. 验证精准子集打包（仅选前 2 条：RUN-REC-01 passed + RUN-REC-02 blocked）
        zip_out = build_feedback_zip(
            db,
            [runs[0].id, runs[1].id],
            options={
                "include_allure_offline": True,
                "include_test_log": True,
                "include_screenshots": True,
                "include_test_cases": False,
                "include_standalone_scripts": True,
                "include_scripts_diff": True,
                "include_summary_table": True,
            },
            pack_mode="selected",
            strict_reconcile=True,
        )
        with zipfile.ZipFile(zip_out, "r") as zf:
            names = zf.namelist()
            assert "00_索引.md" in names
            assert "reproduce.md" in names
            assert "README_反馈包说明.txt" in names
            # 04 未勾选不应出现
            assert not any(n.startswith("04_测试用例/") for n in names)
            # 05 仅导出 RUN-REC-01（绝不为 blocked 的 RUN-REC-02 导出空壳！）
            py_files = [n for n in names if n.startswith("05_独立可运行测试脚本/") and n.endswith(".py")]
            assert len(py_files) == 1 and "run_rec_01" in py_files[0]
            py_content = zf.read(py_files[0]).decode("utf-8")
            assert "test_run_rec_01.py" in py_content and "def test_ok" in py_content

            # 00_索引.md 必须披露全批次 3 条（入包 2、未入包 1）且对账 0 冲突
            idx_md = zf.read("00_索引.md").decode("utf-8")
            assert "一致（0 冲突）" in idx_md
            assert "| 3 | 2 | 1 |" in idx_md
            assert "入包 Allure 结果数 (`01_Allure离线报告`) | 2 |" in idx_md
    finally:
        db.close()
        import shutil
        shutil.rmtree(suite_dir, ignore_errors=True)
        for lp in created_logs:
            lp.unlink(missing_ok=True)
        for sp_dir in created_shots:
            shutil.rmtree(sp_dir, ignore_errors=True)
        if zip_out and zip_out.exists():
            zip_out.unlink(missing_ok=True)
        client.delete(f"/api/projects/{pid}", headers=auth_headers)


def test_fh05_same_origin_url_rewrite_and_local_captcha_skip(client, auth_headers):
    """验证 2026-12-11 本地靶场通用适配：异源 URL 自动同源重写 + 本地回环环境下公网网关盾专项用例自动 blocked/env_blocked。"""
    import uuid
    from app.models import HealingLog
    from app.services.page_guard import (
        extract_target_urls,
        is_anonymous_target_case,
        is_local_base_url,
        rewrite_text_urls_to_base,
        rewrite_url_to_base_origin,
    )
    from app.services.test_runner import execution_coordinator

    # 1. 同源 URL 重写与目标页提取 + 匿名上下文识别
    assert is_local_base_url("http://127.0.0.1:8088/") is True
    assert is_local_base_url("http://localhost:8088/user/index.html") is True
    assert is_local_base_url("https://d2.shopxo.vip/") is False
    assert is_anonymous_target_case("登录页-账号为空提交触发前端必填拦截提示") is True
    assert is_anonymous_target_case("个人中心首页资产概览展示", meta={"automation_feasibility": "需登录态(storage_state)"}) is False

    assert (
        rewrite_url_to_base_origin("https://d2.shopxo.vip/goods-294.html?from=home", "http://127.0.0.1:8088/")
        == "http://127.0.0.1:8088/goods-294.html?from=home"
    )
    rewritten_txt = rewrite_text_urls_to_base(
        "访问 https://d2.shopxo.vip/user/logininfo.html 并校验跳转 https://d2.shopxo.vip/cart.html",
        "http://127.0.0.1:8088/",
    )
    assert "d2.shopxo.vip" not in rewritten_txt
    assert "http://127.0.0.1:8088/user/logininfo.html" in rewritten_txt
    assert "http://127.0.0.1:8088/cart.html" in rewritten_txt

    extracted = extract_target_urls(
        base_url="http://127.0.0.1:8088/",
        related_urls="GET https://d2.shopxo.vip/user/index.html; POST https://d2.shopxo.vip/cart/save.html; GET https://d2.shopxo.vip/cart.html",
    )
    assert extracted == ["http://127.0.0.1:8088/user/index.html", "http://127.0.0.1:8088/cart.html"]

    # 2. 本地靶场执行公网网关盾专项用例（TC-M01-001）应直接标 blocked/env_blocked 且不启动浏览器
    p_res = client.post(
        "/api/projects",
        headers=auth_headers,
        json={"name": "FH05_本地靶场网关跳过校验", "base_url": "http://127.0.0.1:8088/", "timeout_sec": 15},
    )
    assert p_res.status_code == 200
    pid = p_res.json()["data"]["id"]
    db = SessionLocal()
    run_code = ""
    try:
        tc = TestCase(
            project_id=pid,
            module_name="M01 用户认证、会话与权限",
            title="无验证Cookie冷启动首页-触发Nginx安全验证拦截",
            natural_requirement="冷启动访问 https://d2.shopxo.vip/ 断言触发 /__ngx_captcha/",
            ai_recommend_json=json.dumps({"case_code": "TC-M01-001", "related_urls": "GET /__ngx_captcha/", "captcha_contract": True}),
            script_code="",
        )
        db.add(tc)
        db.flush()
        run_code = f"RUN-FH05-{uuid.uuid4().hex[:6].upper()}"
        r = TestRun(
            project_id=pid,
            test_case_id=tc.id,
            batch_id=run_code,
            run_code=run_code,
            status="pending",
            progress_percent=0,
        )
        db.add(r)
        db.commit()
        db.refresh(r)

        execution_coordinator._execute_single_run(db, r, run_code, None)
        db.refresh(r)
        assert r.status == "blocked"
        assert r.failure_category == "env_blocked"
        assert r.progress_percent == 0
        assert "本地测试靶场" in (r.ai_diagnosis or "")
        assert r.allure_results_dir and any(Path(r.allure_results_dir).glob("*-result.json"))
    finally:
        db.close()
        if run_code:
            import shutil
            shutil.rmtree(ALLURE_RESULTS_DIR / run_code, ignore_errors=True)
            log_file = LOGS_DIR / f"{run_code}.log"
            log_file.unlink(missing_ok=True)
        client.delete(f"/api/projects/{pid}", headers=auth_headers)


def test_fh06_storage_state_expiry_inspect_and_blocked_zip_dedup(client, auth_headers, tmp_path):
    """验证 2026-12-12 审查整改（H-02 / G-03 / G-04 / G-05 / G-02）：Cookie 过期预检、截图去重、synthetic_blocked 标签与零执行警告。"""
    import time
    import uuid
    import zipfile
    from app.services.page_guard import inspect_storage_state
    from app.services.export_packager import build_feedback_zip
    from app.services.test_runner import ExecutionCoordinator

    # 1. Cookie 过期 / 即将过期 / 有效静态预检
    expired_file = tmp_path / "expired.json"
    expired_file.write_text(
        json.dumps({"cookies": [{"name": "PHPSESSID", "domain": "127.0.0.1", "expires": time.time() - 7200}]}),
        encoding="utf-8",
    )
    info_exp = inspect_storage_state(str(expired_file), "http://127.0.0.1:8088/")
    assert info_exp["status"] == "expired" and info_exp["valid"] is False and "PHPSESSID" in info_exp["summary"]

    soon_file = tmp_path / "soon.json"
    soon_file.write_text(
        json.dumps({"cookies": [{"name": "PHPSESSID", "domain": "127.0.0.1", "expires": time.time() + 3600 * 6}]}),
        encoding="utf-8",
    )
    info_soon = inspect_storage_state(str(soon_file), "http://127.0.0.1:8088/")
    assert info_soon["status"] == "expiring_soon" and info_soon["valid"] is True

    valid_file = tmp_path / "valid.json"
    valid_file.write_text(
        json.dumps({"cookies": [{"name": "PHPSESSID", "domain": "127.0.0.1", "expires": time.time() + 3600 * 720}]}),
        encoding="utf-8",
    )
    info_ok = inspect_storage_state(str(valid_file), "http://127.0.0.1:8088/")
    assert info_ok["status"] == "valid" and info_ok["valid"] is True and info_ok["min_remaining_hours"] >= 700

    # 2. 验证 2 条同批 blocked 记录：synthetic_blocked 标签 + 截图 SHA-256 去重 + ZIP 命名含批次/条数 + 00_索引.md 零执行警告 + reproduce.md 如实披露过期
    p_res = client.post(
        "/api/projects",
        headers=auth_headers,
        json={"name": "FH06_过期会话与截图去重校验", "base_url": "http://127.0.0.1:8088/", "timeout_sec": 15},
    )
    pid = p_res.json()["data"]["id"]
    db = SessionLocal()
    batch_id = f"BATCH-FH06-{uuid.uuid4().hex[:6].upper()}"
    suite_dir = ALLURE_RESULTS_DIR / batch_id
    suite_dir.mkdir(parents=True, exist_ok=True)
    created_logs = []
    created_shots = []
    zip_out = None
    try:
        proj = db.query(Project).filter(Project.id == pid).first()
        proj.storage_state_path = str(expired_file)
        db.commit()

        runs = []
        same_png = b"\x89PNG\r\n\x1a\nIDENTICAL_BLOCKED_SHOT_DATA"
        for i in range(1, 3):
            tc = TestCase(project_id=pid, module_name="M01", title=f"FH06阻断用例{i}", natural_requirement="测试")
            db.add(tc)
            db.flush()
            rc = f"RUN-FH06-0{i}"
            lp = LOGS_DIR / f"{rc}.log"
            lp.write_text("blocked log", encoding="utf-8")
            created_logs.append(lp)
            sp = SCREENSHOTS_DIR / rc / "preflight_blocked.png"
            sp.parent.mkdir(parents=True, exist_ok=True)
            sp.write_bytes(same_png)
            created_shots.append(sp.parent)
            r = TestRun(
                project_id=pid,
                test_case_id=tc.id,
                batch_id=batch_id,
                run_code=rc,
                status="blocked",
                failure_category="env_blocked",
                progress_percent=0,
                screenshots_json=json.dumps([str(sp)]),
                screenshots_exist=True,
                allure_results_dir=str(suite_dir),
            )
            db.add(r)
            db.flush()
            db.add(TestLog(test_run_id=r.id, file_path=str(lp), file_size_bytes=11, file_exists=True))
            ExecutionCoordinator._write_synthetic_blocked_allure_result(
                suite_dir, r, tc, "cookie expired", screenshot_path=str(sp), attach_screenshot=(i == 1)
            )
            runs.append(r)
        db.commit()

        # 验证 Allure 结果携带 synthetic_blocked 标签且仅第 1 条附 PNG
        al_files = list(suite_dir.glob("*-result.json"))
        assert len(al_files) == 2
        att_counts = []
        for af in al_files:
            ad = json.loads(af.read_text(encoding="utf-8"))
            tag_vals = [lb.get("value") for lb in ad.get("labels", []) if lb.get("name") == "tag"]
            assert "synthetic_blocked" in tag_vals
            assert "[门禁拦截占位" in ad.get("statusDetails", {}).get("message", "")
            att_counts.append(len(ad.get("attachments", [])))
        assert sorted(att_counts) == [0, 1]

        zip_out = build_feedback_zip(
            db,
            [r.id for r in runs],
            options={
                "include_allure_offline": False,
                "include_test_log": True,
                "include_screenshots": True,
                "include_test_cases": False,
                "include_standalone_scripts": True,
                "include_scripts_diff": False,
                "include_summary_table": True,
            },
            pack_mode="selected",
            strict_reconcile=False,
        )
        assert batch_id in zip_out.name and "2条" in zip_out.name
        with zipfile.ZipFile(zip_out, "r") as zf:
            names = zf.namelist()
            shot_files = [n for n in names if n.startswith("03_页面截图/") and n.endswith(".png")]
            assert len(shot_files) == 1  # 两张完全相同的 preflight_blocked.png 已去重为 1 张！
            idx_md = zf.read("00_索引.md").decode("utf-8")
            assert "零真实执行警告" in idx_md
            rep_md = zf.read("reproduce.md").decode("utf-8")
            assert "已过期" in rep_md and "PHPSESSID" in rep_md
    finally:
        db.close()
        import shutil
        shutil.rmtree(suite_dir, ignore_errors=True)
        for lp in created_logs:
            lp.unlink(missing_ok=True)
        for sp_dir in created_shots:
            shutil.rmtree(sp_dir, ignore_errors=True)
        if zip_out and zip_out.exists():
            zip_out.unlink(missing_ok=True)
        client.delete(f"/api/projects/{pid}", headers=auth_headers)


def test_fh07_locator_relevance_anonymous_and_smart_runs_queue(client, auth_headers):
    """验证 2026-12-12 主链路打穿：按页精准匹配定位库不截断、匿名识别覆盖无短横线登录用例、AST 拦废弃 API、队列 running 置顶与批次总进度。"""
    import uuid
    from app.models import LocatorElement
    from app.services.ast_guard import validate_script_ast
    from app.services.locator_manager import match_project_locators
    from app.services.page_guard import is_anonymous_target_case

    # 1. 匿名上下文覆盖无短横线标题，且绝不误伤需登录态/个人中心用例
    assert is_anonymous_target_case("登录页错误密码提交返回服务端失败提示且禁止跳转") is True
    assert is_anonymous_target_case("登录页三种认证方式Tab互斥切换验证") is True
    assert is_anonymous_target_case("正向登录 POST 载荷、防缓存响应头与 user_info Cookie") is True
    assert is_anonymous_target_case("本地靶场新买家账号真实注册成功并自动登录进入用户中心闭环") is True
    assert is_anonymous_target_case("安全退出 /logout.html 会话销毁与受保护路由二次鉴权拦截校验") is True
    assert is_anonymous_target_case("已登录态脱敏昵称展示、双退出入口与跨Tab会话共享验证") is False
    assert is_anonymous_target_case("个人中心首页资产概览展示") is False
    assert is_anonymous_target_case("购物车商品加购与结算", meta={"automation_feasibility": "需登录态"}) is False

    # 2. AST Lint 必须拦截已废弃的 page.expect_navigation()
    bad_nav = "from playwright.sync_api import Page\ndef test_nav(page: Page):\n    with page.expect_navigation():\n        page.click('a')\n    assert True\n"
    ast_res = validate_script_ast(bad_nav, strict_playwright_lint=True)
    assert ast_res["safe"] is False and any("expect_navigation" in e for e in ast_res["errors"])

    # 3. 定位库超过 100 条时，目标页（如 /cart.html）位于末尾也必须排在前列，绝不被硬截断
    p_res = client.post(
        "/api/projects",
        headers=auth_headers,
        json={"name": "FH07_按页定位与智能队列验证", "base_url": "http://127.0.0.1:8088/", "timeout_sec": 15},
    )
    pid = p_res.json()["data"]["id"]
    db = SessionLocal()
    try:
        for i in range(110):
            db.add(
                LocatorElement(
                    project_id=pid,
                    page_name=f"AAA其他页{i:03d}",
                    page_url_pattern=f"/other-{i}.html",
                    element_name=f"无关按钮{i}",
                    locator_type="css",
                    locator_value=f"#other-{i}",
                )
            )
        db.add(
            LocatorElement(
                project_id=pid,
                page_name="ZZZ购物车页",
                page_url_pattern="/cart.html",
                element_name="购物车结算按钮",
                locator_type="css",
                locator_value="button.cart-checkout-btn",
            )
        )
        db.commit()

        matched = match_project_locators(
            db,
            pid,
            target_urls=["http://127.0.0.1:8088/cart.html"],
            module_name="M04 购物车",
            title="购物车结算按钮点击验证",
            max_items=30,
        )
        assert len(matched) == 30
        assert matched[0]["element_name"] == "购物车结算按钮"

        # 4. GET /api/runs 智能排序：running 永远置顶 + active_batch_summary 完整统计
        bid = f"BATCH-FH07-{uuid.uuid4().hex[:6].upper()}"
        tc = TestCase(project_id=pid, module_name="M04", title="FH07队列测试", natural_requirement="测试")
        db.add(tc)
        db.flush()
        for idx, st in enumerate(["passed", "running", "pending", "pending"], start=1):
            db.add(
                TestRun(
                    project_id=pid,
                    test_case_id=tc.id,
                    batch_id=bid,
                    run_code=f"RUN-FH07-0{idx}",
                    status=st,
                    progress_percent=100 if st == "passed" else (50 if st == "running" else 0),
                    duration_sec=5.0 if st == "passed" else 0.0,
                )
            )
        db.commit()

        r_api = client.get(f"/api/runs?project_id={pid}", headers=auth_headers)
        assert r_api.status_code == 200
        payload = r_api.json()["data"]
        statuses = [x["status"] for x in payload["items"]]
        assert statuses[0] == "running"
        assert statuses[1] == "passed"
        assert statuses[2:] == ["pending", "pending"]
        bs = payload["active_batch_summary"]
        assert bs and bs["batch_id"] == bid and bs["total"] == 4 and bs["completed"] == 1 and bs["passed"] == 1
    finally:
        db.close()
        client.delete(f"/api/projects/{pid}", headers=auth_headers)


def test_fh08_v38_universal_quality_speed_and_token_guards():
    """验证 V3.8（第 74–81 项决策）：混合选择器 Lint、AST 断言守恒防洗白护栏、日志防截断、定位自愈边界、物理证据制 blocked、独立导出内联 click_and_follow、读写分离分类及 Token 上下文蒸馏。"""
    import ast
    from app.services.ast_guard import validate_script_ast, validate_heal_patch_integrity
    from app.services.page_guard import detect_blocked_in_output
    from app.services.script_exporter import build_standalone_script
    from app.services.script_generator import compact_locators_for_prompt, compact_dom_for_prompt
    from app.services.test_runner import (
        _compact_pytest_output,
        _is_healable_locator_failure,
        _infer_fallback_category_when_not_blocked,
        is_stateful_write_case,
    )

    # 1. AST Lint 拦截非法混合 CSS / text= 逗号选择器，放行合法 .or_()
    bad_sel = (
        "from playwright.sync_api import Page, expect\n"
        "def test_bad_sel(page: Page, target_base_url: str):\n"
        "    page.goto(target_base_url)\n"
        '    expect(page.locator("div.goods-sale-price, text=缺货").first).to_be_visible()\n'
    )
    res_bad = validate_script_ast(bad_sel, strict_playwright_lint=True)
    assert res_bad["safe"] is False and any("非法混合选择器" in e for e in res_bad["errors"])

    good_sel = (
        "from playwright.sync_api import Page, expect\n"
        "from test_helpers import click_and_follow\n"
        "def test_good_sel(page: Page, target_base_url: str):\n"
        "    page.goto(target_base_url)\n"
        '    loc = page.locator("div.goods-sale-price").or_(page.get_by_text("缺货")).first\n'
        "    expect(loc).to_be_visible()\n"
        "    page = click_and_follow(page, loc)\n"
    )
    res_good = validate_script_ast(good_sel, strict_playwright_lint=True)
    assert res_good["safe"] is True, res_good["errors"]

    # 2. AST 断言守恒防洗白护栏：合法定位替换放行；删断言/降级业务断言/偷加 skip 或 except 一票否决
    old_script = (
        "import re\n"
        "from playwright.sync_api import Page, expect\n"
        "def test_demo(page: Page, target_base_url: str):\n"
        "    page.goto(target_base_url)\n"
        '    page.locator(".old-nav a").click()\n'
        '    expect(page).to_have_url(re.compile(r"/search"))\n'
        '    expect(page.locator(".price")).to_contain_text("88.00")\n'
        "    assert True or page.url != ''\n"
    )
    valid_heal = (
        "import re\n"
        "from playwright.sync_api import Page, expect\n"
        "from test_helpers import click_and_follow\n"
        "def test_demo(page: Page, target_base_url: str):\n"
        "    page.goto(target_base_url)\n"
        '    page = click_and_follow(page, page.locator(".new-nav a:visible").first)\n'
        '    expect(page).to_have_url(re.compile(r"/search"))\n'
        '    expect(page.locator(".price:visible").first).to_contain_text("88.00")\n'
        "    assert True or page.url != ''\n"
    )
    assert validate_heal_patch_integrity(old_script, valid_heal)["valid"] is True

    # 2a. 删减业务断言
    whitewash_drop = old_script.replace('    expect(page.locator(".price")).to_contain_text("88.00")\n', "")
    chk_drop = validate_heal_patch_integrity(old_script, whitewash_drop)
    assert chk_drop["valid"] is False and any("断言" in r for r in chk_drop["reasons"])

    # 2b. 将业务断言 to_contain_text 降级为纯 to_be_visible
    whitewash_downgrade = old_script.replace('to_contain_text("88.00")', "to_be_visible()")
    chk_dg = validate_heal_patch_integrity(old_script, whitewash_downgrade)
    assert chk_dg["valid"] is False and any("核心业务断言" in r for r in chk_dg["reasons"])

    # 2c. 偷加 try/except 吞异常
    whitewash_except = (
        "import re\n"
        "from playwright.sync_api import Page, expect\n"
        "def test_demo(page: Page, target_base_url: str):\n"
        "    page.goto(target_base_url)\n"
        "    try:\n"
        '        expect(page).to_have_url(re.compile(r"/search"))\n'
        '        expect(page.locator(".price")).to_contain_text("88.00")\n'
        "        assert True or page.url != ''\n"
        "    except Exception:\n"
        "        pass\n"
    )
    chk_exc = validate_heal_patch_integrity(old_script, whitewash_except)
    assert chk_exc["valid"] is False and any("except" in r for r in chk_exc["reasons"])

    # 3. 定位自愈精准放行 vs 业务断言严防洗白
    assert _is_healable_locator_failure("AssertionError: Locator expected to be visible\nError: element(s) not found", False) is True
    assert _is_healable_locator_failure("Error: strict mode violation: locator('a') resolved to 2 elements", False) is True
    assert _is_healable_locator_failure("Actual value: hidden\nCall log: waiting for locator", False) is True
    assert _is_healable_locator_failure("AssertionError: Page URL expected to be '/search'\nActual value: '/'", False) is False
    assert _is_healable_locator_failure("AssertionError: Locator expected to contain text '88.00'\nActual value: '264.00'", False) is False
    assert _is_healable_locator_failure("Error: element(s) not found", True) is False  # 硬超时不触发自愈

    # 4. 日志保真折叠超长 Aria snapshot，保留头部真实 AssertionError 不被截丢
    huge_aria = "=== FAILURES ===\nE   AssertionError: REAL_ROOT_CAUSE_PRICE_MISMATCH\nAria snapshot:\n" + (
        "E     - link \"商品卡片噪声文字\":\n" * 600
    ) + "\n=== 1 failed in 10.0s ===\n"
    compacted = _compact_pytest_output(huge_aria, max_chars=4000)
    assert "REAL_ROOT_CAUSE_PRICE_MISMATCH" in compacted
    assert "1 failed in 10.0s" in compacted
    assert len(compacted) <= 4200

    # 5. 物理证据制 blocked 判定：普通 AI 解释提到“安全验证”绝不误杀，仅真实物理标记才命中
    assert detect_blocked_in_output("TimeoutError: waiting for /goods/specdetail.html; 无法确认是否被安全验证替换")[0] is False
    assert detect_blocked_in_output("SKIPPED [ENV_BLOCKED] URL 命中安全验证拦截路径：/__ngx_captcha/")[0] is True
    assert _infer_fallback_category_when_not_blocked("Error: element(s) not found") == "locator_doc_error"

    # 6. 独立导出脚本自动去重 from test_helpers import click_and_follow 并内联完整定义，语法 100% 合法
    fake_case = TestCase(module_name="M02", title="新标签页导出校验", script_code=good_sel)
    standalone = build_standalone_script(fake_case, output_filename="test_click_follow.py")
    assert "def click_and_follow(" in standalone
    assert "from test_helpers import" not in standalone
    ast.parse(standalone)

    # 7. 读写智能分离分类器准确性校验
    assert is_stateful_write_case("首页顶部主导航栏展示与可达性", "") is False
    assert is_stateful_write_case("搜索框输入关键词筛选排序验证", "") is False
    assert is_stateful_write_case("个人中心关联业务页只读可达性验证", "") is False
    assert is_stateful_write_case("找回密码页-必填账号前端校验拦截", "") is False
    assert is_stateful_write_case("单规格商品(goods-99)加入购物车后列表展示", "") is True
    assert is_stateful_write_case("购物车点击删除确认移除商品", "") is True
    assert is_stateful_write_case("本地收货地址真实新增编辑删除全CRUD闭环", "") is True
    assert is_stateful_write_case("安全退出 /logout.html 会话销毁校验", "") is True

    # 8. Token 上下文蒸馏压缩效果与关键行为属性保留验证
    raw_locs = [
        {
            "id": i,
            "page_name": f"页面{i}",
            "page_url_pattern": f"/p{i}.html",
            "element_name": f"元素{i}",
            "locator_type": "css",
            "locator_value": f".btn-{i}",
            "description": "描述说明" * 25,
            "source_file": "ShopXO本地靶场_定位元素库_v1.0.xlsx",
            "source_row_no": i + 2,
        }
        for i in range(100)
    ]
    c_locs = compact_locators_for_prompt(raw_locs, max_items=30)
    assert len(c_locs) == 30
    assert len(json.dumps(c_locs, ensure_ascii=False)) < len(json.dumps(raw_locs, ensure_ascii=False)) * 0.25

    raw_dom = [
        {
            "tag": "a",
            "id": "",
            "testid": "",
            "name": "",
            "type": "",
            "placeholder": "",
            "aria_label": "",
            "role": "",
            "text": f"热搜词{i}",
            "href": f"/search/wd/{i}.html",
            "target": "_blank" if i == 0 else "",
            "visible": False if i == 1 else True,
            "in_iframe": True if i == 2 else False,
            "frame_url": "/useraddress/saveinfo.html" if i == 2 else "",
            "suggested_locator": f'get_by_role("link", name="热搜词{i}")',
        }
        for i in range(100)
    ]
    c_dom = compact_dom_for_prompt(raw_dom, max_items=45, ctx_text="热搜词0 热搜词1 热搜词2")
    assert len(c_dom) == 45
    assert len(json.dumps(c_dom, ensure_ascii=False)) < len(json.dumps(raw_dom, ensure_ascii=False)) * 0.35
    assert any(e.get("target") == "_blank" for e in c_dom)
    assert any(e.get("visible") is False for e in c_dom)
    assert any(e.get("in_iframe") is True for e in c_dom)


def test_fh09_locators_batch_delete_and_clear(client, auth_headers):
    """验证定位元素库批量删除与一键清空项目元素接口（含 script_stale 联动与零误删其他项目）。"""
    p_res = client.post(
        "/api/projects",
        headers=auth_headers,
        json={"name": "FH09_定位库批量删除与清空验证", "base_url": "http://127.0.0.1:8088/", "timeout_sec": 15},
    )
    pid = p_res.json()["data"]["id"]
    try:
        created_ids = []
        for i in range(4):
            r = client.post(
                "/api/locators",
                headers=auth_headers,
                json={
                    "project_id": pid,
                    "page_name": "测试页",
                    "page_url_pattern": "/demo",
                    "element_name": f"按钮{i}",
                    "locator_type": "css",
                    "locator_value": f".btn-{i}",
                },
            )
            assert r.status_code == 200
            created_ids.append(r.json()["data"]["id"])

        # 批量删除前 2 条
        r_bd = client.post(
            "/api/locators/batch-delete",
            headers=auth_headers,
            json={"locator_ids": created_ids[:2]},
        )
        assert r_bd.status_code == 200 and r_bd.json()["data"]["deleted_count"] == 2
        left = client.get(f"/api/locators?project_id={pid}", headers=auth_headers).json()["data"]
        assert len(left) == 2

        # 一键清空剩余 2 条
        r_clr = client.delete(f"/api/locators/clear?project_id={pid}", headers=auth_headers)
        assert r_clr.status_code == 200 and r_clr.json()["data"]["deleted_count"] == 2
        left2 = client.get(f"/api/locators?project_id={pid}", headers=auth_headers).json()["data"]
        assert len(left2) == 0
    finally:
        client.delete(f"/api/projects/{pid}", headers=auth_headers)


def test_fh10_m1_d1_dom_heuristics_redirect_and_locator_anchors(client, auth_headers, monkeypatch):
    """验证 V3.9 M1 & D1：DOM 通用启发式采集与重定向标注、定位库通用前置锚点保留、script_generator 302 剥离与负缓存。"""
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from app.models import LocatorElement
    from app.services.dom_extractor import probe_urls_dom
    from app.services.locator_manager import match_project_locators
    from app.services import script_generator as sg

    # 1. 真机 Chromium 探测临时本地 HTTPServer：校验通用启发式字段、可见副本计数、点击展开与 302 重定向标注
    html_home = """<!doctype html>
<html><head><title>通用测试首页</title><style>.hidden-box{display:none}</style></head>
<body>
  <div class="nav-wrap">
    <button type="button" aria-expanded="false">更多分类</button>
    <div class="hidden-box">
      <a href="/sub">隐藏子链接</a>
    </div>
  </div>
  <div style="cursor:pointer" data-action="quick-buy">快捷购买</div>
  <a href="/dup" class="dup-link" style="display:none">重复入口</a>
  <a href="/dup" class="dup-link">重复入口</a>
</body></html>"""

    class _MockHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/protected":
                self.send_response(302)
                self.send_header("Location", "/")
                self.end_headers()
                return
            body = html_home.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format, *args):
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), _MockHandler)
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        base_http = f"http://127.0.0.1:{port}"
        dom_res = probe_urls_dom([f"{base_http}/", f"{base_http}/protected"], timeout_sec=15)
        pages = dom_res.get("pages") or []
        assert len(pages) == 2
        home_page = next(p for p in pages if p["requested_url"].endswith("/"))
        prot_page = next(p for p in pages if p["requested_url"].endswith("/protected"))
        assert home_page["redirected"] is False
        assert prot_page["redirected"] is True
        assert prot_page["redirect_target"].rstrip("/") == base_http

        home_els = [e for e in (dom_res.get("elements") or []) if e.get("requested_url") == f"{base_http}/"]
        assert any(e.get("text") == "快捷购买" for e in home_els)
        assert any(e.get("expand_by") == "click" for e in home_els)
        assert any(
            e.get("text") == "隐藏子链接"
            and isinstance(e.get("reveal_trigger_hint"), dict)
            and "更多分类" in e["reveal_trigger_hint"].get("text", "")
            for e in home_els
        )
        assert any(
            e.get("text") == "重复入口" and e.get("dup_total", 0) >= 2 and e.get("has_hidden_ahead") is True
            for e in home_els
        )
    finally:
        server.shutdown()
        server.server_close()

    # 2. 有状态写用例保留 Top 8~10 条项目通用前置锚点 + 3. script_generator 剥离 302 DOM 并写负缓存
    p_res = client.post(
        "/api/projects",
        headers=auth_headers,
        json={"name": "FH10_M1_D1验证项目", "base_url": "http://127.0.0.1:8088/", "timeout_sec": 15},
    )
    pid = p_res.json()["data"]["id"]
    db = SessionLocal()
    try:
        # 注入 10 条根路径/通用入口锚点 + 40 条其他页定位器，验证 budget=30 时保留 >=8 条前置锚点
        for i in range(10):
            db.add(
                LocatorElement(
                    project_id=pid,
                    page_name="首页",
                    page_url_pattern="/",
                    element_name=f"导航入口{i}",
                    locator_type="css",
                    locator_value=f".nav-entry-{i}",
                )
            )
        for i in range(40):
            db.add(
                LocatorElement(
                    project_id=pid,
                    page_name="结算页",
                    page_url_pattern="/checkout.html",
                    element_name=f"结算字段{i}",
                    locator_type="css",
                    locator_value=f".checkout-field-{i}",
                )
            )
        db.commit()

        proj = db.query(Project).filter(Project.id == pid).first()
        matched_write = match_project_locators(
            db,
            pid,
            target_urls=["http://127.0.0.1:8088/checkout.html"],
            module_name="结算",
            title="提交下单流程验证",
            requirement="从首页选择商品加购后进入 /checkout.html 提交下单",
            max_items=30,
            is_stateful_write=True,
        )
        assert len(matched_write) == 30
        anchor_hits = [m for m in matched_write if m["page_url_pattern"] == "/"]
        assert 8 <= len(anchor_hits) <= 10

        # 验证 script_generator 遇到 redirected=True 时剥离误采 DOM、写负缓存并注入 redirect_warnings
        captured_prompts = []

        class _FakeProvider:
            def chat_json(self, system_prompt, user_prompt, task_kind="", context=None, log_cb=None):
                captured_prompts.append(json.loads(user_prompt))
                return {
                    "structured_case": {
                        "module_name": "结算",
                        "title": "重定向剥离校验",
                        "preconditions": "未满足前置",
                        "steps": [{"step_no": 1, "action": "先前置造数", "expected": "成功"}],
                        "expected_result": "跳转成功",
                    },
                    "script_code": (
                        "from playwright.sync_api import Page, expect\n"
                        "def test_redirect_clean(page: Page, target_base_url: str):\n"
                        "    page.goto(target_base_url)\n"
                        "    expect(page.locator('body')).to_be_visible()\n"
                    ),
                    "mode": "mock_offline",
                }

        def _fake_probe(*args, **kwargs):
            return {
                "is_blocked": False,
                "blocked_reason": "",
                "compression_ratio_percent": 50.0,
                "pages": [
                    {
                        "requested_url": "http://127.0.0.1:8088/checkout.html",
                        "final_url": "http://127.0.0.1:8088/",
                        "redirected": True,
                        "redirect_target": "http://127.0.0.1:8088/",
                        "title": "首页",
                        "is_blocked": False,
                    }
                ],
                "elements": [
                    {
                        "tag": "a",
                        "text": "误采首页元素",
                        "requested_url": "http://127.0.0.1:8088/checkout.html",
                        "redirected": True,
                        "redirect_target": "http://127.0.0.1:8088/",
                        "visible": True,
                        "suggested_locator": "locator('.wrong-home')",
                    }
                ],
            }

        monkeypatch.setattr(sg, "probe_urls_dom", _fake_probe)
        monkeypatch.setattr(sg, "get_active_llm_provider", lambda _db: (_FakeProvider(), None))

        dom_cache = {}
        gen_out = sg.generate_case_and_script(
            db=db,
            project=proj,
            requirement="前置条件：进入 /checkout.html 验证结算",
            title="结算页重定向负缓存测试",
            module_name="结算",
            dom_cache=dom_cache,
        )
        assert gen_out["dom_meta"]["element_count"] == 0
        assert len(gen_out["dom_meta"]["redirect_warnings"]) == 1
        assert len(captured_prompts) == 1
        assert captured_prompts[0]["realtime_dom_elements"] == []
        assert len(captured_prompts[0]["redirect_warnings"]) == 1
        neg_cache_entry = dom_cache.get(("http://127.0.0.1:8088/checkout.html", False))
        assert neg_cache_entry is not None and neg_cache_entry["redirected"] is True and neg_cache_entry["elements"] == []
    finally:
        db.close()
        client.delete(f"/api/projects/{pid}", headers=auth_headers)


def test_fh10_m2_d2_page_guard_ast_guard_and_exporter(monkeypatch):
    """验证 V3.9 M2 & D2：匿名 preconditions、extract_target_urls/extract_api_endpoints、AST Lint 规则6/7、防洗白4漏洞封堵、AST 独立导出。"""
    import ast
    import inspect
    from app.models import HealingLog
    from app.services.page_guard import (
        CONFTEST_PAGE_GUARD_SNIPPET,
        extract_api_endpoints,
        extract_target_urls,
        is_anonymous_target_case,
    )
    from app.services.ast_guard import validate_heal_patch_integrity, validate_script_ast
    from app.services.script_exporter import build_standalone_script

    # 1. page_guard: preconditions 识别未登录态（含否定词与单行分号截断）；已登录态继续排除
    assert is_anonymous_target_case("访客访问测试", "", meta={"preconditions": "未登录态（空白无Cookie上下文）"}) is True
    assert is_anonymous_target_case("访客访问测试", "前置条件：未登录态访问注册页") is True
    assert is_anonymous_target_case(
        "访客访问受保护页",
        "",
        meta={"preconditions": "未登录态（不依赖已登录态/不使用 storage_state）"},
    ) is True
    assert is_anonymous_target_case(
        "受保护页拦截跳转",
        "前置条件：未登录态访问受保护页；预期结果：拦截跳转到登录页而非已登录态首页",
    ) is True
    assert is_anonymous_target_case("用户资产查看", "", meta={"preconditions": "已登录态（storage_state）"}) is False

    # 2. extract_target_urls 签名不变 + POST 后回退前置页；extract_api_endpoints 提取写接口
    sig = inspect.signature(extract_target_urls)
    assert list(sig.parameters.keys()) == ["base_url", "related_urls", "requirement", "max_urls"]
    urls = extract_target_urls(
        base_url="http://127.0.0.1:8088/",
        related_urls="POST /cart/save.html",
        requirement="前置条件：打开 /goods-1.html 点击加购按钮\n步骤：监听接口",
    )
    assert urls == ["http://127.0.0.1:8088/goods-1.html"]
    eps = extract_api_endpoints(
        base_url="http://127.0.0.1:8088/",
        related_urls="GET /goods-1.html; POST /cart/save.html",
        requirement="触发 DELETE /cart/delete.html",
    )
    assert "http://127.0.0.1:8088/cart/save.html" in eps
    assert "http://127.0.0.1:8088/cart/delete.html" in eps
    assert all("goods-1.html" not in ep for ep in eps)
    # 2b. 从 requirement 提取 GET 页时过滤 POST 接口且按 前置条件 -> 步骤 -> 测试数据 优先级提取
    urls_prio = extract_target_urls(
        base_url="http://127.0.0.1:8088/",
        related_urls="",
        requirement=(
            "前置条件：访问 /goods-10.html 完成前置查看；\n"
            "步骤：点击加购触发 POST /cart/save.html，再打开 /cart.html 确认；\n"
            "测试数据：接口=/api/noise.html；辅助页面=/extra.html"
        ),
        max_urls=2,
    )
    assert urls_prio == [
        "http://127.0.0.1:8088/goods-10.html",
        "http://127.0.0.1:8088/cart.html",
    ]
    assert all("save.html" not in u and "noise.html" not in u for u in urls_prio)

    # 3. CONFTEST 助手契约：click_and_follow 禁止静默 .first 或 force=True；提供 visible_first 与 get_test_credentials
    click_helper_block = CONFTEST_PAGE_GUARD_SNIPPET.split("def click_and_follow")[1].split("def visible_first")[0]
    assert ".first" not in click_helper_block and "force=True" not in click_helper_block
    helper_ns = {"os": __import__("os"), "re": __import__("re")}
    exec(compile(CONFTEST_PAGE_GUARD_SNIPPET, "<page_guard_snippet>", "exec"), helper_ns)
    monkeypatch.setenv("TARGET_TEST_USER", "u_demo")
    monkeypatch.setenv("TARGET_TEST_PASSWORD", "p_demo")
    assert helper_ns["get_test_credentials"]() == ("u_demo", "p_demo")
    assert callable(helper_ns["visible_first"])

    # 4. AST Lint 规则 6（expect_response 包裹 page.request 死锁）与规则 7（try/except ImportError）
    bad_r6 = (
        "from playwright.sync_api import Page, expect\n"
        "def test_r6(page: Page, target_base_url: str):\n"
        "    with page.expect_response('**/api/x'):\n"
        "        page.request.post(target_base_url + '/api/x')\n"
        "    expect(page.locator('body')).to_be_visible()\n"
    )
    res_r6 = validate_script_ast(bad_r6, strict_playwright_lint=True)
    assert res_r6["safe"] is False and any("expect_response" in e for e in res_r6["errors"])

    bad_r7 = (
        "from playwright.sync_api import Page, expect\n"
        "try:\n"
        "    from test_helpers import click_and_follow\n"
        "except ImportError:\n"
        "    click_and_follow = None\n"
        "def test_r7(page: Page, target_base_url: str):\n"
        "    page.goto(target_base_url)\n"
        "    expect(page.locator('body')).to_be_visible()\n"
    )
    res_r7 = validate_script_ast(bad_r7, strict_playwright_lint=True)
    assert res_r7["safe"] is False and any("try/except" in e for e in res_r7["errors"])

    # 4b. AST Lint 规则 8：拦截嵌套函数内未传参/未声明 nonlocal 直接对 page 赋值的 UnboundLocalError 风险，放行传参返回
    bad_r8 = (
        "from playwright.sync_api import Page, expect\n"
        "from test_helpers import click_and_follow\n"
        "def test_r8_bad(page: Page, target_base_url: str):\n"
        "    def _step():\n"
        "        page = click_and_follow(page, page.locator('a'))\n"
        "    _step()\n"
        "    expect(page.locator('body')).to_be_visible()\n"
    )
    res_r8_bad = validate_script_ast(bad_r8, strict_playwright_lint=True)
    assert res_r8_bad["safe"] is False and any("UnboundLocalError" in e for e in res_r8_bad["errors"])

    good_r8 = (
        "from playwright.sync_api import Page, expect\n"
        "from test_helpers import click_and_follow\n"
        "def test_r8_good(page: Page, target_base_url: str):\n"
        "    def _step(pg) -> Page:\n"
        "        return click_and_follow(pg, pg.locator('a'))\n"
        "    page = _step(page)\n"
        "    expect(page.locator('body')).to_be_visible()\n"
    )
    res_r8_good = validate_script_ast(good_r8, strict_playwright_lint=True)
    assert res_r8_good["safe"] is True, res_r8_good["errors"]

    # 5. validate_heal_patch_integrity 封堵 4 类绕过漏洞
    base_script = (
        "import re\n"
        "from playwright.sync_api import Page, expect\n"
        "def test_guard(page: Page, target_base_url: str):\n"
        "    page.goto(target_base_url)\n"
        '    expect(page).to_have_url(re.compile(r"/checkout"))\n'
        '    expect(page.locator(".price")).to_contain_text("99.00")\n'
        '    assert page.locator(".count").inner_text() == "1"\n'
    )
    # 5a. 空串断言降级
    patch_empty = base_script.replace('to_contain_text("99.00")', 'to_contain_text("")')
    assert validate_heal_patch_integrity(base_script, patch_empty)["valid"] is False
    # 5b. 恒真正则降级
    patch_regex = base_script.replace('re.compile(r"/checkout")', 're.compile(r".*")')
    assert validate_heal_patch_integrity(base_script, patch_regex)["valid"] is False
    # 5c. 常量恒真 assert（1 == 1 / True or ...）
    patch_const1 = base_script.replace('page.locator(".count").inner_text() == "1"', "1 == 1")
    assert validate_heal_patch_integrity(base_script, patch_const1)["valid"] is False
    patch_const2 = base_script.replace('page.locator(".count").inner_text() == "1"', "True or page.url == ''")
    assert validate_heal_patch_integrity(base_script, patch_const2)["valid"] is False
    # 5d. 将断言移入新增 if 条件分支（含 if False:）
    patch_if = (
        "import re\n"
        "from playwright.sync_api import Page, expect\n"
        "def test_guard(page: Page, target_base_url: str):\n"
        "    page.goto(target_base_url)\n"
        '    expect(page).to_have_url(re.compile(r"/checkout"))\n'
        "    if False:\n"
        '        expect(page.locator(".price")).to_contain_text("99.00")\n'
        '    assert page.locator(".count").inner_text() == "1"\n'
    )
    assert validate_heal_patch_integrity(base_script, patch_if)["valid"] is False
    # 5e. 死函数转移断言（def _dead_asserts(page): 未被 test_* 调用）
    patch_dead_fn = (
        "import re\n"
        "from playwright.sync_api import Page, expect\n"
        "def _dead_asserts(page):\n"
        '    expect(page).to_have_url(re.compile(r"/checkout"))\n'
        '    expect(page.locator(".price")).to_contain_text("99.00")\n'
        '    assert page.locator(".count").inner_text() == "1"\n'
        "def test_guard(page: Page, target_base_url: str):\n"
        "    page.goto(target_base_url)\n"
    )
    assert validate_heal_patch_integrity(base_script, patch_dead_fn)["valid"] is False
    # 5f. 可空/分组恒通配正则（(?:.*) 与 a|）
    patch_group_re = base_script.replace('re.compile(r"/checkout")', 're.compile(r"(?:.*)")')
    assert validate_heal_patch_integrity(base_script, patch_group_re)["valid"] is False
    patch_empty_alt_re = base_script.replace('re.compile(r"/checkout")', 're.compile(r"a|")')
    assert validate_heal_patch_integrity(base_script, patch_empty_alt_re)["valid"] is False
    # 5g. 纯内置常量调用恒真（assert bool("ok") / assert len("a") > 0）
    patch_bool_const = base_script.replace('page.locator(".count").inner_text() == "1"', 'bool("ok")')
    assert validate_heal_patch_integrity(base_script, patch_bool_const)["valid"] is False
    patch_len_const = base_script.replace('page.locator(".count").inner_text() == "1"', 'len("a") > 0')
    assert validate_heal_patch_integrity(base_script, patch_len_const)["valid"] is False

    # 6. script_exporter AST 级剥离多行括号导入、别名、try/except ImportError 与内联全部新助手
    complex_script = (
        "from playwright.sync_api import (\n"
        "    Page,\n"
        "    expect,\n"
        ")\n"
        "try:\n"
        "    from test_helpers import (\n"
        "        click_and_follow as caf,\n"
        "        visible_first,\n"
        "        get_test_credentials as get_creds,\n"
        "    )\n"
        "except ImportError:\n"
        "    pass\n"
        "def test_export_ast(page: Page, target_base_url: str):\n"
        "    if True:\n"
        "        from test_helpers import assert_page_not_blocked\n"
        "    u, p = get_creds()\n"
        "    page.goto(target_base_url)\n"
        "    page = caf(page, visible_first(page.locator('a')))\n"
        "    expect(page.locator('body')).to_be_visible()\n"
    )
    fake_case = TestCase(id=9999, module_name="M01", title="AST导出测试", script_code=complex_script)
    exported = build_standalone_script(fake_case, output_filename="test_fh10_export.py")
    assert "from test_helpers" not in exported
    assert "caf = click_and_follow" in exported
    assert "get_creds = get_test_credentials" in exported
    assert "def click_and_follow(" in exported
    assert "def visible_first(" in exported
    assert "def get_test_credentials(" in exported
    ast.parse(exported)

    # 6b. script_exporter 安全转义含三引号的 title/module_name 与多行 doc_revision_advice/heal_reason
    tricky_case = TestCase(
        id=9998,
        module_name='M02"""模块',
        title='测试"""导出\n换行标题',
        script_code=complex_script,
    )
    tricky_hlog = HealingLog(
        failed_locator=".old-btn",
        suggested_locator=".new-btn",
        heal_reason="第一行自愈原因\n第二行补充说明",
        doc_revision_advice="第1条修订\n第2条修订",
        is_success=True,
    )
    exported_tricky = build_standalone_script(
        tricky_case,
        healing_log=tricky_hlog,
        output_filename='test_tricky"""name.py',
    )
    assert "# - 自愈原因：第一行自愈原因" in exported_tricky
    assert "#   第二行补充说明" in exported_tricky
    assert "# - 原文档修订建议：第1条修订" in exported_tricky
    assert "#   第2条修订" in exported_tricky
    ast.parse(exported_tricky)


def test_fh10_m3_stateful_write_healable_and_two_round_heal(client, auth_headers, monkeypatch):
    """验证 V3.9 M3：is_stateful_write_case 通用写/降权只读、_is_healable_locator_failure 收窄、匿名自愈上下文与 2 轮渐进自愈双重守恒。"""
    import uuid
    from app.services import test_runner as tr
    from app.services.script_generator import is_stateful_write_case
    from app.services.test_runner import _is_healable_locator_failure

    # 1. is_stateful_write_case 通用写识别 + 只读覆盖降权 + 普通 GET 路径不误判
    assert is_stateful_write_case("订单操作", "步骤：调用 POST /api/orders 提交", meta={"related_urls": ""}) is True
    assert is_stateful_write_case("列表条目清理", "步骤：点击删除确认移除条目", meta={}) is True
    # 标题含只读覆盖词，但 requirement / related_urls 含写特征 -> 绝不降为只读
    assert is_stateful_write_case(
        "空值提交前端校验拦截",
        "前置条件：需前置造数加入购物车",
        meta={"related_urls": "POST /api/cart/add"},
    ) is True
    assert is_stateful_write_case("只读验证", "前置条件：先收藏一个商品", meta={}) is True
    # 普通 GET /cart.html 不应因旧路径字面量被误判为有状态写
    assert is_stateful_write_case("空页面展示", "打开页面查看列表空状态", meta={"related_urls": "GET /cart.html"}) is False
    # 标题与正文均无写特征 -> 判为只读
    assert is_stateful_write_case("首页只读可达性", "步骤：打开首页校验标题；数据清理：无残留", meta={"related_urls": "GET /"}) is False

    # 2. _is_healable_locator_failure 排除纯 expect_response/wait_for_url/wait_for_load_state 超时，放行 locator 源超时
    assert _is_healable_locator_failure("TimeoutError: Page.expect_response: Timeout 15000ms exceeded waiting for event \"response\"", False) is False
    assert _is_healable_locator_failure("TimeoutError: Page.wait_for_url: Timeout 15000ms exceeded waiting for navigation", False) is False
    assert _is_healable_locator_failure("TimeoutError: Page.wait_for_load_state: Timeout 15000ms exceeded", False) is False
    assert _is_healable_locator_failure("TimeoutError: Locator.click: Timeout 15000ms exceeded.\nCall log:\n  - waiting for locator('#btn')", False) is True

    # 3. _attempt_self_heal：验证匿名上下文传递 + 第2轮渐进触发 + 双重防洗白拦截累积删断言
    p_res = client.post(
        "/api/projects",
        headers=auth_headers,
        json={"name": "FH10_M3_自愈验证项目", "base_url": "http://127.0.0.1:8088/", "storage_state_path": "fake_state.json"},
    )
    pid = p_res.json()["data"]["id"]
    db = SessionLocal()
    try:
        proj = db.query(Project).filter(Project.id == pid).first()
        tc = TestCase(
            project_id=pid,
            module_name="M01",
            title="未登录态-登录弹窗两步自愈校验",
            natural_requirement="未登录态打开首页点击登录校验提示",
            ai_recommend_json=json.dumps({"related_urls": "GET /", "preconditions": "未登录态"}, ensure_ascii=False),
        )
        db.add(tc)
        db.flush()
        run = TestRun(
            project_id=pid,
            test_case_id=tc.id,
            batch_id=f"BATCH-FH10-{uuid.uuid4().hex[:6]}",
            run_code=f"RUN-FH10-{uuid.uuid4().hex[:6]}",
            status="running",
        )
        db.add(run)
        db.commit()
        db.refresh(run)

        orig_script = (
            "from playwright.sync_api import Page, expect\n"
            "def test_heal_two_rounds(page: Page, target_base_url: str):\n"
            "    page.goto(target_base_url)\n"
            "    page.locator('#old-step1').click()\n"
            "    page.locator('#old-step2').click()\n"
            "    expect(page.locator('#msg')).to_contain_text('成功')\n"
            "    expect(page.locator('#badge')).to_have_text('1')\n"
        )
        round1_script = orig_script.replace("#old-step1", "#new-step1")
        round2_good = round1_script.replace("#old-step2", "#new-step2")
        round2_cum_whitewash = round1_script.replace("#old-step2", "#new-step2").replace(
            "    expect(page.locator('#badge')).to_have_text('1')\n", ""
        )

        probe_calls = []
        monkeypatch.setattr(
            tr,
            "probe_urls_dom",
            lambda **kwargs: (probe_calls.append(kwargs) or {"is_blocked": False, "elements": [{"tag": "button", "suggested_locator": "locator('#new-step1')"}]}),
        )

        # 场景 A：第1轮推进到第5行 #old-step2 报错 -> 启动第2轮且成功通过双重守恒校验
        heal_responses = iter(
            [
                {
                    "can_heal": True,
                    "failed_locator": "#old-step1",
                    "suggested_locator": "#new-step1",
                    "patched_script": round1_script,
                    "heal_reason": "修复第1步按钮定位",
                    "doc_revision_advice": "更新定位1",
                },
                {
                    "can_heal": True,
                    "failed_locator": "#old-step2",
                    "suggested_locator": "#new-step2",
                    "patched_script": round2_good,
                    "heal_reason": "修复第2步确认按钮定位",
                    "doc_revision_advice": "更新定位2",
                },
            ]
        )

        class _SeqProvider:
            def chat_json(self, *args, **kwargs):
                return next(heal_responses)

        monkeypatch.setattr(tr, "get_active_llm_provider", lambda _db: (_SeqProvider(), None))
        rerun_outputs = iter(
            [
                (1, "=== FAILURES ===\ntest_case.py:5: AssertionError\nError: element(s) not found locator('#old-step2')", False),
                (0, "=== 1 passed in 1.0s ===", False),
            ]
        )
        coord = ExecutionCoordinator()
        monkeypatch.setattr(coord, "_run_pytest_subprocess", lambda **kwargs: next(rerun_outputs))

        init_err = "=== FAILURES ===\ntest_case.py:4: AssertionError\nError: element(s) not found locator('#old-step1')"
        hlog, blk, _ = coord._attempt_self_heal(
            db=db,
            run=run,
            project=proj,
            case=tc,
            old_script=orig_script,
            error_output=init_err,
            results_dir=ALLURE_RESULTS_DIR,
            shot_dir=SCREENSHOTS_DIR,
        )
        assert blk is False
        assert probe_calls and probe_calls[0]["storage_state_path"] == ""  # 匿名上下文绝不传递登录态
        assert hlog is not None and hlog.is_success is True
        assert "[第2轮]" in hlog.heal_reason

        # 场景 B：第2轮试图删减 orig_script 的第2条业务断言，即使 round1_script 若同样被比对或累计删减也必须被双重守恒拦截
        heal_responses_b = iter(
            [
                {
                    "can_heal": True,
                    "failed_locator": "#old-step1",
                    "suggested_locator": "#new-step1",
                    "patched_script": round1_script,
                    "heal_reason": "第1轮修复",
                    "doc_revision_advice": "",
                },
                {
                    "can_heal": True,
                    "failed_locator": "#old-step2",
                    "suggested_locator": "#new-step2",
                    "patched_script": round2_cum_whitewash,
                    "heal_reason": "第2轮偷删断言",
                    "doc_revision_advice": "",
                },
            ]
        )
        rerun_outputs_b = iter(
            [
                (1, "=== FAILURES ===\ntest_case.py:5: AssertionError\nError: element(s) not found locator('#old-step2')", False),
            ]
        )
        monkeypatch.setattr(tr, "get_active_llm_provider", lambda _db: (_SeqProvider(), None))
        # 重新绑定 iterator
        heal_responses = heal_responses_b
        rerun_outputs = rerun_outputs_b
        hlog_b, _, _ = coord._attempt_self_heal(
            db=db,
            run=run,
            project=proj,
            case=tc,
            old_script=orig_script,
            error_output=init_err,
            results_dir=ALLURE_RESULTS_DIR,
            shot_dir=SCREENSHOTS_DIR,
        )
        assert hlog_b is not None and hlog_b.is_success is False
        assert "[第2轮]" in hlog_b.heal_reason and ("防洗白" in hlog_b.heal_reason or "断言" in hlog_b.heal_reason)
    finally:
        db.close()
        client.delete(f"/api/projects/{pid}", headers=auth_headers)


def test_fh10_m4_d3_d4_credentials_retention_and_rotated_export(client, auth_headers, monkeypatch, tmp_path):
    """验证 V3.9 M4 & D3/D4：Project 账号脱敏返参 + test_data 兜底提取、日志保留默认300上限1000、一次性迁移标记与隐藏暴露、auto_rotated 区分展示与回溯摘要冠名。"""
    import shutil
    import uuid
    from sqlalchemy import create_engine, text
    from app import database as db_mod
    from app.models import SystemSetting
    from app.routers import storage_settings as ss_router
    from app.services import log_manager as lm
    from app.services.script_generator import _extract_fallback_test_account

    # 1. D3：Project 账号创建/更新/查询绝对脱敏，且可清空
    p_res = client.post(
        "/api/projects",
        headers=auth_headers,
        json={
            "name": "FH10_M4_D3D4验证项目",
            "base_url": "http://127.0.0.1:8088/",
            "test_account_user": "buyer_demo",
            "test_account_password": "SuperSecretPassword!",
        },
    )
    assert p_res.status_code == 200
    pdata = p_res.json()["data"]
    pid = pdata["id"]
    assert pdata["has_test_account"] is True
    assert pdata["test_account_user"] == "buyer_demo"
    assert pdata["test_account_password_masked"] == "***"
    assert "SuperSecretPassword!" not in json.dumps(pdata, ensure_ascii=False)

    suite_dir = ALLURE_RESULTS_DIR / f"BATCH-FH10-ROTATED-{uuid.uuid4().hex[:6]}"
    zip_out = None
    db = SessionLocal()
    orig_retention_val = None
    try:
        # 校验 GET /api/projects 列表也脱敏
        list_res = client.get("/api/projects", headers=auth_headers).json()["data"]
        proj_item = next(x for x in list_res if x["id"] == pid)
        assert proj_item["has_test_account"] is True
        assert proj_item["test_account_password_masked"] == "***"
        assert "SuperSecretPassword!" not in json.dumps(proj_item, ensure_ascii=False)

        # 清空测试账号
        upd_res = client.put(
            f"/api/projects/{pid}",
            headers=auth_headers,
            json={
                "name": "FH10_M4_D3D4验证项目",
                "base_url": "http://127.0.0.1:8088/",
                "clear_test_account": True,
            },
        ).json()["data"]
        assert upd_res["has_test_account"] is False and upd_res["test_account_password_masked"] == ""

        # D3 选项 2：项目未配账号时从同项目其余用例 test_data 兜底提取
        tc_login = TestCase(
            project_id=pid,
            module_name="M01",
            title="正向登录验证",
            natural_requirement="账号：fallback_user 密码：fb_pass_123 登录进入首页",
            ai_recommend_json=json.dumps({"test_data": "用户名=fallback_user; 密码=fb_pass_123"}, ensure_ascii=False),
        )
        tc_logout = TestCase(
            project_id=pid,
            module_name="M01",
            title="安全退出验证",
            natural_requirement="安全退出前先登录",
        )
        db.add_all([tc_login, tc_logout])
        db.commit()
        db.refresh(tc_login)
        db.refresh(tc_logout)
        fb_acc = _extract_fallback_test_account(db, pid, exclude_case_id=tc_logout.id)
        assert fb_acc is not None and fb_acc["username"] == "fallback_user" and fb_acc["password"] == "fb_pass_123"

        # 2. D4：max_log_retention 默认 300、上限 1000（monkeypatch 防误删真实历史日志，用完恢复原系统设置值）
        ret_row = db.query(SystemSetting).filter(SystemSetting.key == "max_log_retention").first()
        orig_retention_val = ret_row.value if ret_row else None
        monkeypatch.setattr(ss_router, "enforce_log_retention", lambda _db: 0)
        r_set = client.put("/api/settings", headers=auth_headers, json={"settings": {"max_log_retention": 2500}})
        assert r_set.status_code == 200
        db.expire_all()
        ret_after = db.query(SystemSetting).filter(SystemSetting.key == "max_log_retention").first()
        assert ret_after is not None and int(ret_after.value) == 1000
        # 校验无配置时 get_setting_int 默认返回 300（且用独立虚拟 Session 验证 enforce_log_retention 默认读 300，绝不触碰真实磁盘日志）
        db.delete(ret_after)
        db.commit()
        assert lm.get_setting_int(db, "max_log_retention", 300) == 300
        captured_limits = []
        monkeypatch.setattr(lm, "get_setting_int", lambda _db, k, default=0: (captured_limits.append(default) or default))
        dummy_db = type(
            "_DummyDB",
            (),
            {
                "query": lambda *a, **kw: type(
                    "_Q",
                    (),
                    {
                        "filter": lambda *x, **y: type(
                            "_Q2", (), {"order_by": lambda *x2, **y2: type("_Q3", (), {"all": lambda *x3: []})()}
                        )()
                    },
                )(),
                "commit": lambda *a, **kw: None,
            },
        )()
        assert lm.enforce_log_retention(dummy_db) == 0
        assert captured_limits == [300]

        # 2b. D4 一次性迁移标记：v39_log_retention_migrated 仅首迁移将 50->300，绝不覆盖用户后续改回 50，且不在 GET /api/settings 暴露
        mig_db_path = tmp_path / "mig_test.db"
        mig_engine = create_engine(f"sqlite:///{mig_db_path}", connect_args={"check_same_thread": False})
        try:
            with mig_engine.begin() as conn:
                conn.execute(text("CREATE TABLE projects (id INTEGER PRIMARY KEY)"))
                conn.execute(
                    text(
                        "CREATE TABLE system_settings ("
                        "id INTEGER PRIMARY KEY AUTOINCREMENT, key VARCHAR(64) UNIQUE, "
                        "value TEXT, description VARCHAR(255), updated_at DATETIME)"
                    )
                )
                conn.execute(
                    text("INSERT INTO system_settings (key, value, description) VALUES ('max_log_retention', '50', 'old')")
                )
            with monkeypatch.context() as mp:
                mp.setattr(db_mod, "engine", mig_engine)
                db_mod.ensure_schema_migrations()
                with mig_engine.connect() as conn:
                    val1 = conn.execute(text("SELECT value FROM system_settings WHERE key='max_log_retention'")).scalar()
                    flag1 = conn.execute(text("SELECT value FROM system_settings WHERE key='v39_log_retention_migrated'")).scalar()
                    assert str(val1) == "300" and str(flag1) == "1"
                # 模拟用户显式改回 "50"，再次触发迁移绝不得覆盖回 "300"
                with mig_engine.begin() as conn:
                    conn.execute(text("UPDATE system_settings SET value='50' WHERE key='max_log_retention'"))
                db_mod.ensure_schema_migrations()
                with mig_engine.connect() as conn:
                    val2 = conn.execute(text("SELECT value FROM system_settings WHERE key='max_log_retention'")).scalar()
                    assert str(val2) == "50"
        finally:
            mig_engine.dispose()

        s_get = client.get("/api/settings", headers=auth_headers)
        assert s_get.status_code == 200
        assert "v39_log_retention_migrated" not in s_get.json()["data"]

        # 3. D4：export_packager 对 auto_rotated 日志在 00_索引.md 区分展示并生成带强制冠名的回溯摘要
        batch_id = f"BATCH-FH10-ROT-{uuid.uuid4().hex[:6]}"
        run_code = f"RUN-FH10-ROT-{uuid.uuid4().hex[:6]}"
        tc_logout.script_code = (
            "from playwright.sync_api import Page, expect\n"
            "def test_rot(page: Page, target_base_url: str):\n"
            "    page.goto(target_base_url)\n"
            "    expect(page.locator('body')).to_be_visible()\n"
        )
        run = TestRun(
            project_id=pid,
            test_case_id=tc_logout.id,
            batch_id=batch_id,
            run_code=run_code,
            status="passed",
            failure_category="none",
            progress_percent=100,
            duration_sec=1.5,
            executed_script_code=tc_logout.script_code,
            pytest_output="===== 1 passed in 1.50s =====",
            allure_results_dir=str(suite_dir),
        )
        db.add(run)
        db.flush()
        # 创建一条已被策略滚动淘汰（auto_rotated）的 TestLog 记录
        missing_log_path = LOGS_DIR / f"{run_code}_nonexistent.log"
        tlog = TestLog(
            test_run_id=run.id,
            file_path=str(missing_log_path),
            file_size_bytes=0,
            file_exists=False,
            cleanup_reason="auto_rotated",
        )
        db.add(tlog)
        suite_dir.mkdir(parents=True, exist_ok=True)
        (suite_dir / f"{uuid.uuid4()}-result.json").write_text(
            json.dumps(
                {
                    "uuid": str(uuid.uuid4()),
                    "name": f"[{run_code}] 安全退出验证",
                    "status": "passed",
                    "labels": [{"name": "run_code", "value": run_code}],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        db.commit()

        zip_out = build_feedback_zip(
            db,
            [run.id],
            options={
                "include_allure_offline": True,
                "include_test_log": True,
                "include_screenshots": False,
                "include_test_cases": False,
                "include_standalone_scripts": True,
                "include_scripts_diff": False,
                "include_summary_table": False,
            },
            pack_mode="selected",
            strict_reconcile=True,  # auto_rotated 不得触发异常缺失阻断 strict_reconcile！
        )
        with zipfile.ZipFile(zip_out, "r") as zf:
            names = zf.namelist()
            idx_md = zf.read("00_索引.md").decode("utf-8")
            assert "策略滚动淘汰" in idx_md and "auto_rotated" in idx_md
            assert "真实异常缺失日志数 | 0" in idx_md
            assert "【策略淘汰回溯摘要（由 DB pytest_output 生成，非原始物理日志）】" in idx_md
            fb_files = [n for n in names if "策略淘汰回溯摘要" in n]
            assert len(fb_files) == 1
            fb_content = zf.read(fb_files[0]).decode("utf-8")
            assert fb_content.startswith("【策略淘汰回溯摘要（由 DB pytest_output 生成，非原始物理日志）】")
            assert "1 passed in 1.50s" in fb_content
    finally:
        # 还原 max_log_retention 设置并彻底清理临时测试数据
        cur_ret = db.query(SystemSetting).filter(SystemSetting.key == "max_log_retention").first()
        if orig_retention_val is not None:
            if cur_ret:
                cur_ret.value = orig_retention_val
            else:
                db.add(SystemSetting(key="max_log_retention", value=orig_retention_val))
        else:
            if cur_ret:
                db.delete(cur_ret)
        db.commit()
        db.close()
        shutil.rmtree(suite_dir, ignore_errors=True)
        if zip_out and zip_out.exists():
            zip_out.unlink(missing_ok=True)
        client.delete(f"/api/projects/{pid}", headers=auth_headers)


def test_fh11_screenshot_filename_sanitize_and_no_silent_assert_swallow():
    """验证 2 项反造假自查小瑕疵修复：参数化用例名截图非法字符清洗 + AST 禁止非 finally 清理区静默 except: pass 吞 assert。"""
    import re
    from app.services.ast_guard import validate_script_ast
    from app.services.test_runner import _CONFTEST_TEMPLATE

    # 1. conftest 模板包含非法字符清洗逻辑，确保 [http://127.0.0.1:8088/] 类参数化节点名可安全落盘
    assert "safe_node_name = re.sub(" in _CONFTEST_TEMPLATE
    raw_node = "test_cart_full_cycle[http://127.0.0.1:8088/]"
    safe = re.sub(r'[\\/:*?"<>|\[\]\s]+', "_", raw_node).strip("_")[:120]
    assert ":" not in safe and "/" not in safe and "[" not in safe and safe.endswith("8088")

    # 2. 非 finally 区把 assert 包在 try/except: pass 中必须被 AST Lint 拦截
    bad_swallow = (
        "from playwright.sync_api import Page, expect\n"
        "def test_swallow(page: Page, target_base_url: str):\n"
        "    page.goto(target_base_url)\n"
        "    try:\n"
        "        assert page.url.startswith('http')\n"
        "    except Exception:\n"
        "        pass\n"
        "    expect(page.locator('body')).to_be_visible()\n"
    )
    res_bad = validate_script_ast(bad_swallow, strict_playwright_lint=True)
    assert res_bad["safe"] is False and any("静默" in e for e in res_bad["errors"])

    # 3. finally 清理块内的容错 try/except: pass 合法放行，不误伤正常清理逻辑
    good_finally = (
        "from playwright.sync_api import Page, expect\n"
        "def test_cleanup_ok(page: Page, target_base_url: str):\n"
        "    try:\n"
        "        page.goto(target_base_url)\n"
        "        expect(page.locator('body')).to_be_visible()\n"
        "    finally:\n"
        "        try:\n"
        "            assert page.url != ''\n"
        "        except Exception:\n"
        "            pass\n"
    )
    res_good = validate_script_ast(good_finally, strict_playwright_lint=True)
    assert res_good["safe"] is True, res_good["errors"]




