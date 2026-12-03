"""入库任务队列单测：用假 session，不连数据库。"""

from types import SimpleNamespace

from app.rag import jobs


class FakeResult:
    def __init__(self, value=None, rowcount=0):
        self.value = value
        self.rowcount = rowcount

    def scalar_one_or_none(self):
        return self.value


class FakeSession:
    def __init__(self, results=None):
        self.results = list(results or [])
        self.added = []
        self.committed = 0
        self.refreshed = []
        self.rows = {}

    def execute(self, stmt):
        return self.results.pop(0) if self.results else FakeResult()

    def add(self, obj):
        self.added.append(obj)

    def commit(self):
        self.committed += 1

    def refresh(self, obj):
        self.refreshed.append(obj)

    def get(self, model, row_id):
        return self.rows.get(row_id)


def test_create_job_defaults_to_pending():
    db = FakeSession()
    job = jobs.create_job(db, document_id=7)

    assert job.document_id == 7
    assert job.status == "pending"
    assert job.attempts == 0
    assert db.added == [job]
    assert db.committed == 1


def test_claim_next_job_marks_running_and_counts_attempt():
    job = SimpleNamespace(status="pending", attempts=0, worker_id=None, started_at=None)
    db = FakeSession([FakeResult(job)])

    claimed = jobs.claim_next_job(db, "worker-1")

    assert claimed is job
    assert job.status == "running"
    assert job.attempts == 1
    assert job.worker_id == "worker-1"
    assert job.started_at is not None
    assert db.committed == 1


def test_claim_returns_none_when_queue_empty():
    db = FakeSession([FakeResult(None)])
    assert jobs.claim_next_job(db, "worker-1") is None
    assert db.committed == 0


def test_mark_succeeded_clears_error():
    job = SimpleNamespace(status="running", finished_at=None, error="boom")
    db = FakeSession()
    db.rows[1] = job

    jobs.mark_succeeded(db, 1)

    assert job.status == "succeeded"
    assert job.finished_at is not None
    assert job.error is None


def test_mark_failed_retries_until_max_attempts():
    job = SimpleNamespace(
        status="running",
        attempts=1,
        max_attempts=3,
        error=None,
        started_at="x",
        finished_at=None,
        worker_id="w",
    )
    db = FakeSession()
    db.rows[1] = job

    jobs.mark_failed(db, 1, "parse failed")

    assert job.status == "pending"
    assert job.error == "parse failed"
    assert job.started_at is None
    assert job.worker_id is None
    assert job.finished_at is None


def test_mark_failed_becomes_terminal_at_max_attempts():
    job = SimpleNamespace(
        status="running",
        attempts=3,
        max_attempts=3,
        error=None,
        started_at="x",
        finished_at=None,
        worker_id="w",
    )
    db = FakeSession()
    db.rows[1] = job

    jobs.mark_failed(db, 1, "parse failed")

    assert job.status == "failed"
    assert job.finished_at is not None
    assert job.worker_id is None


def test_mark_failed_non_retryable_goes_terminal_immediately():
    # 空文档/格式错这类失败重试无意义，即使 attempts 未到上限也应直接终态。
    job = SimpleNamespace(
        status="running",
        attempts=1,
        max_attempts=3,
        error=None,
        started_at="x",
        finished_at=None,
        worker_id="w",
    )
    db = FakeSession()
    db.rows[1] = job

    jobs.mark_failed(db, 1, "empty document", retryable=False)

    assert job.status == "failed"
    assert job.finished_at is not None


def test_reclaim_stale_returns_total_rowcount():
    db = FakeSession([FakeResult(rowcount=1), FakeResult(rowcount=2)])
    assert jobs.reclaim_stale(db, timeout_seconds=60) == 3
    assert db.committed == 1


def test_new_worker_id_has_host_and_pid():
    worker_id = jobs.new_worker_id()
    assert ":" in worker_id
    assert worker_id.rsplit(":", 1)[-1].isdigit()