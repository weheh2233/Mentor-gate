"""scope 测试：有变更就全跑，空变更不跑。"""

from app.review.workflow.scope import CHECKS_ORDER, decide_checks


def test_empty_change_has_no_checks():
    assert decide_checks({"files": []}) == ()


def test_any_file_change_runs_all_checks():
    facts = {"files": [{"path": "app/service.py", "status": "modified"}]}

    assert decide_checks(facts) == CHECKS_ORDER


def test_missing_files_key_has_no_checks():
    assert decide_checks({}) == ()