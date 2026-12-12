"""用户自定义定位元素库管理服务（100% 只读原文件归档 + 部分容错校验 + AI 优先匹配 + 修订副本导出）。"""

import csv
import hashlib
import io
import json
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Dict, Any, List, Optional, Tuple
from urllib.parse import urlparse

import openpyxl
import yaml
from sqlalchemy.orm import Session

from ..config import UPLOADS_READONLY_DIR, ensure_directories
from ..models import LocatorElement, UploadedDocument, TestCase

BJ_TZ = timezone(timedelta(hours=8))
VALID_LOCATOR_TYPES = {"role", "testid", "label", "placeholder", "text", "css", "xpath"}


def _save_readonly_upload(project_id: int, doc_type: str, filename: str, raw_bytes: bytes) -> Tuple[Path, str]:
    """将用户上传的原始文档原封不动写入只读归档目录，返回路径与 SHA-256 校验值。"""
    ensure_directories()
    sha256 = hashlib.sha256(raw_bytes).hexdigest()
    ts = datetime.now(BJ_TZ).strftime("%Y%m%d_%H%M%S")
    safe_name = Path(filename).name.replace(" ", "_")
    target = UPLOADS_READONLY_DIR / f"p{project_id}_{doc_type}_{ts}_{safe_name}"
    target.write_bytes(raw_bytes)
    return target, sha256


def _parse_locator_rows(filename: str, raw_bytes: bytes) -> List[Tuple[int, Dict[str, Any]]]:
    """按扩展名解析 JSON / YAML / CSV / Excel，返回 (原始行号, 行字典) 列表。"""
    ext = Path(filename).suffix.lower()
    rows: List[Tuple[int, Dict[str, Any]]] = []
    if ext == ".json":
        data = json.loads(raw_bytes.decode("utf-8-sig"))
        items = data if isinstance(data, list) else data.get("locators", [])
        for idx, it in enumerate(items, start=1):
            rows.append((idx, it if isinstance(it, dict) else {}))
    elif ext in (".yaml", ".yml"):
        data = yaml.safe_load(raw_bytes.decode("utf-8-sig"))
        items = data if isinstance(data, list) else (data.get("locators", []) if isinstance(data, dict) else [])
        for idx, it in enumerate(items, start=1):
            rows.append((idx, it if isinstance(it, dict) else {}))
    elif ext == ".csv":
        text = raw_bytes.decode("utf-8-sig")
        reader = csv.DictReader(io.StringIO(text))
        for idx, it in enumerate(reader, start=2):
            rows.append((idx, dict(it)))
    elif ext in (".xlsx", ".xls"):
        wb = openpyxl.load_workbook(io.BytesIO(raw_bytes), data_only=True)
        ws = wb.active
        all_rows = list(ws.iter_rows(values_only=True))
        if not all_rows:
            return []
        headers = [str(h or "").strip() for h in all_rows[0]]
        for idx, vals in enumerate(all_rows[1:], start=2):
            if all(v is None or str(v).strip() == "" for v in vals):
                continue
            item = {headers[i]: ("" if i >= len(vals) or vals[i] is None else str(vals[i]).strip()) for i in range(len(headers))}
            rows.append((idx, item))
    else:
        raise ValueError(f"不支持的定位元素文件格式：{ext}（仅支持 .json / .yaml / .yml / .csv / .xlsx）")
    return rows


def _normalize_locator_dict(raw: Dict[str, Any]) -> Dict[str, str]:
    """兼容中英文表头列名。"""
    def pick(*keys: str, default: str = "") -> str:
        for k in keys:
            for rk, rv in raw.items():
                if str(rk).strip().lower() == k.lower() and rv is not None and str(rv).strip() != "":
                    return str(rv).strip()
        return default

    return {
        "page_name": pick("page_name", "页面名称", "所属页面", "page", default="默认页面"),
        "page_url_pattern": pick("page_url_pattern", "页面路径", "url", "path", default="/"),
        "element_name": pick("element_name", "元素名称", "名称", "name"),
        "locator_type": pick("locator_type", "定位方式", "类型", "type", default="css").lower(),
        "locator_value": pick("locator_value", "定位表达式", "定位值", "selector", "value"),
        "description": pick("description", "说明", "备注", "desc", default=""),
    }


def _validate_locator_entry(row_no: int, item: Dict[str, str]) -> List[str]:
    errs: List[str] = []
    if not item["element_name"]:
        errs.append("缺少必填列：元素名称（element_name）")
    if not item["locator_value"]:
        errs.append("缺少必填列：定位表达式（locator_value）")
    if item["locator_type"] not in VALID_LOCATOR_TYPES:
        errs.append(f"定位方式 `{item['locator_type']}` 不合法，仅支持：{', '.join(sorted(VALID_LOCATOR_TYPES))}")
    if item["locator_type"] == "xpath" and not item["locator_value"].startswith(("/", "(", ".")):
        errs.append("XPath 表达式语法疑似错误（通常应以 / 或 // 开头）")
    if item["locator_type"] == "css" and item["locator_value"].count("[") != item["locator_value"].count("]"):
        errs.append("CSS 选择器中括号未成对闭合")
    return errs


def import_locator_file(db: Session, project_id: int, filename: str, raw_bytes: bytes) -> Dict[str, Any]:
    """
    第 17 / 35 / 38 项决策：
    - 原始文件 100% 只读归档保存（绝不修改）
    - 部分容错校验：合法行入库，错误行返回精确行号与原因清单
    - 定位库更新后自动标记该项目关联脚本 script_stale=True 提醒重新生成
    """
    saved_path, sha256 = _save_readonly_upload(project_id, "locator_doc", filename, raw_bytes)
    parsed_rows = _parse_locator_rows(filename, raw_bytes)

    valid_items: List[LocatorElement] = []
    validation_errors: List[Dict[str, Any]] = []

    doc_record = UploadedDocument(
        project_id=project_id,
        doc_type="locator_doc",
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

    for row_no, raw in parsed_rows:
        norm = _normalize_locator_dict(raw)
        errs = _validate_locator_entry(row_no, norm)
        if errs:
            validation_errors.append(
                {
                    "row_no": row_no,
                    "element_name": norm["element_name"] or "(未命名)",
                    "errors": errs,
                    "raw": raw,
                }
            )
            continue

        existing = (
            db.query(LocatorElement)
            .filter(
                LocatorElement.project_id == project_id,
                LocatorElement.page_name == norm["page_name"],
                LocatorElement.element_name == norm["element_name"],
            )
            .first()
        )
        if existing:
            existing.page_url_pattern = norm["page_url_pattern"]
            existing.locator_type = norm["locator_type"]
            existing.locator_value = norm["locator_value"]
            existing.description = norm["description"]
            existing.source_file = Path(filename).name
            existing.source_doc_id = doc_record.id
            existing.source_row_no = row_no
            valid_items.append(existing)
        else:
            el = LocatorElement(
                project_id=project_id,
                source_doc_id=doc_record.id,
                source_row_no=row_no,
                page_name=norm["page_name"],
                page_url_pattern=norm["page_url_pattern"],
                element_name=norm["element_name"],
                locator_type=norm["locator_type"],
                locator_value=norm["locator_value"],
                description=norm["description"],
                source_file=Path(filename).name,
            )
            db.add(el)
            valid_items.append(el)

    doc_record.valid_rows = len(valid_items)
    doc_record.invalid_rows = len(validation_errors)
    doc_record.validation_errors_json = json.dumps(validation_errors, ensure_ascii=False)
    # 标记该项目已有脚本建议重新同步（第 28 项）
    if valid_items:
        db.query(TestCase).filter(TestCase.project_id == project_id, TestCase.script_code != "").update(
            {TestCase.script_stale: True}
        )
    db.commit()

    return {
        "document_id": doc_record.id,
        "original_filename": doc_record.original_filename,
        "file_sha256": sha256,
        "total_rows": doc_record.total_rows,
        "valid_rows": doc_record.valid_rows,
        "invalid_rows": doc_record.invalid_rows,
        "validation_errors": validation_errors,
        "readonly_notice": "原始定位文档已安全只读归档，平台任何操作均不会修改您的原文件。",
    }


def match_project_locators(
    db: Session,
    project_id: int,
    target_urls: Optional[List[str]] = None,
    module_name: str = "",
    title: str = "",
    requirement: str = "",
    max_items: int = 100,
) -> List[Dict[str, Any]]:
    """
    提取项目的用户自定义定位元素库，按与当前用例目标页面 URL / 模块 / 标题的相关度智能排序返回，
    避免大型定位库（如 139 条）因按字母序硬截断而丢弃目标页关键元素。
    """
    rows = (
        db.query(LocatorElement)
        .filter(LocatorElement.project_id == project_id)
        .order_by(LocatorElement.page_name.asc(), LocatorElement.id.asc())
        .all()
    )
    if not rows:
        return []

    target_paths: List[str] = []
    for u in (target_urls or []):
        try:
            p = (urlparse((u or "").strip()).path or "/").lower()
            if p and p not in target_paths:
                target_paths.append(p)
        except Exception:
            pass

    ctx_text = f"{module_name} {title} {requirement}".lower()
    has_ctx = bool(target_paths or ctx_text.strip())

    scored: List[Tuple[int, int, LocatorElement]] = []
    for idx, r in enumerate(rows):
        score = 0
        if has_ctx:
            pat = (r.page_url_pattern or "").strip().lower()
            pname = (r.page_name or "").strip().lower()
            ename = (r.element_name or "").strip().lower()
            if pat and target_paths:
                for tp in target_paths:
                    if pat == tp or (pat != "/" and (pat in tp or tp in pat)):
                        score += 120
                        break
                    if "/goods-" in pat and "/goods-" in tp:
                        score += 110
                        break
                    if "/search" in pat and "/search" in tp:
                        score += 100
                        break
                    if "/order" in pat and "/order" in tp:
                        score += 100
                        break
            if pname:
                clean_pname = pname.split("（")[0].split("(")[0].strip()
                if clean_pname and clean_pname in ctx_text:
                    score += 60
                else:
                    for kw in ("登录", "注册", "找回密码", "首页", "分类", "搜索", "商品详情", "购物车", "地址", "订单", "结算", "个人中心", "收藏", "足迹", "积分", "售后", "404"):
                        if kw in pname and kw in ctx_text:
                            score += 45
                            break
            if ename and ename in ctx_text:
                score += 35
            if r.locator_value and len(r.locator_value) >= 4 and r.locator_value.lower() in ctx_text:
                score += 50
            if pat == "/" or "商城首页" in pname:
                score += 15
        scored.append((-score, idx, r))

    scored.sort(key=lambda x: (x[0], x[1]))
    chosen = [item[2] for item in scored[: max(1, max_items)]]
    return [
        {
            "id": r.id,
            "page_name": r.page_name,
            "page_url_pattern": r.page_url_pattern,
            "element_name": r.element_name,
            "locator_type": r.locator_type,
            "locator_value": r.locator_value,
            "description": r.description,
            "source_file": r.source_file,
            "source_row_no": r.source_row_no,
        }
        for r in chosen
    ]


def build_locator_template_bytes(fmt: str = "xlsx") -> Tuple[bytes, str, str]:
    """生成标准定位元素模板文件（支持 xlsx / csv / json / yaml）。"""
    sample = [
        {
            "page_name": "登录弹窗",
            "page_url_pattern": "/mall",
            "element_name": "用户名输入框",
            "locator_type": "testid",
            "locator_value": "login-username",
            "description": "演示商城登录用户名输入框",
        },
        {
            "page_name": "商品首页",
            "page_url_pattern": "/mall",
            "element_name": "商品搜索框",
            "locator_type": "testid",
            "locator_value": "search-input",
            "description": "顶栏商品搜索输入框",
        },
    ]
    fmt = fmt.lower()
    if fmt == "json":
        return json.dumps(sample, ensure_ascii=False, indent=2).encode("utf-8"), "定位元素模板.json", "application/json"
    if fmt in ("yaml", "yml"):
        return yaml.safe_dump(sample, allow_unicode=True, sort_keys=False).encode("utf-8"), "定位元素模板.yaml", "text/yaml"
    if fmt == "csv":
        buf = io.StringIO()
        writer = csv.DictWriter(buf, fieldnames=list(sample[0].keys()))
        writer.writeheader()
        writer.writerows(sample)
        return buf.getvalue().encode("utf-8-sig"), "定位元素模板.csv", "text/csv"

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "自定义定位元素"
    headers = ["page_name", "page_url_pattern", "element_name", "locator_type", "locator_value", "description"]
    ws.append(headers)
    for row in sample:
        ws.append([row[h] for h in headers])
    out = io.BytesIO()
    wb.save(out)
    return (
        out.getvalue(),
        "定位元素模板.xlsx",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


def export_locators_revision_copy(db: Session, project_id: int, fmt: str = "xlsx") -> Tuple[bytes, str, str]:
    """导出当前项目定位库的“修订建议版副本”（另存为导出，绝不改动原始上传文档）。"""
    items = match_project_locators(db, project_id)
    fmt = fmt.lower()
    if fmt == "json":
        return json.dumps(items, ensure_ascii=False, indent=2).encode("utf-8"), "定位元素_修订建议副本.json", "application/json"
    if fmt in ("yaml", "yml"):
        return yaml.safe_dump(items, allow_unicode=True, sort_keys=False).encode("utf-8"), "定位元素_修订建议副本.yaml", "text/yaml"
    if fmt == "csv":
        buf = io.StringIO()
        fields = ["page_name", "page_url_pattern", "element_name", "locator_type", "locator_value", "description", "source_file"]
        writer = csv.DictWriter(buf, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(items)
        return buf.getvalue().encode("utf-8-sig"), "定位元素_修订建议副本.csv", "text/csv"

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "定位元素修订建议副本"
    headers = ["page_name", "page_url_pattern", "element_name", "locator_type", "locator_value", "description", "source_file"]
    ws.append(headers)
    for it in items:
        ws.append([it.get(h, "") for h in headers])
    out = io.BytesIO()
    wb.save(out)
    return (
        out.getvalue(),
        "定位元素_修订建议副本.xlsx",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
