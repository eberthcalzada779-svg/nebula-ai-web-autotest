"""全平台 11 张 SQLite 核心 ORM 数据表定义（V3.4 终极版）。"""

from datetime import datetime, timezone, timedelta
from sqlalchemy import (
    Column,
    Integer,
    String,
    Text,
    Boolean,
    Float,
    DateTime,
    ForeignKey,
)
from sqlalchemy.orm import relationship

from .database import Base

BJ_TZ = timezone(timedelta(hours=8))


def now_bj() -> datetime:
    """返回经网络授时校准后的当前东八区北京时间对象。"""
    from .core_utils import now_bj_datetime
    return now_bj_datetime()


class User(Base):
    """1. 平台用户表。"""

    __tablename__ = "users"

    id = Column(Integer, primary_key=True, index=True)
    username = Column(String(64), unique=True, nullable=False, index=True)
    password_hash = Column(String(256), nullable=False)
    role = Column(String(32), default="admin", nullable=False)
    created_at = Column(DateTime, default=now_bj, nullable=False)

    projects = relationship("Project", back_populates="owner", cascade="all, delete-orphan")


class SystemSetting(Base):
    """2. 系统全局参数表（含日志上限、JWT密钥、API限流间隔与超时配置）。"""

    __tablename__ = "system_settings"

    key = Column(String(64), primary_key=True)
    value = Column(Text, nullable=False)
    description = Column(String(255), default="")
    updated_at = Column(DateTime, default=now_bj, onupdate=now_bj, nullable=False)


class LLMConfig(Base):
    """3. 大模型接入配置表（支持 OpenAI 兼容协议 + 离线演示兜底模式）。"""

    __tablename__ = "llm_configs"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(100), nullable=False)
    provider_mode = Column(String(32), default="mock_offline", nullable=False)  # openai_compat / mock_offline
    base_url = Column(String(255), default="")
    api_key = Column(String(255), default="")
    model_name = Column(String(100), default="offline-smart-v1")
    is_active = Column(Boolean, default=False, nullable=False)
    updated_at = Column(DateTime, default=now_bj, onupdate=now_bj, nullable=False)


class Project(Base):
    """4. 被测项目管理表（含视口、超时与外部网站登录态 storage_state 复用）。"""

    __tablename__ = "projects"

    id = Column(Integer, primary_key=True, index=True)
    owner_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    name = Column(String(120), nullable=False)
    base_url = Column(String(500), nullable=False)
    timeout_sec = Column(Integer, default=30, nullable=False)
    viewport_width = Column(Integer, default=1280, nullable=False)
    viewport_height = Column(Integer, default=720, nullable=False)
    storage_state_path = Column(String(500), default="")
    health_check_path = Column(String(255), default="", nullable=False)
    test_account_user = Column(String(128), default="", nullable=False)
    test_account_password = Column(String(256), default="", nullable=False)
    description = Column(Text, default="")
    created_at = Column(DateTime, default=now_bj, nullable=False)

    owner = relationship("User", back_populates="projects")
    uploaded_documents = relationship("UploadedDocument", back_populates="project", cascade="all, delete-orphan")
    locator_elements = relationship("LocatorElement", back_populates="project", cascade="all, delete-orphan")
    test_cases = relationship("TestCase", back_populates="project", cascade="all, delete-orphan")
    test_runs = relationship("TestRun", back_populates="project", cascade="all, delete-orphan")


class UploadedDocument(Base):
    """5. 只读原始上传文档档案表（100% 保护用户原文件不被修改）。"""

    __tablename__ = "uploaded_documents"

    id = Column(Integer, primary_key=True, index=True)
    project_id = Column(Integer, ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    doc_type = Column(String(32), nullable=False)  # test_case_doc / locator_doc
    original_filename = Column(String(255), nullable=False)
    readonly_file_path = Column(String(500), nullable=False)
    file_sha256 = Column(String(64), default="")
    total_rows = Column(Integer, default=0, nullable=False)
    valid_rows = Column(Integer, default=0, nullable=False)
    invalid_rows = Column(Integer, default=0, nullable=False)
    validation_errors_json = Column(Text, default="[]")
    ai_analysis_json = Column(Text, default="{}")
    file_exists = Column(Boolean, default=True, nullable=False)
    uploaded_at = Column(DateTime, default=now_bj, nullable=False)

    project = relationship("Project", back_populates="uploaded_documents")


class LocatorElement(Base):
    """6. 用户自定义定位元素库表（支持多格式导入 + 在线表格维护 + AI 优先融合）。"""

    __tablename__ = "locator_elements"

    id = Column(Integer, primary_key=True, index=True)
    project_id = Column(Integer, ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    source_doc_id = Column(Integer, ForeignKey("uploaded_documents.id", ondelete="SET NULL"), nullable=True)
    source_row_no = Column(Integer, nullable=True)
    page_name = Column(String(120), default="默认页面", nullable=False)
    page_url_pattern = Column(String(255), default="/")
    element_name = Column(String(120), nullable=False)
    locator_type = Column(String(32), default="css", nullable=False)  # role/testid/label/placeholder/text/css/xpath
    locator_value = Column(String(500), nullable=False)
    description = Column(String(255), default="")
    source_file = Column(String(255), default="手动录入")
    updated_at = Column(DateTime, default=now_bj, onupdate=now_bj, nullable=False)

    project = relationship("Project", back_populates="locator_elements")


class TestCase(Base):
    """7. 测试用例与自动化脚本表（支持 AI 双产出、外部导入分析推荐与过期提醒）。"""

    __tablename__ = "test_cases"

    id = Column(Integer, primary_key=True, index=True)
    project_id = Column(Integer, ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    source_doc_id = Column(Integer, ForeignKey("uploaded_documents.id", ondelete="SET NULL"), nullable=True)
    source_row_no = Column(Integer, nullable=True)
    llm_config_id = Column(Integer, ForeignKey("llm_configs.id", ondelete="SET NULL"), nullable=True)
    module_name = Column(String(100), default="核心功能", nullable=False)
    title = Column(String(200), nullable=False)
    preconditions = Column(Text, default="")
    natural_requirement = Column(Text, default="")
    dom_snapshot_json = Column(Text, default="[]")
    structured_steps_json = Column(Text, default="[]")
    expected_result = Column(Text, default="")
    script_code = Column(Text, default="")
    ai_recommend_json = Column(Text, default="{}")
    script_stale = Column(Boolean, default=False, nullable=False)
    gen_duration_sec = Column(Float, default=0.0, nullable=False)
    source_type = Column(String(32), default="ai_generated", nullable=False)  # ai_generated/imported_case/manual_baseline
    updated_at = Column(DateTime, default=now_bj, onupdate=now_bj, nullable=False)

    project = relationship("Project", back_populates="test_cases")
    versions = relationship("ScriptVersion", back_populates="test_case", cascade="all, delete-orphan")
    runs = relationship("TestRun", back_populates="test_case", cascade="all, delete-orphan")


class ScriptVersion(Base):
    """8. 轻量脚本版本快照表（每条用例自动保留最近 10 版，支持 Diff 与一键回滚）。"""

    __tablename__ = "script_versions"

    id = Column(Integer, primary_key=True, index=True)
    test_case_id = Column(Integer, ForeignKey("test_cases.id", ondelete="CASCADE"), nullable=False, index=True)
    version_no = Column(Integer, nullable=False)
    change_source = Column(String(32), default="ai_generate", nullable=False)  # ai_generate/manual_edit/self_heal_apply/rollback
    change_note = Column(String(255), default="")
    script_code = Column(Text, nullable=False)
    created_at = Column(DateTime, default=now_bj, nullable=False)

    test_case = relationship("TestCase", back_populates="versions")


class TestRun(Base):
    """9. 测试执行记录与强一致产物追踪表（含进度、批次断点续跑、速度控制与五维归因）。"""

    __tablename__ = "test_runs"

    id = Column(Integer, primary_key=True, index=True)
    project_id = Column(Integer, ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    test_case_id = Column(Integer, ForeignKey("test_cases.id", ondelete="CASCADE"), nullable=False, index=True)
    batch_id = Column(String(64), default="", index=True)
    run_code = Column(String(64), unique=True, nullable=False, index=True)
    status = Column(String(32), default="pending", nullable=False, index=True)
    # pending / running / paused / cancelled / interrupted / blocked / passed / healed_passed / failed / error
    progress_percent = Column(Integer, default=0, nullable=False)
    current_step = Column(String(255), default="等待调度")
    slow_mo_ms = Column(Integer, default=200, nullable=False)
    cooldown_sec = Column(Float, default=0.0, nullable=False)
    headless = Column(Boolean, default=True, nullable=False)
    healing_enabled = Column(Boolean, default=True, nullable=False)
    auto_reset_mall = Column(Boolean, default=False, nullable=False)
    duration_sec = Column(Float, default=0.0, nullable=False)
    executed_script_code = Column(Text, default="")
    pytest_output = Column(Text, default="")
    screenshots_json = Column(Text, default="[]")
    failure_category = Column(String(32), default="none", nullable=False)
    # none / env_blocked / locator_doc_error / case_doc_error / site_bug / healed_passed / env_error
    ai_diagnosis = Column(Text, default="")
    doc_revision_advice = Column(Text, default="")
    allure_results_dir = Column(String(500), default="")
    allure_report_dir = Column(String(500), default="")
    allure_single_file_path = Column(String(500), default="")
    allure_exists = Column(Boolean, default=False, nullable=False)
    allure_single_exists = Column(Boolean, default=False, nullable=False)
    screenshots_exist = Column(Boolean, default=False, nullable=False)
    executed_at = Column(DateTime, default=now_bj, nullable=False)

    project = relationship("Project", back_populates="test_runs")
    test_case = relationship("TestCase", back_populates="runs")
    log_entry = relationship("TestLog", back_populates="test_run", uselist=False, cascade="all, delete-orphan")
    healing_logs = relationship("HealingLog", back_populates="test_run", cascade="all, delete-orphan")


class TestLog(Base):
    """10. 测试运行物理日志表（受上限滚动淘汰策略管控，支持同步下载与 SSE 推送）。"""

    __tablename__ = "test_logs"

    id = Column(Integer, primary_key=True, index=True)
    test_run_id = Column(Integer, ForeignKey("test_runs.id", ondelete="CASCADE"), unique=True, nullable=False)
    file_path = Column(String(500), nullable=False)
    file_size_bytes = Column(Integer, default=0, nullable=False)
    file_exists = Column(Boolean, default=True, nullable=False)
    cleanup_reason = Column(String(32), default="active", nullable=False)  # active / auto_rotated / manual_cleaned
    created_at = Column(DateTime, default=now_bj, nullable=False)

    test_run = relationship("TestRun", back_populates="log_entry")


class HealingLog(Base):
    """11. AI 失效自愈记录表（记录前后代码 Diff、原因及原文档修订建议）。"""

    __tablename__ = "healing_logs"

    id = Column(Integer, primary_key=True, index=True)
    test_run_id = Column(Integer, ForeignKey("test_runs.id", ondelete="CASCADE"), nullable=False, index=True)
    llm_config_id = Column(Integer, ForeignKey("llm_configs.id", ondelete="SET NULL"), nullable=True)
    failed_locator = Column(String(500), default="")
    suggested_locator = Column(String(500), default="")
    error_message = Column(Text, default="")
    old_script = Column(Text, default="")
    patched_script = Column(Text, default="")
    heal_reason = Column(Text, default="")
    doc_revision_advice = Column(Text, default="")
    is_success = Column(Boolean, default=False, nullable=False)
    applied_to_case = Column(Boolean, default=False, nullable=False)
    applied_to_locator = Column(Boolean, default=False, nullable=False)
    heal_duration_sec = Column(Float, default=0.0, nullable=False)
    created_at = Column(DateTime, default=now_bj, nullable=False)

    test_run = relationship("TestRun", back_populates="healing_logs")
