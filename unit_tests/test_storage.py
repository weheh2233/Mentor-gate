"""原始文件存储单测：不连数据库，使用临时目录。"""

import pytest

from app.config import settings
from app.rag import storage


@pytest.fixture(autouse=True)
def temp_root(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "rag_data_dir", str(tmp_path))
    return tmp_path


def test_save_and_read_roundtrip(temp_root):
    rel = storage.save_original(1, 1, "manual.pdf", b"hello pdf")
    assert rel == "1/v1/original.pdf"
    assert (temp_root / rel).read_bytes() == b"hello pdf"
    assert storage.read_original(rel) == b"hello pdf"


def test_save_sanitizes_filename(temp_root):
    rel = storage.save_original(2, 1, "../../evil.txt", b"x")
    assert rel == "2/v1/original.txt"
    # 不能写到存储根目录之外
    assert not (temp_root.parent / "evil.txt").exists()


def test_missing_suffix_falls_back_to_bin(temp_root):
    rel = storage.save_original(3, 1, "noext", b"x")
    assert rel == "3/v1/original.bin"


def test_read_missing_file_raises(temp_root):
    with pytest.raises(storage.StorageError):
        storage.read_original("99/v1/original.pdf")


def test_read_rejects_path_traversal(temp_root):
    with pytest.raises(storage.StorageError, match="路径越界"):
        storage.read_original("../outside.txt")


def test_delete_original_removes_file_and_empty_dirs(temp_root):
    rel = storage.save_original(4, 1, "a.txt", b"x")
    storage.delete_original(rel)
    assert not (temp_root / rel).exists()
    assert not (temp_root / "4").exists()  # 空目录清理掉
    assert temp_root.exists()


def test_delete_missing_is_noop(temp_root):
    storage.delete_original("5/v1/original.pdf")  # 不抛异常


def test_save_overwrites_atomically(temp_root):
    storage.save_original(6, 1, "a.txt", b"old")
    rel = storage.save_original(6, 1, "a.txt", b"new")
    assert storage.read_original(rel) == b"new"


def test_invalid_ids_rejected(temp_root):
    with pytest.raises(storage.StorageError):
        storage.save_original(0, 1, "a.txt", b"x")
    with pytest.raises(storage.StorageError):
        storage.save_original(1, 0, "a.txt", b"x")


def test_delete_document_version_and_all(temp_root):
    v1 = storage.save_original(7, 1, "a.txt", b"v1")
    v2 = storage.save_original(7, 2, "a.txt", b"v2")

    storage.delete_document(7, version=1)
    assert not (temp_root / v1).exists()
    assert (temp_root / v2).exists()

    storage.delete_document(7)
    assert not (temp_root / "7").exists()