"""检测器测试：直接构造 FileDiff，不经过 git。"""

from app.review.diff.detectors import (
    detect_config_keys,
    detect_dependencies,
    detect_migrations,
    detect_symbols,
    detect_tests,
)
from app.review.types import ChangedFile, FileDiff, Hunk, HunkLine


def _line(kind, text, old=None, new=None) -> HunkLine:
    return HunkLine(kind=kind, text=text, old_line=old, new_line=new)


def _file(path, status="modified", lines=(), language="python") -> FileDiff:
    hunk = Hunk(
        old_start=1, old_len=0, new_start=1, new_len=0,
        section="", lines=tuple(lines),
    )
    return FileDiff(
        changed=ChangedFile(path=path, status=status, language=language),
        hunks=(hunk,),
    )


def test_symbols_only_top_level():
    f = _file("app/x.py", lines=[
        _line("add", "def new_func():", new=1),
        _line("add", "class NewClass:", new=2),
        _line("del", "class OldClass:", old=1),
        _line("add", "    def method(self):", new=3),  # 缩进方法不识别
    ])

    found = detect_symbols([f])

    assert [(s.name, s.kind, s.change, s.line) for s in found] == [
        ("new_func", "function", "added", 1),
        ("NewClass", "class", "added", 2),
        ("OldClass", "class", "removed", 1),
    ]


def test_env_keys_pair_and_single_sides():
    f = _file(".env.example", lines=[
        _line("del", "OLD=1", old=1),
        _line("add", "OLD=2", new=1),
        _line("add", "NEW=3", new=2),
        _line("del", "GONE=9", old=2),
    ])

    found = {(c.key): (c.old_value, c.new_value) for c in detect_config_keys([f])}

    assert found == {"OLD": ("1", "2"), "NEW": (None, "3"), "GONE": ("9", None)}


def test_config_py_annotated_setting():
    f = _file("app/config.py", lines=[
        _line("del", '    max_upload_bytes: int = _parse_size("5MB")', old=10),
        _line("add", '    max_upload_bytes: int = _parse_size("20MB")', new=10),
    ])

    found = detect_config_keys([f])

    assert len(found) == 1
    assert found[0].key == "max_upload_bytes"
    assert found[0].old_value == '_parse_size("5MB")'
    assert found[0].line == 10


def test_yaml_key_change():
    f = _file("deploy/app.yml", lines=[
        _line("del", "timeout: 10", old=3),
        _line("add", "timeout: 20", new=3),
    ], language="yaml")

    found = detect_config_keys([f])

    assert [(c.key, c.old_value, c.new_value) for c in found] == [
        ("timeout", "10", "20"),
    ]


def test_context_and_comment_lines_are_ignored():
    f = _file("deploy/app.yml", lines=[
        _line("context", "existing: 1", old=1, new=1),
        _line("add", "# new: 2", new=2),
    ], language="yaml")
    plain = _file("app/service.py", lines=[
        _line("add", "    timeout = 10", new=5),
    ])

    assert detect_config_keys([f, plain]) == []


def test_migration_metadata_only_in_alembic_versions():
    migration = _file("alembic/versions/2026_x.py", status="added", lines=[
        _line("add", 'revision = "abc123"', new=3),
        _line("add", 'down_revision = "def456"', new=4),
        _line("add", '    op.add_column("users", sa.Column("x", sa.Integer))', new=10),
        _line("add", '    op.create_index("ix", "users", ["x"])', new=11),
    ])
    normal = _file("app/service.py", lines=[
        _line("add", '    op.add_column("users", None)', new=1),
    ])

    found = detect_migrations([migration, normal])

    assert len(found) == 1
    assert found[0].tool == "alembic"
    assert found[0].revision == "abc123"
    assert found[0].down_revision == "def456"
    assert found[0].operations == ("add_column", "create_index")


def test_django_migration_operations():
    migration = _file("app/migrations/0002_add_nickname.py", status="added", lines=[
        _line("add", '    migrations.AddField("user", "nickname", None)', new=8),
        _line("add", "    migrations.RunPython(forward, backward)", new=9),
    ])

    found = detect_migrations([migration])

    assert found[0].tool == "django"
    assert found[0].operations == ("AddField", "RunPython")
    assert found[0].revision is None


def test_sql_migration_operations():
    migration = _file("db/migration/V2__add_nickname.sql", status="added", lines=[
        _line("add", "ALTER TABLE users ADD COLUMN nickname text;", new=1),
        _line("add", "CREATE INDEX ix_users_nickname ON users (nickname);", new=2),
    ], language="sql")

    found = detect_migrations([migration])

    assert found[0].tool == "sql"
    assert found[0].operations == ("add_column", "alter_table", "create_index")


def test_prisma_schema_is_recorded_without_field_parsing():
    schema = _file("prisma/schema.prisma", status="modified", lines=[
        _line("add", "  nickname String?", new=12),
    ], language="other")

    found = detect_migrations([schema])

    assert found[0].tool == "prisma"
    assert found[0].operations == ()


def test_plain_sql_outside_migration_dir_is_ignored():
    seed = _file("scripts/seed_demo.sql", status="added", lines=[
        _line("add", "CREATE TABLE demo (id int);", new=1),
    ], language="sql")

    assert detect_migrations([seed]) == []


def test_tests_detected_by_path_and_new_test_names():
    test_file = _file("unit_tests/test_new.py", lines=[
        _line("add", "def test_alpha():", new=1),
        _line("add", "def test_beta():", new=5),
        _line("add", "def helper():", new=9),  # 不是测试用例
    ])
    prod_file = _file("app/service.py", lines=[
        _line("add", "def test_like_helper():", new=1),
    ])

    found = detect_tests([test_file, prod_file])

    assert len(found) == 1
    assert found[0].file == "unit_tests/test_new.py"
    assert found[0].test_names == ("test_alpha", "test_beta")


def test_requirements_version_change_add_and_remove():
    f = _file("requirements.txt", status="modified", lines=[
        _line("del", "httpx==0.26.0", old=1),
        _line("add", "httpx==0.27.0", new=1),
        _line("add", "newpkg>=1.0", new=2),
        _line("del", "oldpkg==2.0", old=2),
    ], language="other")

    found = {d.name: (d.old_version, d.new_version) for d in detect_dependencies([f])}

    assert found == {
        "httpx": ("==0.26.0", "==0.27.0"),
        "newpkg": (None, ">=1.0"),
        "oldpkg": ("==2.0", None),
    }


def test_pyproject_dependency_line():
    f = _file("pyproject.toml", lines=[
        _line("del", '    "httpx>=0.26",', old=5),
        _line("add", '    "httpx>=0.27",', new=5),
    ], language="toml")

    found = detect_dependencies([f])

    assert [(d.name, d.old_version, d.new_version) for d in found] == [
        ("httpx", ">=0.26", ">=0.27"),
    ]