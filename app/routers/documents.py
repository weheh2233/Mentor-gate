import hashlib
import logging
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from pydantic import BaseModel, ConfigDict
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.auth import get_current_user
from app.config import settings
from app.database import get_db
from app.models import Document, User
from app.rag import storage
from app.rag.jobs import create_job
from app.rag.loader import SUPPORTED_EXTENSIONS, file_extension

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/documents", tags=["documents"])


class DocumentOut(BaseModel):
    id: int
    title: str
    source: str
    file_type: str
    scope: str
    owner_id: int | None
    chunk_count: int
    # 入库状态：pending/parsing/chunking/indexing/ready/failed
    status: str
    error: str | None = None
    page_count: int | None = None
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


@router.post("", response_model=DocumentOut, status_code=202)
async def upload_document(
    file: UploadFile = File(...),
    scope: Literal["global", "private"] = Form("private"),
    title: str | None = Form(None),
    db: Session = Depends(get_db),
    current: User = Depends(get_current_user),
):
    """只做入口校验 + 原始文件落盘 + 建入库任务，解析/切块由 worker 异步推进。

    返回 202 和 status=pending 的文档；前端轮询 GET /documents/{id} 看进度。
    """
    # 上传全局文档需要管理员；私有文档归属当前用户
    if scope == "global" and not current.is_admin:
        raise HTTPException(status_code=403, detail="只有管理员可以上传全局文档")
    owner_id = None if scope == "global" else current.id

    data = await file.read()
    if len(data) > settings.max_upload_bytes:
        raise HTTPException(
            status_code=413,
            detail=f"文件超过上限 {settings.max_upload_bytes // 1024 // 1024}MB",
        )
    # 明显空文件在入口拒绝；"格式支持但解析不出文字"由 worker 标记 failed。
    if not data.strip():
        raise HTTPException(status_code=422, detail="文件内容为空")

    filename = file.filename or "untitled"
    ext = file_extension(filename)
    if ext not in SUPPORTED_EXTENSIONS:
        raise HTTPException(status_code=415, detail=f"不支持的文件格式：{ext or '未知'}")

    doc = Document(
        title=title or filename,
        source=filename,
        file_type=ext,
        scope=scope,
        owner_id=owner_id,
        status="pending",
        version=1,
        content_hash=hashlib.sha256(data).hexdigest(),
    )
    db.add(doc)
    # 先 flush 拿到 doc.id：原始文件按 {document_id}/v{version}/ 组织路径。
    db.flush()

    try:
        doc.original_path = storage.save_original(doc.id, doc.version, filename, data)
    except storage.StorageError as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=f"原始文件保存失败：{e}")

    try:
        # create_job 内部 commit，会同时提交上面 Document 的字段变更。
        create_job(db, doc.id)
    except Exception:
        # 入库任务没建成功，文件已落盘就成了孤儿，尽量清掉。
        db.rollback()
        try:
            storage.delete_document(doc.id)
        except Exception:  # 清理失败只记日志，不掩盖原始异常
            logger.warning("清理孤儿原始文件失败：document_id=%s", doc.id, exc_info=True)
        raise

    db.refresh(doc)
    return doc


@router.get("/{doc_id}", response_model=DocumentOut)
def get_document(
    doc_id: int,
    db: Session = Depends(get_db),
    current: User = Depends(get_current_user),
):
    """状态查询：全局文档人人可见，私有文档仅本人可见（用 404 避免泄露存在性）。"""
    doc = db.get(Document, doc_id)
    if doc is None or (doc.scope == "private" and doc.owner_id != current.id):
        raise HTTPException(status_code=404, detail="文档不存在")
    return doc


@router.get("", response_model=list[DocumentOut])
def list_documents(
    db: Session = Depends(get_db),
    current: User = Depends(get_current_user),
):
    """当前用户可见的文档：所有全局文档 + 自己的私有文档。"""
    stmt = (
        select(Document)
        .where(or_(Document.scope == "global", Document.owner_id == current.id))
        .order_by(Document.created_at.desc())
    )
    return db.execute(stmt).scalars().all()


@router.delete("/{doc_id}", status_code=204)
def delete_document(
    doc_id: int,
    db: Session = Depends(get_db),
    current: User = Depends(get_current_user),
):
    doc = db.get(Document, doc_id)
    if doc is None:
        raise HTTPException(status_code=404, detail="文档不存在")

    # 私有文档只有本人能删；全局文档只有管理员能删
    is_owner = doc.scope == "private" and doc.owner_id == current.id
    is_admin_global = doc.scope == "global" and current.is_admin
    if not (is_owner or is_admin_global):
        raise HTTPException(status_code=403, detail="无权删除该文档")

    doc_id_to_delete = doc.id
    db.delete(doc)  # chunk / job 由 relationship 的 cascade 一并删除
    db.commit()

    # 先提交数据库，再删原始文件：文件删除失败不影响文档已删除的事实。
    try:
        storage.delete_document(doc_id_to_delete)
    except Exception:
        logger.warning(
            "删除文档 %s 的原始文件失败，需要人工清理", doc_id_to_delete, exc_info=True
        )
