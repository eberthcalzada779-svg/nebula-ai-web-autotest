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
