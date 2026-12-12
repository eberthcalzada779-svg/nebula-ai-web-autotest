"""上传测试用例只读归档、BaseCaseSerializer 多格式策略、部分容错体检与第三方大模型分批分析服务（PROMPT-ANALYZE-01）。"""

import csv
import io
import json
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Dict, Any, List, Optional, Tuple

import openpyxl
from sqlalchemy.orm import Session

from ..models import TestCase, UploadedDocument, Project
from .locator_manager import _save_readonly_upload
from .llm_provider import get_active_llm_provider
from .page_guard import is_captcha_target_case

PROMPT_ANALYZE_SYSTEM = """你是资深软件测试架构师。请对用户上传的 Web 自动化测试用例批次进行专业体检与测试策略规划。
注意：若输入用例已提供非空的 `module_name`（且不是“未分类”），必须原样保留 `module_name`，严禁改写或拆散原始模块名！
严格返回 JSON 对象，不要包含多余解释文字，结构如下：
{
  "summary": "整体分析摘要（简体中文）",
  "recommended_strategy": "建议测试方法说明（简体中文）",
  "items": [
    {
      "temp_index": 1,
      "module_name": "原样保留或归纳后的功能模块名",
      "priority": "P0 或 P1 或 P2 或 P3",
      "recommend_run": true,
      "recommend_reason": "推荐或不推荐优先测试的简明理由",
      "quality_warnings": ["若用例编写存在步骤缺失/预期模糊等问题在此列出，没有则为空数组"]
    }
  ]
}"""


class BaseCaseSerializer(ABC):
    """第 30 项决策：用例多格式导入导出轻量策略抽象。"""

    @abstractmethod
    def parse(self, raw_bytes: bytes) -> List[Tuple[int, Dict[str, Any]]]:
        pass

    @abstractmethod
    def dump(self, cases: List[Dict[str, Any]]) -> Tuple[bytes, str, str]:
        pass


class ExcelCaseSerializer(BaseCaseSerializer):
    def parse(self, raw_bytes: bytes) -> List[Tuple[int, Dict[str, Any]]]:
        wb = openpyxl.load_workbook(io.BytesIO(raw_bytes), data_only=True)
        ws = wb.active
        all_rows = list(ws.iter_rows(values_only=True))
        if not all_rows:
            return []
        headers = [str(h or "").strip() for h in all_rows[0]]
        result = []
        for idx, vals in enumerate(all_rows[1:], start=2):
            if all(v is None or str(v).strip() == "" for v in vals):
                continue
            row = {headers[i]: ("" if i >= len(vals) or vals[i] is None else str(vals[i]).strip()) for i in range(len(headers))}
            result.append((idx, row))
        return result

    def dump(self, cases: List[Dict[str, Any]]) -> Tuple[bytes, str, str]:
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "测试用例列表"
        headers = ["module_name", "title", "preconditions", "steps", "expected_result", "source_type"]
        ws.append(headers)
        for c in cases:
            ws.append([c.get(h, "") for h in headers])
        out = io.BytesIO()
        wb.save(out)
        return (
            out.getvalue(),
            "测试用例导出.xlsx",
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )


class CsvCaseSerializer(BaseCaseSerializer):
    def parse(self, raw_bytes: bytes) -> List[Tuple[int, Dict[str, Any]]]:
        reader = csv.DictReader(io.StringIO(raw_bytes.decode("utf-8-sig")))
        return [(idx, dict(r)) for idx, r in enumerate(reader, start=2)]

    def dump(self, cases: List[Dict[str, Any]]) -> Tuple[bytes, str, str]:
        buf = io.StringIO()
        fields = ["module_name", "title", "preconditions", "steps", "expected_result", "source_type"]
        writer = csv.DictWriter(buf, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(cases)
        return buf.getvalue().encode("utf-8-sig"), "测试用例导出.csv", "text/csv"


class JsonCaseSerializer(BaseCaseSerializer):
    def parse(self, raw_bytes: bytes) -> List[Tuple[int, Dict[str, Any]]]:
        data = json.loads(raw_bytes.decode("utf-8-sig"))
        items = data if isinstance(data, list) else data.get("cases", [])
        return [(idx, it if isinstance(it, dict) else {}) for idx, it in enumerate(items, start=1)]

    def dump(self, cases: List[Dict[str, Any]]) -> Tuple[bytes, str, str]:
        return json.dumps(cases, ensure_ascii=False, indent=2).encode("utf-8"), "测试用例导出.json", "application/json"


SERIALIZERS: Dict[str, BaseCaseSerializer] = {
    ".xlsx": ExcelCaseSerializer(),
    ".xls": ExcelCaseSerializer(),
    ".csv": CsvCaseSerializer(),
    ".json": JsonCaseSerializer(),
}


def _normalize_case_row(raw: Dict[str, Any]) -> Dict[str, str]:
    def pick(*keys: str, default: str = "") -> str:
        for k in keys:
            for rk, rv in raw.items():
                if str(rk).strip().lower() == k.lower() and rv is not None and str(rv).strip() != "":
                    return str(rv).strip()
        return default

    return {
        "case_code": pick("case_code", "用例编号", "编号", "case_id", "id_code", default=""),
        "module_name": pick("module_name", "所属模块", "功能模块", "模块", "module", default="未分类"),
        "feature_code": pick("feature_code", "功能点编号", "功能点", default=""),
        "title": pick("title", "用例标题", "用例名称", "标题", "name"),
        "case_type": pick("case_type", "用例类型", "类型", default=""),
        "design_method": pick("design_method", "设计方法", "测试方法", default=""),
        "priority": pick("priority", "优先级", "级别", default=""),
        "preconditions": pick("preconditions", "前置条件", "前提", default=""),
        "steps": pick("steps", "操作步骤", "测试步骤", "自然语言需求", "natural_requirement", "步骤"),
        "test_data": pick("test_data", "测试数据", "输入数据", default=""),
        "expected_result": pick("expected_result", "预期结果", "期望结果", "expected"),
        "assertion_design": pick("assertion_design", "断言设计", "断言", "assertions", default=""),
        "key_locators": pick("key_locators", "关键定位器", "定位器", "locators", default=""),
        "automation_feasibility": pick("automation_feasibility", "自动化可行性", "自动化级别", default=""),
        "related_urls": pick("related_urls", "关联 URL/接口", "关联URL/接口", "关联URL", "目标URL", "url", default=""),
        "data_cleanup": pick("data_cleanup", "数据清理与影响", "数据清理", default=""),
        "remarks": pick("remarks", "备注", "说明", default=""),
    }


def _build_rich_requirement(item: Dict[str, str]) -> str:
    """将用例表里的全部专业字段结构化汇总为自然语言需求文本，供 AI 生成高质量脚本。"""
    parts = [f"{item['title']}。"]
    if item.get("case_code"):
        parts.append(f"用例编号：{item['case_code']}。")
    if item.get("case_type") or item.get("design_method"):
        parts.append(f"用例类型/方法：{item.get('case_type', '')} / {item.get('design_method', '')}。")
    if item.get("preconditions"):
        parts.append(f"前置条件：{item['preconditions']}。")
    if item.get("related_urls"):
        parts.append(f"关联 URL/接口：{item['related_urls']}。")
    if item.get("test_data"):
        parts.append(f"测试数据：{item['test_data']}。")
    parts.append(f"步骤：{item['steps']}。")
    parts.append(f"预期结果：{item['expected_result']}。")
    if item.get("assertion_design"):
        parts.append(f"断言设计：{item['assertion_design']}。")
    if item.get("key_locators"):
        parts.append(f"关键定位器：{item['key_locators']}。")
    if item.get("data_cleanup"):
        parts.append(f"数据清理与影响：{item['data_cleanup']}。")
    return "".join(parts)


def _find_existing_case_for_upsert(
    db: Session,
    project_id: int,
    case_code: str,
    title: str,
) -> Optional[TestCase]:
    """按 (project_id, case_code) 优先匹配已有用例，其次按 (project_id, title) 匹配，防止重复导入堆叠。"""
    candidates = db.query(TestCase).filter(TestCase.project_id == project_id).order_by(TestCase.id.asc()).all()
    if case_code:
        for c in candidates:
            try:
                rec = json.loads(c.ai_recommend_json or "{}")
            except Exception:
                rec = {}
            if str(rec.get("case_code") or "").strip() == case_code:
                return c
    for c in candidates:
        if (c.title or "").strip() == title.strip():
            return c
    return None


def upload_and_analyze_cases(
    db: Session,
    project_id: int,
    filename: str,
    raw_bytes: bytes,
    auto_ai_analyze: bool = True,
) -> Dict[str, Any]:
    """
    第 16 / 35 / 36 / 38 项决策全闭环实现：
    1. 原文件 100% 只读归档保存至 artifacts/uploads_readonly/（绝不修改）
    2. 秒级部分容错静态体检：合法条目生成结构化用例入库，错误行返回精确行号与错误原因清单
    3. 若开启 auto_ai_analyze，按每批 <=20 条自动分批限流调用第三方大模型 API 分析，产出：
       - 每条用例所属功能模块、优先级（P0/P1/P2）、是否 AI 建议必测及理由、潜在编写缺陷提醒
       - 前端预览打勾表单可直接切换：AI 建议测什么 / 全部都测 / 按功能点测 / 手动多选统计
    """
    ext = Path(filename).suffix.lower()
    serializer = SERIALIZERS.get(ext)
    if not serializer:
        raise ValueError(f"不支持的测试用例文件格式：{ext}（仅支持 .xlsx / .csv / .json）")

    project = db.query(Project).filter(Project.id == project_id).first()
    saved_path, sha256 = _save_readonly_upload(project_id, "test_case_doc", filename, raw_bytes)
    parsed_rows = serializer.parse(raw_bytes)

    # 检测同项目 SHA-256 重复上传（绝不修改只读原件，提示幂等去重更新）
    prev_same_doc = (
        db.query(UploadedDocument)
        .filter(
            UploadedDocument.project_id == project_id,
            UploadedDocument.doc_type == "test_case_doc",
            UploadedDocument.file_sha256 == sha256,
        )
        .order_by(UploadedDocument.id.desc())
        .first()
    )
    is_duplicate_upload = prev_same_doc is not None

    if is_duplicate_upload:
        doc_record = prev_same_doc
        # 若新保存的重复副本路径与历史只读文件不同，清理多余物理重复副本避免磁盘膨胀
        if saved_path.exists() and str(saved_path) != str(prev_same_doc.readonly_file_path):
            try:
                saved_path.unlink()
            except Exception:
                pass
    else:
        doc_record = UploadedDocument(
            project_id=project_id,
            doc_type="test_case_doc",
            original_filename=Path(filename).name,
            readonly_file_path=str(saved_path),
            file_sha256=sha256,
            total_rows=len(parsed_rows),
            valid_rows=0,
            invalid_rows=0,
            validation_errors_json="[]",
            ai_analysis_json="{}",
            file_exists=True,
        )
        db.add(doc_record)
        db.commit()
        db.refresh(doc_record)

    valid_payloads: List[Dict[str, Any]] = []
    validation_errors: List[Dict[str, Any]] = []

    for row_no, raw in parsed_rows:
        norm = _normalize_case_row(raw)
        errs = []
        if not norm["title"]:
            errs.append("缺少必填列：用例标题（title / 用例标题）")
        if not norm["steps"]:
            errs.append("缺少必填列：操作步骤或需求描述（steps / 操作步骤）")
        if not norm["expected_result"]:
            errs.append("缺少必填列：预期结果（expected_result / 预期结果）")

        if errs:
            validation_errors.append(
                {
                    "row_no": row_no,
                    "title": norm["title"] or "(无标题)",
                    "errors": errs,
                    "raw": raw,
                }
            )
            continue

        valid_payloads.append({"temp_index": len(valid_payloads) + 1, "row_no": row_no, **norm})

    # 调用第三方大模型 API（>20 条自动分批限流）或断网平滑降级
    ai_items_map: Dict[int, Dict[str, Any]] = {}
    analysis_summary = f"静态体检完成：共解析 {len(parsed_rows)} 行，有效 {len(valid_payloads)} 条，异常 {len(validation_errors)} 条。"
    recommended_strategy = "可自由选择全部测试、按模块测试或手动勾选条目。"
    analysis_mode = "static_only"
    fallback_notice = ""

    if auto_ai_analyze and valid_payloads:
        provider, _ = get_active_llm_provider(db)
        batch_size = 20
        summaries = []
        for i in range(0, len(valid_payloads), batch_size):
            batch = valid_payloads[i : i + batch_size]
            user_prompt = json.dumps(
                {
                    "project_name": project.name if project else "",
                    "base_url": project.base_url if project else "",
                    "cases": batch,
                },
                ensure_ascii=False,
            )
            res = provider.chat_json(
                system_prompt=PROMPT_ANALYZE_SYSTEM,
                user_prompt=user_prompt,
                task_kind="analyze_cases",
                context={"cases": batch},
            )
            analysis_mode = res.get("mode", analysis_mode)
            if res.get("fallback_notice"):
                fallback_notice = res["fallback_notice"]
            if res.get("summary"):
                summaries.append(str(res["summary"]))
            if res.get("recommended_strategy"):
                recommended_strategy = str(res["recommended_strategy"])
            for it in res.get("items", []):
                tidx = int(it.get("temp_index", 0))
                ai_items_map[tidx] = it
        if summaries:
            analysis_summary = " ".join(summaries)

    # 写入/幂等 Upsert TestCase 表并汇总预览打勾数据
    created_cases: List[Dict[str, Any]] = []
    modules_count: Dict[str, int] = {}
    recommended_case_ids: List[int] = []
    inserted_count = 0
    updated_count = 0

    for item in valid_payloads:
        ai_meta = ai_items_map.get(item["temp_index"], {})
        # P1-10：若原表已填写有效所属模块，严格原样保留，禁止 LLM 改写
        raw_mod = str(item.get("module_name") or "").strip()
        if raw_mod and raw_mod != "未分类":
            final_module = raw_mod
        else:
            final_module = str(ai_meta.get("module_name") or "通用功能模块").strip()
            if not final_module or final_module == "未分类":
                final_module = "通用功能模块"

        raw_priority = str(item.get("priority") or "").strip().upper()
        final_priority = raw_priority if raw_priority in {"P0", "P1", "P2", "P3"} else str(ai_meta.get("priority") or "P1").upper()

        feasibility = str(item.get("automation_feasibility") or "").strip()
        is_manual_only = ("仅手工" in feasibility) or ("手工" == feasibility)
        needs_manual_captcha = "需人工过验证码" in feasibility

        recommend_run = bool(ai_meta.get("recommend_run", final_priority in {"P0", "P1"}))
        recommend_reason = str(ai_meta.get("recommend_reason") or "常规业务功能验证")
        quality_warnings = list(ai_meta.get("quality_warnings") or [])

        if is_manual_only:
            recommend_run = False
            recommend_reason = f"自动化可行性标为「{feasibility}」，默认不纳入全自动批量执行"
        elif needs_manual_captcha:
            recommend_run = False
            recommend_reason = f"自动化可行性标为「{feasibility}」，建议人工过码或先捕获登录态后按需单跑"

        rich_requirement = _build_rich_requirement(item)
        captcha_target = is_captcha_target_case(
            title=item["title"],
            requirement=rich_requirement,
            meta={"related_urls": item.get("related_urls", ""), "preconditions": item.get("preconditions", "")},
        )

        recommend_obj = {
            "case_code": item.get("case_code", ""),
            "feature_code": item.get("feature_code", ""),
            "case_type": item.get("case_type", ""),
            "design_method": item.get("design_method", ""),
            "priority": final_priority,
            "recommend_run": recommend_run,
            "recommend_reason": recommend_reason,
            "quality_warnings": quality_warnings,
            "automation_feasibility": feasibility,
            "related_urls": item.get("related_urls", ""),
            "test_data": item.get("test_data", ""),
            "assertion_design": item.get("assertion_design", ""),
            "key_locators": item.get("key_locators", ""),
            "data_cleanup": item.get("data_cleanup", ""),
            "remarks": item.get("remarks", ""),
            "captcha_contract": captcha_target,
            "is_captcha_target": captcha_target,
            "source_file": doc_record.original_filename,
            "source_row_no": item["row_no"],
        }

        step_lines = [s.strip() for s in item["steps"].replace("；", "\n").splitlines() if s.strip()]
        structured_steps = [
            {"step": idx + 1, "action": line, "expected": item["expected_result"] if idx == len(step_lines) - 1 else "操作正常响应"}
            for idx, line in enumerate(step_lines)
        ]

        # P1-9：按 (project_id, case_code / title) 幂等 Upsert，彻底杜绝重复导入放大用例队列
        existing_tc = _find_existing_case_for_upsert(db, project_id, item.get("case_code", ""), item["title"])
        if existing_tc:
            content_changed = (
                (existing_tc.natural_requirement or "") != rich_requirement
                or (existing_tc.expected_result or "") != item["expected_result"]
            )
            existing_tc.source_doc_id = doc_record.id
            existing_tc.source_row_no = item["row_no"]
            existing_tc.module_name = final_module
            existing_tc.title = item["title"]
            existing_tc.preconditions = item["preconditions"]
            existing_tc.natural_requirement = rich_requirement
            existing_tc.structured_steps_json = json.dumps(structured_steps, ensure_ascii=False)
            existing_tc.expected_result = item["expected_result"]
            existing_tc.ai_recommend_json = json.dumps(recommend_obj, ensure_ascii=False)
            if content_changed and (existing_tc.script_code or "").strip():
                existing_tc.script_stale = True
            tc = existing_tc
            updated_count += 1
        else:
            tc = TestCase(
                project_id=project_id,
                source_doc_id=doc_record.id,
                source_row_no=item["row_no"],
                module_name=final_module,
                title=item["title"],
                preconditions=item["preconditions"],
                natural_requirement=rich_requirement,
                structured_steps_json=json.dumps(structured_steps, ensure_ascii=False),
                expected_result=item["expected_result"],
                script_code="",
                ai_recommend_json=json.dumps(recommend_obj, ensure_ascii=False),
                script_stale=False,
                source_type="imported_case",
            )
            db.add(tc)
            db.flush()
            inserted_count += 1

        modules_count[final_module] = modules_count.get(final_module, 0) + 1
        if recommend_obj["recommend_run"]:
            recommended_case_ids.append(tc.id)

        created_cases.append(
            {
                "id": tc.id,
                "case_code": item.get("case_code", ""),
                "row_no": item["row_no"],
                "module_name": tc.module_name,
                "title": tc.title,
                "preconditions": tc.preconditions,
                "steps_text": item["steps"],
                "expected_result": tc.expected_result,
                "priority": recommend_obj["priority"],
                "automation_feasibility": feasibility,
                "related_urls": item.get("related_urls", ""),
                "recommend_run": recommend_obj["recommend_run"],
                "recommend_reason": recommend_obj["recommend_reason"],
                "quality_warnings": recommend_obj["quality_warnings"],
            }
        )

    dedup_notice = ""
    if is_duplicate_upload or updated_count > 0:
        dedup_notice = f"已触发幂等去重保护（新增 {inserted_count} 条，复用/更新已有 {updated_count} 条，未产生重复用例）。"

    analysis_report = {
        "mode": analysis_mode,
        "fallback_notice": fallback_notice,
        "summary": (dedup_notice + " " + analysis_summary).strip(),
        "recommended_strategy": recommended_strategy,
        "modules_summary": modules_count,
        "recommended_case_ids": recommended_case_ids,
        "is_duplicate_upload": is_duplicate_upload,
        "inserted_count": inserted_count,
        "updated_count": updated_count,
    }
    doc_record.total_rows = len(parsed_rows)
    doc_record.valid_rows = len(created_cases)
    doc_record.invalid_rows = len(validation_errors)
    doc_record.validation_errors_json = json.dumps(validation_errors, ensure_ascii=False)
    doc_record.ai_analysis_json = json.dumps(analysis_report, ensure_ascii=False)
    db.commit()

    return {
        "document_id": doc_record.id,
        "original_filename": doc_record.original_filename,
        "file_sha256": sha256,
        "is_duplicate_upload": is_duplicate_upload,
        "inserted_count": inserted_count,
        "updated_count": updated_count,
        "total_rows": doc_record.total_rows,
        "valid_rows": doc_record.valid_rows,
        "invalid_rows": doc_record.invalid_rows,
        "validation_errors": validation_errors,
        "analysis": analysis_report,
        "cases": created_cases,
        "readonly_notice": "原始测试用例文档已 100% 只读归档保存，平台绝不会修改您的原文档。",
    }


def export_cases_bytes(db: Session, project_id: int, fmt: str = "xlsx") -> Tuple[bytes, str, str]:
    """按指定格式（xlsx/csv/json）导出项目测试用例。"""
    ext = f".{fmt.lower().lstrip('.')}"
    serializer = SERIALIZERS.get(ext, SERIALIZERS[".xlsx"])
    rows = db.query(TestCase).filter(TestCase.project_id == project_id).order_by(TestCase.id.asc()).all()
    payload = []
    for c in rows:
        try:
            steps_obj = json.loads(c.structured_steps_json or "[]")
            steps_text = "\n".join([f"{s.get('step', i+1)}. {s.get('action', '')}" for i, s in enumerate(steps_obj)])
        except Exception:
            steps_text = c.natural_requirement or ""
        payload.append(
            {
                "module_name": c.module_name,
                "title": c.title,
                "preconditions": c.preconditions,
                "steps": steps_text,
                "expected_result": c.expected_result,
                "source_type": c.source_type,
            }
        )
    return serializer.dump(payload)


def build_case_template_bytes(fmt: str = "xlsx") -> Tuple[bytes, str, str]:
    """生成标准测试用例导入模板。"""
    sample = [
        {
            "module_name": "购物车与结算",
            "title": "登录加购耳机并核销SAVE30优惠券结算下单",
            "preconditions": "商城沙盒已重置，存在账号 buyer01/123456",
            "steps": "1. 打开演示商城首页\n2. 登录 buyer01/123456\n3. 搜索耳机并加入购物车\n4. 进入购物车输入 SAVE30 核销优惠券\n5. 点击去结算下单",
            "expected_result": "核销优惠券后应付金额为 269.00 元，提示下单成功",
            "source_type": "imported_case",
        },
        {
            "module_name": "商品检索",
            "title": "关键词搜索机械键盘并查看商品评价",
            "preconditions": "商品目录加载正常",
            "steps": "1. 在顶部搜索框输入 键盘\n2. 点击搜索按钮\n3. 点击机械键盘查看详情",
            "expected_result": "精准命中机械键盘且详情弹窗展示评价列表",
            "source_type": "imported_case",
        },
        {
            "module_name": "收货地址",
            "title": "新增默认收货地址并验证保存提示",
            "preconditions": "已进入演示商城",
            "steps": "1. 点击顶栏收货地址按钮\n2. 填写收货人、手机号与详细地址\n3. 点击保存收货地址",
            "expected_result": "提示收货地址保存成功",
            "source_type": "imported_case",
        },
    ]
    ext = f".{fmt.lower().lstrip('.')}"
    serializer = SERIALIZERS.get(ext, SERIALIZERS[".xlsx"])
    data, _, mime = serializer.dump(sample)
    return data, f"测试用例导入模板{ext}", mime
