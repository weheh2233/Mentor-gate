"""路径词表测试：用其他仓库的常见布局防止回退成本仓库特例。"""

from app.review.paths import (
    is_api_file,
    is_code_file,
    is_config_file,
    is_dependency_file,
    is_model_file,
    is_test_path,
)


def test_code_file_covers_multiple_languages():
    assert is_code_file("src/user.js")
    assert is_code_file("app/User.java")
    assert is_code_file("main.go")
    assert not is_code_file("README.md")


def test_api_file_covers_common_frameworks():
    assert is_api_file("app/routers/chat.py")       # FastAPI 风格
    assert is_api_file("users/views.py")            # Django 风格
    assert is_api_file("src/controllers/user.js")   # JS 风格
    assert is_api_file("api/routes.ts")
    assert not is_api_file("app/service.py")


def test_config_file_covers_settings_layouts():
    assert is_config_file(".env.example")
    assert is_config_file("settings/base.py")       # Django settings 包
    assert is_config_file("config/app.yaml")
    assert is_config_file("application.properties")
    assert not is_config_file("README.md")


def test_dependency_file_covers_multiple_ecosystems():
    assert is_dependency_file("requirements-dev.txt")
    assert is_dependency_file("pom.xml")
    assert is_dependency_file("go.mod")
    assert is_dependency_file("Cargo.toml")
    assert not is_dependency_file("README.md")


def test_model_file_covers_entities_and_schema_dirs():
    assert is_model_file("app/models.py")
    assert is_model_file("entities/user.py")
    assert is_model_file("db/schema.py")
    assert is_model_file("prisma/schema.prisma")
    assert not is_model_file("app/service.py")


def test_test_path_covers_python_and_js_layouts():
    assert is_test_path("tests/test_rag.py")
    assert is_test_path("unit_tests/test_indexer.py")
    assert is_test_path("src/__tests__/user.test.ts")
    assert is_test_path("src/user.spec.ts")
    assert not is_test_path("app/service.py")