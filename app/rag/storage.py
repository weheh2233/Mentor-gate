"""原始上传文件存储。

路径约定：
    RAG_DATA_DIR/{document_id}/v{version}/original{suffix}

约束：
- document_id / version 必须是正整数；
- 文件名只取 basename 和后缀，防止路径穿越；
- 读取/删除时解析后必须仍在 RAG_DATA_DIR 内；
- 写入用临时文件 + os.replace，避免留下半截文件。
"""

from __future__ import annotations

import os
from pathlib import Path

from app.config import settings

_PROJECT_ROOT = Path(__file__).resolve().parents[2]


class StorageError(Exception):
    """存储层拒绝；消息可以直接回给调用方。"""


def _root() -> Path:
    raw = Path(settings.rag_data_dir).expanduser()
    if not raw.is_absolute():
        raw = _PROJECT_ROOT / raw
    return raw.resolve()


def _check_ids(document_id: int, version: int) -> None:
    if document_id <= 0 or version <= 0:
        raise StorageError("document_id 和 version 必须是正整数")


def _safe_suffix(filename: str) -> str:
    """只保留简单的文件扩展名，避免把用户文件名拼进路径。"""
    suffix = Path(filename).suffix.lower()
    if not suffix or len(suffix) > 16 or not suffix[1:].isalnum():
        return ".bin"
    return suffix


def save_original(document_id: int, version: int, filename: str, data: bytes) -> str:
    """保存原始文件，返回相对 RAG_DATA_DIR 的路径（POSIX 分隔符）。"""
    _check_ids(document_id, version)
    root = _root()
    version_dir = root / str(document_id) / f"v{version}"
    version_dir.mkdir(parents=True, exist_ok=True)

    target = version_dir / f"original{_safe_suffix(filename)}"
    tmp = version_dir / f".{target.name}.tmp"
    tmp.write_bytes(data)
    os.replace(tmp, target)  # 原子替换，避免并发/中断留下半截文件
    return target.relative_to(root).as_posix()


def _resolve(relative_path: str) -> Path:
    """把数据库里的相对路径解析成绝对路径，并限制在存储根目录内。"""
    root = _root()
    candidate = (root / relative_path).resolve()
    try:
        candidate.relative_to(root)
    except ValueError as exc:
        raise StorageError("路径越界：只能访问 RAG_DATA_DIR 内的文件") from exc
    return candidate


def original_file_path(relative_path: str) -> Path:
    """返回原始文件的绝对路径（已做路径越界校验）。

    MinerU 解析器需要文件路径而不是字节流，所以单独暴露这个函数；
    读字节的调用方仍用 read_original()。
    """
    path = _resolve(relative_path)
    if not path.is_file():
        raise StorageError(f"原始文件不存在：{relative_path}")
    return path


def read_original(relative_path: str) -> bytes:
    return original_file_path(relative_path).read_bytes()


def delete_original(relative_path: str) -> None:
    """删除单个原始文件，并清理因此变空的版本目录。"""
    root = _root()
    path = _resolve(relative_path)
    if not path.exists():
        return
    path.unlink()
    for parent in path.parents:
        if parent == root:
            break
        try:
            parent.rmdir()
        except OSError:
            break


def delete_document(document_id: int, version: int | None = None) -> None:
    """删除某文档的原始文件目录；version 为空时删除整个文档目录。"""
    if version is None:
        _check_ids(document_id, 1)
    else:
        _check_ids(document_id, version)
    root = _root()
    target = root / str(document_id)
    if version is not None:
        target = target / f"v{version}"

    resolved = target.resolve()
    try:
        resolved.relative_to(root)
    except ValueError as exc:
        raise StorageError("路径越界：只能删除 RAG_DATA_DIR 内的目录") from exc
    if not resolved.exists():
        return

    # 从最深层开始删除，最后删目标目录本身
    for child in sorted(resolved.rglob("*"), key=lambda p: len(p.parts), reverse=True):
        if child.is_file() or child.is_symlink():
            child.unlink()
        elif child.is_dir():
            child.rmdir()
    resolved.rmdir()