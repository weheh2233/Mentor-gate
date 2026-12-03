"""Token 估算统一入口。

切块大小、父块上限都以"模型 token"为单位；这里用 tiktoken 的 cl100k_base 近似。
注意：中文场景它只是估算，不等同于某个具体模型的精确 tokenizer；用于切块足够稳。
"""

from functools import lru_cache

import tiktoken


@lru_cache(maxsize=1)
def _encoding():
    # 进程级缓存：tiktoken 加载词表有一定开销，不要每次切块都重建。
    return tiktoken.get_encoding("cl100k_base")


def count_tokens(text: str) -> int:
    """估算一段文本的 token 数；空文本返回 0。"""
    if not text:
        return 0
    # 允许正文里出现 <|endoftext|> 这类字样，不因特殊 token 抛异常。
    return len(_encoding().encode(text, disallowed_special=()))