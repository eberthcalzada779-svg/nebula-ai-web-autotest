"""用户自定义定位元素库管理服务（100% 只读原文件归档 + 部分容错校验 + AI 优先匹配 + 修订副本导出）。"""

import csv
import hashlib
import io
import json
import re
from collections import Counter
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


def _norm_locator_path(path_or_url: str) -> str:
    """将 URL 或页面路径归一化为小写 path（空串与根路径统一为 '/'，非根路径去掉尾斜杠）。"""
    raw = (path_or_url or "").strip()
    if not raw:
        return "/"
    try:
        parsed = urlparse(raw)
        path = (parsed.path or "/").strip().lower()
    except Exception:
        path = raw.lower()
    if path != "/" and path.endswith("/"):
        path = path.rstrip("/")
    return path or "/"


def _extract_path_tokens(path_str: str) -> List[str]:
    """从 URL 路径中提取通用语义分段 token（剥离常见动态后缀与纯数字 ID）。"""
    clean = _norm_locator_path(path_str)
    clean = re.sub(r"\.(html?|php|aspx?|jsp|do)$", "", clean)
    raw_parts = [p for p in re.split(r"[/\-_.]+", clean) if p]
    tokens: List[str] = []
    for p in raw_parts:
        if p.isdigit() or len(p) <= 1:
            continue
        if p not in tokens:
            tokens.append(p)
    return tokens


_STOP_ZH_TOKENS = {"页面", "模块", "元素", "控件", "区域", "默认"}


def _tokenize_bilingual(text: str) -> set:
    """通用中英文分词（英文词 + 中文连续片断及 2-gram），零站点词表硬编码。"""
    if not text:
        return set()
    low = text.lower()
    tokens = set(re.findall(r"[a-z0-9_]{2,}", low))
    for seg in re.findall(r"[\u4e00-\u9fff]{2,}", low):
        if len(seg) <= 8 and seg not in _STOP_ZH_TOKENS:
            tokens.add(seg)
        for i in range(len(seg) - 1):
            bg = seg[i : i + 2]
            if bg not in _STOP_ZH_TOKENS:
                tokens.add(bg)
    return tokens


_GENERIC_WRITE_WORDS = (
    "加入", "添加", "新增", "创建", "下单", "结算", "提交", "修改", "编辑", "更新",
    "删除", "移除", "清空", "取消", "保存", "注册", "退出", "支付", "确认收货",
    "购物车", "收货地址", "收藏", "try:", "finally:",
)

_GENERIC_ANCHOR_WORDS = (
    "首页", "入口", "导航", "登录", "搜索", "列表", "详情", "加入", "添加", "提交",
    "确认", "确定", "保存", "弹窗", "菜单", "分类", "结算",
    "home", "index", "login", "search", "list", "detail", "add", "submit",
    "confirm", "save", "modal", "dialog", "menu", "checkout", "ok", "btn",
)


def _infer_stateful_write_context(
    title: str,
    module_name: str,
    requirement: str,
    target_urls: Optional[List[str]],
) -> bool:
    """纯通用有状态写特征识别（用于 is_stateful_write 未显式传入时的默认判断）。"""
    combined = f"{module_name} {title} {requirement}".strip()
    if not combined and not target_urls:
        return False
    low = combined.lower()
    if any(w in low for w in _GENERIC_WRITE_WORDS):
        return True
    if re.search(r"\b(POST|PUT|DELETE|PATCH)\b", combined, re.I):
        return True
    return False


def match_project_locators(
    db: Session,
    project_id: int,
    target_urls: Optional[List[str]] = None,
    module_name: str = "",
    title: str = "",
    requirement: str = "",
    max_items: int = 100,
    is_stateful_write: Optional[bool] = None,
) -> List[Dict[str, Any]]:
    """
    提取项目的用户自定义定位元素库，按与当前用例目标页面 URL 路径段重合度、
    元素名/页面名/描述中英文分词匹配与页面频次权重智能排序返回；
    对于有状态写用例，在预算内固定保留 Top 8~10 条项目定位库高频通用前置锚点，
    消除跨多页前置链路的结构性盲区，同时 100% 保持站点无关通用性。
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
    target_path_tokens_list: List[List[str]] = []
    for u in (target_urls or []):
        try:
            p = _norm_locator_path(u)
            if p and p not in target_paths:
                target_paths.append(p)
                target_path_tokens_list.append(_extract_path_tokens(p))
        except Exception:
            pass
    target_paths_set = set(target_paths)

    # 统计项目内各规范化页面路径的元素频次，作为通用结构权重依据
    page_freq: Counter = Counter(_norm_locator_path(r.page_url_pattern or "/") for r in rows)
    max_page_freq = max(page_freq.values()) if page_freq else 1

    ctx_text = f"{module_name} {title} {requirement}".lower()
    ctx_tokens = _tokenize_bilingual(ctx_text)
    has_ctx = bool(target_paths or ctx_text.strip())

    scored: List[Tuple[int, int, LocatorElement]] = []
    row_norm_paths: Dict[int, str] = {}
    for idx, r in enumerate(rows):
        norm_pat = _norm_locator_path(r.page_url_pattern or "/")
        row_norm_paths[r.id] = norm_pat
        score = 0
        if has_ctx:
            pat = (r.page_url_pattern or "").strip().lower()
            pname = (r.page_name or "").strip().lower()
            ename = (r.element_name or "").strip().lower()
            desc = (r.description or "").strip().lower()

            # 1. 通用 URL 路径段重合度打分（零单站路径前缀硬编码）
            if pat and target_paths:
                pat_tokens = _extract_path_tokens(norm_pat)
                best_url_score = 0
                for tp, tp_tokens in zip(target_paths, target_path_tokens_list):
                    if norm_pat == tp:
                        best_url_score = max(best_url_score, 130)
                        break
                    if norm_pat != "/" and (norm_pat in tp or tp in norm_pat):
                        best_url_score = max(best_url_score, 110)
                        continue
                    if pat_tokens and tp_tokens:
                        overlap = set(pat_tokens) & set(tp_tokens)
                        if overlap:
                            union_len = max(len(set(pat_tokens) | set(tp_tokens)), 1)
                            ratio_score = int(round((len(overlap) / union_len) * 90))
                            first_seg_bonus = 20 if pat_tokens[0] == tp_tokens[0] else 0
                            best_url_score = max(best_url_score, min(105, ratio_score + first_seg_bonus + len(overlap) * 12))
                score += best_url_score

            # 2. 页面名、元素名、描述的中英文分词匹配（零固定业务词表硬编码）
            if pname:
                clean_pname = pname.split("（")[0].split("(")[0].strip()
                if clean_pname and clean_pname in ctx_text:
                    score += 60
                elif ctx_tokens:
                    p_hits = len(_tokenize_bilingual(clean_pname) & ctx_tokens)
                    if p_hits:
                        score += min(48, p_hits * 16)

            if ename:
                if ename in ctx_text:
                    score += 40
                elif ctx_tokens:
                    e_hits = len(_tokenize_bilingual(ename) & ctx_tokens)
                    if e_hits:
                        score += min(32, e_hits * 12)

            if desc and ctx_tokens:
                d_hits = len(_tokenize_bilingual(desc) & ctx_tokens)
                if d_hits:
                    score += min(24, d_hits * 8)

            if r.locator_value and len(r.locator_value) >= 4 and r.locator_value.lower() in ctx_text:
                score += 50

            # 3. 通用根路径与页面频次结构权重
            if norm_pat == "/":
                score += 15
            freq_bonus = int(round((page_freq.get(norm_pat, 1) / max(1, max_page_freq)) * 10))
            score += freq_bonus

        scored.append((-score, idx, r))

    scored.sort(key=lambda x: (x[0], x[1]))
    budget = max(1, max_items)

    effective_stateful = (
        bool(is_stateful_write)
        if is_stateful_write is not None
        else _infer_stateful_write_context(title, module_name, requirement, target_urls)
    )

    if effective_stateful and len(rows) > budget:
        anchor_quota = min(10, max(8, round(budget * 0.3))) if budget >= 20 else max(1, budget // 3)
        primary_quota = max(1, budget - anchor_quota)
        primary_chosen = [item[2] for item in scored[:primary_quota]]
        primary_ids = {r.id for r in primary_chosen}

        # 从其余库内定位元素中筛选 Top 8~10 条通用前置锚点（根路径 / 入口、高频列表/详情/提交/确认弹窗基础交互）
        anchor_candidates: List[Tuple[int, int, int, LocatorElement]] = []
        for idx, r in enumerate(rows):
            if r.id in primary_ids:
                continue
            norm_pat = row_norm_paths.get(r.id, "/")
            ename_low = (r.element_name or "").lower()
            pname_low = (r.page_name or "").lower()
            desc_low = (r.description or "").lower()
            combined_low = f"{pname_low} {ename_low} {desc_low}"

            a_score = 0
            if norm_pat == "/":
                a_score += 45
            elif norm_pat not in target_paths_set:
                a_score += 8
            a_score += int(round((page_freq.get(norm_pat, 1) / max(1, max_page_freq)) * 25))
            if any(w in ename_low for w in _GENERIC_ANCHOR_WORDS):
                a_score += 28
            elif any(w in combined_low for w in _GENERIC_ANCHOR_WORDS):
                a_score += 18
            if (r.locator_type or "").lower() in ("testid", "role", "css", "label"):
                a_score += 5
            anchor_candidates.append((-a_score, -page_freq.get(norm_pat, 1), idx, r))

        anchor_candidates.sort(key=lambda x: (x[0], x[1], x[2]))
        anchor_chosen = [item[3] for item in anchor_candidates[:anchor_quota]]
        chosen = primary_chosen + anchor_chosen
        if len(chosen) < budget:
            used_ids = {r.id for r in chosen}
            for _, _, r in scored:
                if r.id not in used_ids:
                    chosen.append(r)
                    used_ids.add(r.id)
                if len(chosen) >= budget:
                    break
    else:
        chosen = [item[2] for item in scored[:budget]]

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
