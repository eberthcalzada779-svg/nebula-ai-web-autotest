"""真实浏览器全链路端到端集成验收测试（拉起真实 FastAPI 服务 + Playwright 实战演练三大答辩核心场景）。"""

import ast
import subprocess
import sys
import time
from pathlib import Path
import httpx
import pytest

ROOT_DIR = Path(__file__).resolve().parent.parent.parent
BACKEND_DIR = ROOT_DIR / "backend"
PORT = 8019
BASE_API = f"http://127.0.0.1:{PORT}"


@pytest.fixture(scope="module")
def live_server():
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(PORT)],
        cwd=str(BACKEND_DIR),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    ready = False
    for _ in range(40):
        try:
            r = httpx.get(f"{BASE_API}/api/health", timeout=2.0, trust_env=False)
            if r.status_code == 200:
                ready = True
                break
        except Exception:
            time.sleep(0.5)
    assert ready, "后端 Uvicorn 服务启动失败"
    try:
        yield BASE_API
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=8)
        except Exception:
            proc.kill()


def _wait_run(client: httpx.Client, headers: dict, run_id: int, timeout: int = 90) -> dict:
    t0 = time.time()
    while time.time() - t0 < timeout:
        items = client.get(f"{BASE_API}/api/runs", headers=headers).json()["data"]["items"]
        cur = next((x for x in items if x["id"] == run_id), None)
        if cur and cur["status"] not in ("pending", "running"):
            return cur
        time.sleep(1.0)
    raise TimeoutError(f"执行记录 {run_id} 未在 {timeout}s 内完成")


def test_e2e_v1_pass_v2_self_heal_bug_diag_offline_allure_and_cleanup(live_server: str):
    """一次性全链路端到端验收：V1通过 + 离线单文件Allure + 独立.py脚本 + V2自愈通过 + 缺陷精准定位 + 强一致清理。"""
    with httpx.Client(timeout=90.0, trust_env=False) as client:
        # 0. 登录并确认前端 SPA 单进程可访问
        spa_resp = client.get(f"{live_server}/")
        assert spa_resp.status_code == 200
        assert "智测星云" in spa_resp.text

        # 验证不带尾斜杠的 /mall 也能正确重定向加载星云演示商城（不再 404）
        mall_no_slash = client.get(f"{live_server}/mall", follow_redirects=True)
        assert mall_no_slash.status_code == 200
        assert "星云演示商城" in mall_no_slash.text

        mall_resp = client.get(f"{live_server}/mall/")
        assert mall_resp.status_code == 200
        assert "星云演示商城" in mall_resp.text

        token = client.post(f"{live_server}/api/auth/login", json={"username": "admin", "password": "123456"}).json()["data"]["token"]
        headers = {"Authorization": f"Bearer {token}"}

        # 确定性回归保护：记录用户当前激活大模型，测试期临时切到内置离线引擎避免消耗云端 API 额度，结束后无条件还原
        llm_list = client.get(f"{live_server}/api/llm-configs", headers=headers).json()["data"]
        orig_active_llm = next((x["id"] for x in llm_list if x.get("is_active")), None)
        offline_llm = next((x["id"] for x in llm_list if x.get("provider_mode") == "mock_offline"), None)
        if offline_llm and orig_active_llm != offline_llm:
            client.post(f"{live_server}/api/llm-configs/{offline_llm}/activate", headers=headers)

        pid = None
        try:
            # 指向当前实测端口的临时靶场项目（避免与 8000 冲突）
            proj = client.post(
                f"{live_server}/api/projects",
                headers=headers,
                json={
                    "name": "端到端验收靶场项目",
                    "base_url": f"{live_server}/mall",
                    "timeout_sec": 6,
                    "viewport_width": 1280,
                    "viewport_height": 720,
                },
            ).json()["data"]
            pid = proj["id"]

            # 1. 重置演示商城至 V1 正常模式，AI 实时 DOM 探测并双产出核心优惠券下单用例
            client.post(f"{live_server}/api/mall/sandbox/reset", json={"keep_config": False})
            gen = client.post(
                f"{live_server}/api/ai/generate",
                headers=headers,
                json={
                    "project_id": pid,
                    "module_name": "购物车与结算",
                    "title": "E2E验证：登录加购核销SAVE30下单",
                    "requirement": "登录 buyer01/123456，搜索耳机并加入购物车，进入购物车核销 SAVE30 优惠券验证实付 269.00 后结算下单",
                },
            ).json()["data"]
            case_id = gen["case"]["id"]
            assert gen["ast_check"]["safe"] is True

            # 场景一：V1 标准版执行通过 + 生成在线 & 离线单文件 Allure 报告 + 下载零依赖独立 .py 脚本
            start1 = client.post(
                f"{live_server}/api/runs/start",
                headers=headers,
                json={
                    "project_id": pid,
                    "case_ids": [case_id],
                    "slow_mo_ms": 0,
                    "headless": True,
                    "healing_enabled": True,
                    "auto_reset_mall": True,
                },
            ).json()["data"]
            run1 = _wait_run(client, headers, start1["run_ids"][0])
            print(f"[E2E-1] V1结果={run1['status']} 耗时={run1['duration_sec']}s")
            assert run1["status"] == "passed", f"场景一 V1 执行应通过，实际：{run1}"
            assert run1["allure_exists"] is True

            # 验证离线单文件 Allure HTML 生成成功且体积大于 50KB（内置样式/数据，断网双击可看）
            off_res = client.get(f"{live_server}/api/reports/allure/{run1['id']}/offline", headers=headers)
            assert off_res.status_code == 200
            assert len(off_res.content) > 50_000
            assert b"<html" in off_res.content.lower()

            # 验证测试后下载的独立 .py 脚本零语法错误且包含内联夹具与防拦截守卫
            py_res = client.get(f"{live_server}/api/runs/{run1['id']}/standalone-script", headers=headers)
            assert py_res.status_code == 200
            py_text = py_res.content.decode("utf-8")
            assert "def page()" in py_text
            assert "assert_page_not_blocked" in py_text
            ast.parse(py_text)

            # 场景二：切换演示商城至 V2 改版（所有关键按钮 testid 改变）-> 触发 AI 自愈 -> 最终 healed_passed！
            client.post(f"{live_server}/api/mall/sandbox/config", json={"ui_version": "v2", "bug_coupon_no_discount": False})
            start2 = client.post(
                f"{live_server}/api/runs/start",
                headers=headers,
                json={
                    "project_id": pid,
                    "case_ids": [case_id],
                    "slow_mo_ms": 0,
                    "headless": True,
                    "healing_enabled": True,
                    "auto_reset_mall": True,
                },
            ).json()["data"]
            run2 = _wait_run(client, headers, start2["run_ids"][0], timeout=90)
            print(f"[E2E-2] V2自愈结果={run2['status']} 归因={run2['failure_category']} 耗时={run2['duration_sec']}s")
            assert run2["status"] == "healed_passed", f"场景二 V2 应触发自愈并通过，实际：{run2}"
            assert run2["failure_category"] == "healed_passed"
            assert run2["healing"] is not None and run2["healing"]["is_success"] is True

            # 校验测试日志清晰记录了自愈说明与原文档只读修订建议
            log2 = client.get(f"{live_server}/api/runs/{run2['id']}/log/content", headers=headers).json()["data"]["content"]
            assert "AI 自愈透明留痕说明" in log2
            assert "原文档只读保护提醒" in log2

            # 场景三：切回 V1 并注入“优惠券未减价”真实缺陷 -> 精准捕获 AssertionError 且归因为 site_bug
            client.post(f"{live_server}/api/mall/sandbox/config", json={"ui_version": "v1", "bug_coupon_no_discount": True})
            start3 = client.post(
                f"{live_server}/api/runs/start",
                headers=headers,
                json={
                    "project_id": pid,
                    "case_ids": [case_id],
                    "slow_mo_ms": 0,
                    "headless": True,
                    "healing_enabled": True,
                    "auto_reset_mall": True,
                },
            ).json()["data"]
            run3 = _wait_run(client, headers, start3["run_ids"][0])
            print(f"[E2E-3] Bug注入结果={run3['status']} 归因={run3['failure_category']} 耗时={run3['duration_sec']}s")
            assert run3["status"] == "failed", f"场景三缺陷注入应检出失败，实际：{run3}"
            assert run3["failure_category"] == "site_bug"

            # 场景四：强一致存储清理 -> 清理后 Allure 报告中心立即可见归零，无幽灵残留
            reps_before = client.get(f"{live_server}/api/reports/allure?project_id={pid}", headers=headers).json()["data"]
            assert len(reps_before) >= 2
            client.post(f"{live_server}/api/storage/clean", headers=headers, json={"category": "allure_reports"})
            reps_after = client.get(f"{live_server}/api/reports/allure?project_id={pid}", headers=headers).json()["data"]
            assert len(reps_after) == 0
        finally:
            if pid is not None:
                client.delete(f"{live_server}/api/projects/{pid}", headers=headers)
            client.post(f"{live_server}/api/mall/sandbox/reset", json={"keep_config": False})
            if orig_active_llm and orig_active_llm != offline_llm:
                client.post(f"{live_server}/api/llm-configs/{orig_active_llm}/activate", headers=headers)
