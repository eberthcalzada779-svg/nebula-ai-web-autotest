"""DOM 多视图探测、AI 双产出生成、上传用例大模型智能体检与预览勾选、脚本10版快照回滚与独立脚本下载路由。"""

import io
import json
import re
from typing import List, Optional, Dict, Any
from urllib.parse import quote

from fastapi import APIRouter, Depends, UploadFile, File, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from sqlalchemy.orm import Session

from ..database import get_db
from ..models import User, Project, TestCase, ScriptVersion
from ..core_utils import AppError, ok_response, get_current_user, format_bj_str
from ..services.dom_extractor import probe_urls_dom
from ..services.locator_manager import match_project_locators
from ..services.case_analyzer import (
    upload_and_analyze_cases,
    export_cases_bytes,
    build_case_template_bytes,
)
from ..services.script_generator import generate_case_and_script, save_script_version
from ..services.ast_guard import validate_script_ast
from ..services.script_exporter import build_standalone_script
from ..services.storage_cleaner import purge_cases_completely

router = APIRouter(tags=["AI用例生成与脚本管理"])


class DomProbeIn(BaseModel):
    project_id: int
    extra_urls: List[str] = []
    scan_mall_modals: bool = True


class GenerateIn(BaseModel):
    project_id: int
    title: str = ""
    module_name: str = "核心功能"
    requirement: str
    extra_urls: List[str] = []
    dom_elements: Optional[List[Dict[str, Any]]] = None
    case_id: Optional[int] = None


class CaseUpdateIn(BaseModel):
    module_name: Optional[str] = None
    title: Optional[str] = None
    preconditions: Optional[str] = None
    natural_requirement: Optional[str] = None
    expected_result: Optional[str] = None
    script_code: Optional[str] = None
    change_note: str = "页面手动编辑保存"


class BatchDeleteCasesIn(BaseModel):
    case_ids: List[int]


def _serialize_case(c: TestCase) -> Dict[str, Any]:
    return {
        "id": c.id,
        "project_id": c.project_id,
        "source_doc_id": c.source_doc_id,
        "source_row_no": c.source_row_no,
        "module_name": c.module_name,
        "title": c.title,
        "preconditions": c.preconditions,
        "natural_requirement": c.natural_requirement,
        "structured_steps": json.loads(c.structured_steps_json or "[]"),
        "expected_result": c.expected_result,
        "script_code": c.script_code,
        "has_script": bool((c.script_code or "").strip()),
        "ai_recommend": json.loads(c.ai_recommend_json or "{}"),
        "script_stale": c.script_stale,
        "gen_duration_sec": c.gen_duration_sec,
        "source_type": c.source_type,
        "updated_at": format_bj_str(c.updated_at),
    }


@router.post("/api/ai/probe-dom")
def probe_dom(payload: DomProbeIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    project = db.query(Project).filter(Project.id == payload.project_id).first()
    if not project:
        raise AppError("项目不存在", code=404)
    urls = [project.base_url] + [u for u in payload.extra_urls if u.strip()]
    try:
        dom_res = probe_urls_dom(
            urls=urls,
            timeout_sec=project.timeout_sec,
            viewport_width=project.viewport_width,
            viewport_height=project.viewport_height,
            storage_state_path=project.storage_state_path or "",
            scan_mall_modals=payload.scan_mall_modals,
        )
        locators = match_project_locators(db, project.id)
        dom_res["matched_user_locator_count"] = len(locators)
        return ok_response(dom_res, "页面多视图 DOM 精简探测完成")
    except Exception as exc:
        raise AppError(f"页面 DOM 探测失败：{exc}", code=400)


@router.post("/api/ai/generate")
def ai_generate(payload: GenerateIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    project = db.query(Project).filter(Project.id == payload.project_id).first()
    if not project:
        raise AppError("项目不存在", code=404)
    existing = None
    if payload.case_id:
        existing = db.query(TestCase).filter(TestCase.id == payload.case_id, TestCase.project_id == project.id).first()
    try:
        res = generate_case_and_script(
            db=db,
            project=project,
            requirement=payload.requirement.strip(),
            title=payload.title.strip(),
            module_name=payload.module_name.strip() or "核心功能",
            extra_urls=payload.extra_urls,
            dom_elements=payload.dom_elements,
            existing_case=existing,
        )
        return ok_response(
            {
                "case": _serialize_case(res["case"]),
                "ast_check": res["ast_check"],
                "dom_meta": res["dom_meta"],
                "used_user_locators": res["used_user_locators"],
                "mode": res["mode"],
                "fallback_notice": res["fallback_notice"],
            },
            "AI 测试用例与自动化脚本生成成功",
        )
    except Exception as exc:
        raise AppError(f"AI 生成失败：{exc}", code=400)


@router.get("/api/cases")
def list_cases(
    project_id: int,
    module_name: str = "",
    keyword: str = "",
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    q = db.query(TestCase).filter(TestCase.project_id == project_id)
    if module_name and module_name != "全部":
        q = q.filter(TestCase.module_name == module_name)
    rows = q.order_by(TestCase.id.desc()).all()
    kw = keyword.strip().lower()
    result = []
    for c in rows:
        if kw and kw not in (c.title + c.module_name + (c.natural_requirement or "")).lower():
            continue
        result.append(_serialize_case(c))
    return ok_response(result)


@router.put("/api/cases/{case_id}")
def update_case(case_id: int, payload: CaseUpdateIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    c = db.query(TestCase).filter(TestCase.id == case_id).first()
    if not c:
        raise AppError("测试用例不存在", code=404)

    req_changed = False
    if payload.module_name is not None:
        c.module_name = payload.module_name.strip() or c.module_name
    if payload.title is not None:
        c.title = payload.title.strip() or c.title
    if payload.preconditions is not None:
        c.preconditions = payload.preconditions
    if payload.natural_requirement is not None and payload.natural_requirement != c.natural_requirement:
        c.natural_requirement = payload.natural_requirement
        req_changed = True
    if payload.expected_result is not None and payload.expected_result != c.expected_result:
        c.expected_result = payload.expected_result
        req_changed = True

    if payload.script_code is not None and payload.script_code != c.script_code:
        if payload.script_code.strip():
            ast_res = validate_script_ast(payload.script_code)
            if not ast_res["safe"]:
                raise AppError("脚本未通过 AST 安全白名单校验：" + "; ".join(ast_res["errors"]))
        c.script_code = payload.script_code
        c.script_stale = False
        save_script_version(db, c, payload.script_code, "manual_edit", payload.change_note)
    elif req_changed and c.script_code:
        c.script_stale = True

    db.commit()
    db.refresh(c)
    return ok_response(_serialize_case(c), "测试用例已更新并保存脚本版本快照")


@router.delete("/api/cases/{case_id}")
def delete_case(case_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """彻底删除单条测试用例及其关联执行记录、脚本快照与全部磁盘物理产物（原上传文档只读保留）。"""
    c = db.query(TestCase).filter(TestCase.id == case_id).first()
    if not c:
        raise AppError("测试用例不存在", code=404)
    res = purge_cases_completely(db, [case_id])
    return ok_response(
        {"deleted_id": case_id, **res},
        f"测试用例已彻底删除（连带清理关联执行 {res['deleted_run_count']} 条、物理产物 {res['removed_artifacts']} 项）",
    )


@router.post("/api/cases/batch-delete")
def batch_delete_cases(payload: BatchDeleteCasesIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """批量彻底删除勾选的测试用例及其关联执行记录、版本快照与磁盘物理产物（原上传文档只读保留）。"""
    if not payload.case_ids:
        raise AppError("请至少勾选一条待删除的测试用例")
    res = purge_cases_completely(db, payload.case_ids)
    return ok_response(
        res,
        f"已彻底批量删除 {res['deleted_case_count']} 条测试用例（同步清理关联执行 {res['deleted_run_count']} 条、物理产物 {res['removed_artifacts']} 项）",
    )


@router.get("/api/cases/{case_id}/versions")
def list_script_versions(case_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    rows = (
        db.query(ScriptVersion)
        .filter(ScriptVersion.test_case_id == case_id)
        .order_by(ScriptVersion.version_no.desc())
        .all()
    )
    return ok_response(
        [
            {
                "id": v.id,
                "version_no": v.version_no,
                "change_source": v.change_source,
                "change_note": v.change_note,
                "script_code": v.script_code,
                "created_at": format_bj_str(v.created_at),
            }
            for v in rows
        ]
    )


@router.post("/api/cases/{case_id}/versions/{version_id}/rollback")
def rollback_script_version(
    case_id: int,
    version_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    c = db.query(TestCase).filter(TestCase.id == case_id).first()
    v = db.query(ScriptVersion).filter(ScriptVersion.id == version_id, ScriptVersion.test_case_id == case_id).first()
    if not c or not v:
        raise AppError("用例或历史脚本版本不存在", code=404)
    c.script_code = v.script_code
    c.script_stale = False
    save_script_version(db, c, v.script_code, "rollback", f"回滚至历史版本 v{v.version_no}")
    db.commit()
    return ok_response(_serialize_case(c), f"已成功回滚至 v{v.version_no}")


@router.get("/api/cases/{case_id}/standalone-script")
def download_case_standalone_script(case_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    c = db.query(TestCase).filter(TestCase.id == case_id).first()
    if not c:
        raise AppError("测试用例不存在", code=404)
    if not (c.script_code or "").strip():
        raise AppError("该用例尚未生成测试脚本")
    safe_name = re.sub(r"[^a-zA-Z0-9_\u4e00-\u9fa5]+", "_", c.title)[:32].strip("_") or f"case_{c.id}"
    fname = f"test_{safe_name}.py"
    try:
        code = build_standalone_script(c, c.project, None, None, output_filename=fname, allow_empty=False)
    except ValueError as exc:
        raise AppError(str(exc), code=400)
    return StreamingResponse(
        io.BytesIO(code.encode("utf-8")),
        media_type="text/x-python; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(fname)}"},
    )


@router.post("/api/cases/upload-analyze")
async def upload_cases_and_ai_analyze(
    project_id: int = Query(...),
    auto_ai_analyze: bool = Query(default=True),
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """第 35 / 36 / 38 项决策：只读上传测试用例 + 部分容错校验 + 第三方大模型分批分析，返回预览打勾表单数据。"""
    raw = await file.read()
    try:
        res = upload_and_analyze_cases(
            db=db,
            project_id=project_id,
            filename=file.filename or "cases.xlsx",
            raw_bytes=raw,
            auto_ai_analyze=auto_ai_analyze,
        )
        return ok_response(
            res,
            f"解析与体检完成：有效用例 {res['valid_rows']} 条，异常 {res['invalid_rows']} 条（原始文件已只读归档）",
        )
    except Exception as exc:
        raise AppError(f"上传分析测试用例失败：{exc}", code=400)


@router.get("/api/cases/template")
def download_case_template(fmt: str = "xlsx"):
    data, fname, mime = build_case_template_bytes(fmt)
    return StreamingResponse(
        io.BytesIO(data),
        media_type=mime,
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(fname)}"},
    )


@router.get("/api/cases/export")
def export_project_cases(
    project_id: int,
    fmt: str = "xlsx",
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    data, fname, mime = export_cases_bytes(db, project_id, fmt)
    return StreamingResponse(
        io.BytesIO(data),
        media_type=mime,
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(fname)}"},
    )
