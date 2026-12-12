"""系统路径常量与 8 大存储目录注册表配置模块。"""

from pathlib import Path
from typing import Dict, Any

# 工作区与核心目录绝对路径
BACKEND_DIR = Path(__file__).resolve().parent.parent
PROJECT_ROOT = BACKEND_DIR.parent
DEMO_MALL_DIR = PROJECT_ROOT / "demo_mall"
FRONTEND_DIST_DIR = PROJECT_ROOT / "frontend" / "dist"
EXPERIMENTS_DIR = PROJECT_ROOT / "experiments"

# 数据与产物根目录
DATA_DIR = BACKEND_DIR / "data"
ARTIFACTS_DIR = BACKEND_DIR / "artifacts"
GENERATED_TESTS_DIR = BACKEND_DIR / "generated_tests"

# 8 大受监控且支持强一致清理的产物目录
ALLURE_RESULTS_DIR = ARTIFACTS_DIR / "allure_results"
ALLURE_REPORTS_DIR = ARTIFACTS_DIR / "allure_reports"
ALLURE_OFFLINE_DIR = ARTIFACTS_DIR / "allure_offline"
LOGS_DIR = ARTIFACTS_DIR / "logs"
SCREENSHOTS_DIR = ARTIFACTS_DIR / "screenshots"
EXPORTS_DIR = ARTIFACTS_DIR / "exports"
UPLOADS_READONLY_DIR = ARTIFACTS_DIR / "uploads_readonly"

# 外部登录态快照目录与演示商城独立沙盒 JSON 文件
STORAGE_STATES_DIR = DATA_DIR / "storage_states"
MALL_SANDBOX_FILE = DATA_DIR / "mall_sandbox_state.json"
SQLITE_DB_PATH = DATA_DIR / "ai_autotest.db"

# 统一存储目录注册表（用于空间可视化统计与强一致清理中心）
STORAGE_REGISTRY: Dict[str, Dict[str, Any]] = {
    "allure_reports": {
        "key": "allure_reports",
        "name": "Allure 在线 HTML 报告",
        "path": ALLURE_REPORTS_DIR,
        "description": "测试平台内嵌在线浏览的标准多文件 Allure 报告目录，清理后报告中心同步隐藏",
        "db_sync": "allure_reports",
    },
    "allure_offline": {
        "key": "allure_offline",
        "name": "Allure 离线单文件报告",
        "path": ALLURE_OFFLINE_DIR,
        "description": "供断网双击直接查看的 --single-file 自包含离线 HTML 报告缓存",
        "db_sync": "allure_offline",
    },
    "allure_results": {
        "key": "allure_results",
        "name": "Allure 原始测试结果",
        "path": ALLURE_RESULTS_DIR,
        "description": "pytest-allure 生成的中间 JSON 与附件数据（删除后无法再为旧记录补打离线报告）",
        "db_sync": "allure_results",
    },
    "logs": {
        "key": "logs",
        "name": "测试运行详细日志",
        "path": LOGS_DIR,
        "description": "单次/批量测试全过程步骤、自愈留痕与五维归因诊断 .log 文件（受保留条数上限管控）",
        "db_sync": "logs",
    },
    "screenshots": {
        "key": "screenshots",
        "name": "Playwright 步骤与失败截图",
        "path": SCREENSHOTS_DIR,
        "description": "自动化执行关键节点及失败断言自动捕获的页面 PNG 截图",
        "db_sync": "screenshots",
    },
    "exports": {
        "key": "exports",
        "name": "反馈 ZIP 与导出缓存",
        "path": EXPORTS_DIR,
        "description": "自定义反馈压缩包 .zip、执行表导出文件与修订建议副本临时缓存",
        "db_sync": "none",
    },
    "generated_tests": {
        "key": "generated_tests",
        "name": "运行时生成测试脚本",
        "path": GENERATED_TESTS_DIR,
        "description": "执行期落盘的 pytest 临时脚本与运行夹具文件（不影响数据库中的脚本与版本历史）",
        "db_sync": "none",
    },
    "uploads_readonly": {
        "key": "uploads_readonly",
        "name": "只读原始上传文档归档",
        "path": UPLOADS_READONLY_DIR,
        "description": "用户上传的原始测试用例与定位元素文档只读源件（系统严禁修改，仅允许用户手动清理）",
        "db_sync": "uploads_readonly",
    },
}


def ensure_directories() -> None:
    """确保系统运行所需的全部数据与产物目录已创建。"""
    for d in [
        DATA_DIR,
        ARTIFACTS_DIR,
        GENERATED_TESTS_DIR,
        STORAGE_STATES_DIR,
        ALLURE_RESULTS_DIR,
        ALLURE_REPORTS_DIR,
        ALLURE_OFFLINE_DIR,
        LOGS_DIR,
        SCREENSHOTS_DIR,
        EXPORTS_DIR,
        UPLOADS_READONLY_DIR,
    ]:
        d.mkdir(parents=True, exist_ok=True)
