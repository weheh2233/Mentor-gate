"""RRF 融合纯函数契约测试：不连数据库、不调模型。

这些用例在 _rrf_merge 实现之前会因 NotImplementedError 失败，实现后转绿。
"""

import pytest

from app.rag.retrieval import _rrf_merge


def test_single_list_preserves_order():
    result = _rrf_merge([1, 2, 3], [])
    assert [chunk_id for chunk_id, _ in result] == [1, 2, 3]


def test_empty_inputs_return_empty():
    assert _rrf_merge([], []) == []


def test_overlap_score_is_sum_of_both_ranks():
    dense = [1, 2]
    lexical = [2, 1]
    scores = dict(_rrf_merge(dense, lexical))

    # 两个 id 在两路各占 rank 1/2 和 2/1，分数应相同。
    assert scores[1] == pytest.approx(scores[2])
    # 且等于 1/(60+1) + 1/(60+2)。
    assert scores[1] == pytest.approx(1 / 61 + 1 / 62)


def test_higher_rank_beats_lower_rank():
    # 1 在两路都是第一；3 只在 dense 第三，lexical 第一。
    result = _rrf_merge([1, 2, 3], [3, 1])
    assert result[0][0] == 1


def test_output_sorted_by_score_desc():
    result = _rrf_merge([1, 2, 3], [3, 2])
    scores = [score for _, score in result]
    assert scores == sorted(scores, reverse=True)