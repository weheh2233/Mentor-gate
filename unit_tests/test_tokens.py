"""token 估算单测：不连数据库、不调模型。"""

from app.rag.tokens import count_tokens


def test_empty_text_counts_zero():
    assert count_tokens("") == 0


def test_count_is_deterministic():
    text = "连接字符串格式：timeout=30s。"
    assert count_tokens(text) == count_tokens(text)


def test_longer_text_has_more_tokens():
    short = "数据库配置"
    long = short * 20
    assert count_tokens(long) > count_tokens(short) > 0