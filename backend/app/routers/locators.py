"""用户自定义定位元素库 CRUD、只读原件上传校验、模板与修订建议副本下载路由。"""

import io
import json
from typing import List, Optional
from urllib.parse import quote

from fastapi import APIRouter, Depends, UploadFile, File, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from sqlalchemy.orm import Session

from ..database import get_db
from ..models import User, LocatorElement, UploadedDocument, TestCase
from ..core_utils import AppError, ok_response, get_current_user, format_bj_str
from ..services.locator_manager import (
    import_locator_file,
    build_locator_template_bytes,
    export_locators_revision_copy,
    VALID_LOCATOR_TYPES,
)

router = APIRouter(prefix="/api/locators", tags=["自定义定位元素库"])


class LocatorIn(BaseModel):
    project_id: int
    page_name: str = "默认页面"
    page_url_pattern: str = "/"
    element_name: str
    locator_type: str = "testid"
    locator_value: str
    description: str = ""


class BatchDeleteLocatorsIn(BaseModel):
    locator_ids: List[int]


@router.get("")
def list_locators(
    project_id: int,
    keyword: str = "",
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    q = db.query(LocatorElement).filter(LocatorElement.project_id == project_id)
    rows = q.order_by(LocatorElement.page_name.asc(), LocatorElement.id.desc()).all()
    kw = keyword.strip().lower()
    items = []
    for r in rows:
        if kw and kw not in (r.element_name + r.page_name + r.locator_value + r.description).lower():
            continue
        items.append(
            {
                "id": r.id,
                "project_id": r.project_id,
                "page_name": r.page_name,
                "page_url_pattern": r.page_url_pattern,
                "element_name": r.element_name,
                "locator_type": r.locator_type,
                "locator_value": r.locator_value,
                "description": r.description,
                "source_file": r.source_file,
                "source_row_no": r.source_row_no,
                "updated_at": format_bj_str(r.updated_at),
            }
        )
    return ok_response(items)


@router.post("")
def create_locator(payload: LocatorIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    ltype = payload.locator_type.strip().lower()
    if ltype not in VALID_LOCATOR_TYPES:
        raise AppError(f"不支持的定位类型：{ltype}")
    if not payload.element_name.strip() or not payload.locator_value.strip():
        raise AppError("元素名称与定位表达式不能为空")
    el = LocatorElement(
        project_id=payload.project_id,
        page_name=payload.page_name.strip() or "默认页面",
        page_url_pattern=payload.page_url_pattern.strip() or "/",
        element_name=payload.element_name.strip(),
        locator_type=ltype,
        locator_value=payload.locator_value.strip(),
        description=payload.description.strip(),
        source_file="页面手动录入",
    )
    db.add(el)
    db.query(TestCase).filter(TestCase.project_id == payload.project_id, TestCase.script_code != "").update(
        {TestCase.script_stale: True}
    )
    db.commit()
    db.refresh(el)
    return ok_response({"id": el.id}, "定位元素已添加")


@router.put("/{locator_id}")
def update_locator(locator_id: int, payload: LocatorIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    el = db.query(LocatorElement).filter(LocatorElement.id == locator_id).first()
    if not el:
        raise AppError("定位元素不存在", code=404)
    el.page_name = payload.page_name.strip() or "默认页面"
    el.page_url_pattern = payload.page_url_pattern.strip() or "/"
    el.element_name = payload.element_name.strip()
    el.locator_type = payload.locator_type.strip().lower()
    el.locator_value = payload.locator_value.strip()
    el.description = payload.description.strip()
    db.query(TestCase).filter(TestCase.project_id == el.project_id, TestCase.script_code != "").update(
        {TestCase.script_stale: True}
    )
    db.commit()
    return ok_response({"id": el.id}, "定位元素已更新（原始上传文档保持只读未修改）")


@router.post("/batch-delete")
def batch_delete_locators(
    payload: BatchDeleteLocatorsIn,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """批量删除选中的定位元素条目（仅删除库内记录，原始上传文档保持 100% 只读不变）。"""
    ids = list(dict.fromkeys([int(i) for i in (payload.locator_ids or []) if i]))
    if not ids:
        raise AppError("请至少勾选一条待删除的定位元素", code=400)
    rows = db.query(LocatorElement).filter(LocatorElement.id.in_(ids)).all()
    if not rows:
        return ok_response({"deleted_count": 0}, "未找到可删除的定位元素")
    affected_pids = {r.project_id for r in rows}
    deleted = db.query(LocatorElement).filter(LocatorElement.id.in_(ids)).delete(synchronize_session=False)
    for pid in affected_pids:
        db.query(TestCase).filter(TestCase.project_id == pid, TestCase.script_code != "").update(
            {TestCase.script_stale: True}, synchronize_session=False
        )
    db.commit()
    return ok_response(
        {"deleted_count": int(deleted)},
        f"已批量删除 {deleted} 条定位元素（原始上传文档保持只读未修改）",
    )


@router.delete("/clear")
def clear_project_locators(
    project_id: int = Query(...),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """一键清空指定项目的全部库内定位元素（原始上传文档保持 100% 只读不变）。"""
    deleted = (
        db.query(LocatorElement)
        .filter(LocatorElement.project_id == project_id)
        .delete(synchronize_session=False)
    )
    if deleted:
        db.query(TestCase).filter(TestCase.project_id == project_id, TestCase.script_code != "").update(
            {TestCase.script_stale: True}, synchronize_session=False
        )
    db.commit()
    return ok_response(
        {"deleted_count": int(deleted), "project_id": project_id},
        f"已清空该项目全部 {deleted} 条库内定位元素（原始上传文档保持只读未修改）",
    )


@router.delete("/{locator_id}")
def delete_locator(locator_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    el = db.query(LocatorElement).filter(LocatorElement.id == locator_id).first()
    if not el:
        raise AppError("定位元素不存在", code=404)
    pid = el.project_id
    db.delete(el)
    db.query(TestCase).filter(TestCase.project_id == pid, TestCase.script_code != "").update(
        {TestCase.script_stale: True}, synchronize_session=False
    )
    db.commit()
    return ok_response({"deleted_id": locator_id}, "定位元素已删除（原始上传文档保持只读未修改）")


@router.post("/upload")
async def upload_locator_doc(
    project_id: int = Query(...),
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    raw = await file.read()
    try:
        res = import_locator_file(db, project_id, file.filename or "locators.json", raw)
        return ok_response(res, f"解析完成：成功入库 {res['valid_rows']} 条，异常 {res['invalid_rows']} 条")
    except Exception as exc:
        raise AppError(f"上传解析定位文档失败：{exc}", code=400)


@router.get("/template")
def download_locator_template(fmt: str = "xlsx"):
    data, fname, mime = build_locator_template_bytes(fmt)
    return StreamingResponse(
        io.BytesIO(data),
        media_type=mime,
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(fname)}"},
    )


@router.get("/export-revision")
def download_locator_revision_copy(
    project_id: int,
    fmt: str = "xlsx",
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    data, fname, mime = export_locators_revision_copy(db, project_id, fmt)
    return StreamingResponse(
        io.BytesIO(data),
        media_type=mime,
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(fname)}"},
    )


@router.get("/documents")
def list_uploaded_docs(
    project_id: int,
    doc_type: Optional[str] = None,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    q = db.query(UploadedDocument).filter(UploadedDocument.project_id == project_id)
    if doc_type:
        q = q.filter(UploadedDocument.doc_type == doc_type)
    rows = q.order_by(UploadedDocument.id.desc()).limit(30).all()
    return ok_response(
        [
            {
                "id": d.id,
                "doc_type": d.doc_type,
                "original_filename": d.original_filename,
                "file_sha256": d.file_sha256,
                "total_rows": d.total_rows,
                "valid_rows": d.valid_rows,
                "invalid_rows": d.invalid_rows,
                "validation_errors": json.loads(d.validation_errors_json or "[]"),
                "ai_analysis": json.loads(d.ai_analysis_json or "{}"),
                "file_exists": d.file_exists,
                "uploaded_at": format_bj_str(d.uploaded_at),
            }
            for d in rows
        ]
    )
