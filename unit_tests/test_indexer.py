"""indexer 纯函数契约测试：不连数据库、不调模型。

这些用例在 tokenize/cache_key 实现之前会因 NotImplementedError 失败，
实现后应全部转绿。
"""

from types import SimpleNamespace

from app.rag.indexer import cache_key, embedding_input, tokenize


def test_tokenize_keeps_meaningful_words():
    tokens = tokenize("数据库的配置管理").split()
    # cut_for_search 可能切出「数据 / 数据库」，两者都算命中。
    assert any(t in {"数据库", "数据"} for t in tokens)
    # 停用词不应进入检索词串。
    assert "的" not in tokens


def test_tokenize_empty_text():
    assert tokenize("") == ""


def test_tokenize_is_deterministic():
    text = "第2章 系统配置：连接数据库"
    assert tokenize(text) == tokenize(text)


def test_embedding_input_prepends_heading_path():
    chunk = SimpleNamespace(
        heading_path=["第2章 系统配置", "2.3 数据库"], content="正文"
    )
    assert embedding_input(chunk) == "第2章 系统配置 > 2.3 数据库\n正文"


def test_embedding_input_without_heading():
    chunk = SimpleNamespace(heading_path=None, content="正文")
    assert embedding_input(chunk) == "正文"


def test_cache_key_depends_on_model():
    assert cache_key("同一段文本", "model-a") != cache_key("同一段文本", "model-b")


def test_cache_key_is_deterministic_and_sha256_length():
    key = cache_key("文本", "model-a")
    assert key == cache_key("文本", "model-a")
    assert len(key) == 64  # sha256 十六进制长度