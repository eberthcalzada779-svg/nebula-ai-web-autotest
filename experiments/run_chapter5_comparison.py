"""论文第五章定量对比实验一键运行与报告导出脚本（传统脆弱脚本 vs 本平台 AI 辅助自愈引擎）。"""

import csv
import subprocess
import sys
import time
from pathlib import Path
import httpx

ROOT = Path(__file__).resolve().parent.parent
RESULTS_DIR = ROOT / "experiments" / "results"
RESULTS_DIR.mkdir(parents=True, exist_ok=True)
API_BASE = "http://127.0.0.1:8000"


def wait_run_finish(client: httpx.Client, headers: dict, run_id: int, timeout: int = 90) -> dict:
    t0 = time.time()
    while time.time() - t0 < timeout:
        items = client.get(f"{API_BASE}/api/runs", headers=headers).json()["data"]["items"]
        cur = next((x for x in items if x["id"] == run_id), None)
        if cur and cur["status"] not in ("pending", "running"):
            return cur
        time.sleep(1.0)
    raise TimeoutError(f"等待执行记录 {run_id} 完成超时")


def main() -> None:
    print("正在连接本地测试平台后端（请先启动 start.ps1 或 uvicorn）...")
    with httpx.Client(timeout=60.0) as client:
        token = client.post(f"{API_BASE}/api/auth/login", json={"username": "admin", "password": "123456"}).json()["data"]["token"]
        headers = {"Authorization": f"Bearer {token}"}
        projects = client.get(f"{API_BASE}/api/projects", headers=headers).json()["data"]
        pid = projects[0]["id"]
        cases = client.get(f"{API_BASE}/api/cases?project_id={pid}", headers=headers).json()["data"]
        target_case = next(c for c in cases if "SAVE30" in c["title"])

        records = []
        for ui_ver, bug_coupon, scene_name in [
            ("v1", False, "场景A：V1 标准版正常回归"),
            ("v2", False, "场景B：V2 前端改版抗脆弱对比"),
            ("v1", True, "场景C：优惠券未减价真实Bug检出"),
        ]:
            client.post(f"{API_BASE}/api/mall/sandbox/reset", json={"keep_config": False})
            client.post(f"{API_BASE}/api/mall/sandbox/config", json={"ui_version": ui_ver, "bug_coupon_no_discount": bug_coupon})

            # 1. 运行传统脆弱脚本基线
            t0 = time.perf_counter()
            p_trad = subprocess.run(
                [sys.executable, "-m", "pytest", str(ROOT / "experiments/manual_baseline/test_traditional_xpath_baseline.py"), "-q"],
                capture_output=True,
                text=True,
            )
            trad_sec = round(time.perf_counter() - t0, 2)
            trad_status = "passed" if p_trad.returncode == 0 else "failed"

            # 2. 重置后运行本平台 AI 自愈引擎
            client.post(f"{API_BASE}/api/mall/sandbox/reset", json={"keep_config": True})
            start_res = client.post(
                f"{API_BASE}/api/runs/start",
                headers=headers,
                json={
                    "project_id": pid,
                    "case_ids": [target_case["id"]],
                    "slow_mo_ms": 0,
                    "headless": True,
                    "healing_enabled": True,
                    "auto_reset_mall": True,
                },
            ).json()["data"]
            ai_run = wait_run_finish(client, headers, start_res["run_ids"][0])
            records.append(
                {
                    "场景": scene_name,
                    "传统脚本结果": trad_status,
                    "传统耗时(s)": trad_sec,
                    "本平台AI结果": ai_run["status"],
                    "本平台耗时(s)": ai_run["duration_sec"],
                    "五维归因分类": ai_run["failure_category"],
                }
            )
            print(f"[完成] {scene_name} -> 传统={trad_status}({trad_sec}s) | 本平台={ai_run['status']}({ai_run['duration_sec']}s)")

        # 导出 CSV 与 Markdown 论文表格
        csv_file = RESULTS_DIR / "chapter5_comparison.csv"
        with csv_file.open("w", newline="", encoding="utf-8-sig") as f:
            writer = csv.DictWriter(f, fieldnames=list(records[0].keys()))
            writer.writeheader()
            writer.writerows(records)

        md_lines = [
            "# 论文第五章：传统自动化基线 vs 本平台 AI 辅助测试定量对比结果",
            "",
            "| 实验场景 | 传统硬编码脚本 | 传统耗时(s) | 本平台 AI 引擎 | 本平台耗时(s) | 五维归因 |",
            "| :--- | :--- | :---: | :--- | :---: | :--- |",
        ]
        for r in records:
            md_lines.append(
                f"| {r['场景']} | `{r['传统脚本结果']}` | {r['传统耗时(s)']} | `{r['本平台AI结果']}` | {r['本平台耗时(s)']} | `{r['五维归因分类']}` |"
            )
        md_file = RESULTS_DIR / "chapter5_experiment_report.md"
        md_file.write_text("\n".join(md_lines) + "\n", encoding="utf-8")
        print(f"实验数据已导出至：{csv_file} 与 {md_file}")


if __name__ == "__main__":
    main()
