"""路径与文件类型判断，集中词表（召回优先）。

设计原则：识别不了时宁可返回 True，让检查函数给出 pass/unknown，
而不是在入口静默跳过。误报的代价是多一行检查结果，漏报的代价是
“看起来检查过了”。
"""

from __future__ import annotations

from pathlib import Path

# 参与“有没有改代码”判断的后缀
CODE_SUFFIXES = {
    ".py", ".js", ".jsx", ".ts", ".tsx", ".java", ".kt", ".kts",
    ".go", ".rs", ".rb", ".php", ".cs", ".swift", ".scala", ".m",
}

# 常见 Web 框架的 API/路由目录与文件名
API_PATH_PARTS = {
    "routers", "routes", "api", "apis", "views",
    "controllers", "handlers", "endpoints", "urls", "resources",
}
API_NAMES = {"api.py", "routes.py", "urls.py", "views.py", "handlers.py"}

# 配置文件：目录名、文件名、后缀
CONFIG_PARTS = {"config", "configs", "settings", "conf"}
CONFIG_NAMES = {"config.py", "settings.py", "application.properties", "application.yml"}
CONFIG_SUFFIXES = {".yml", ".yaml", ".toml", ".ini", ".properties", ".conf", ".cfg"}

# 模型/表结构：目录名、文件名、后缀
MODEL_PARTS = {"models", "model", "entities", "entity", "schema", "schemas", "orm", "db"}
MODEL_NAMES = {"models.py", "schema.prisma"}
MODEL_SUFFIXES = {".prisma"}

# 各种语言的依赖清单
DEPENDENCY_NAMES = {
    "requirements.txt", "pyproject.toml", "setup.py", "setup.cfg",
    "package.json", "pom.xml", "build.gradle", "build.gradle.kts",
    "go.mod", "cargo.toml", "gemfile", "composer.json",
    "pubspec.yaml", "mix.exs", "package.swift",
}

# 测试目录与文件命名
TEST_PATH_PARTS = {
    "tests", "test", "unit_tests", "integration_tests",
    "spec", "specs", "__tests__",
}


def is_code_file(path: str) -> bool:
    return Path(path).suffix.lower() in CODE_SUFFIXES


def is_api_file(path: str) -> bool:
    p = Path(path)
    return (
        p.name.lower() in API_NAMES
        or any(part.lower() in API_PATH_PARTS for part in p.parts[:-1])
    )


def is_config_file(path: str) -> bool:
    p = Path(path)
    name = p.name.lower()
    return (
        name.startswith(".env")
        or name in CONFIG_NAMES
        or p.suffix.lower() in CONFIG_SUFFIXES
        or any(part.lower() in CONFIG_PARTS for part in p.parts[:-1])
    )


def is_model_file(path: str) -> bool:
    p = Path(path)
    return (
        p.name.lower() in MODEL_NAMES
        or p.suffix.lower() in MODEL_SUFFIXES
        or any(part.lower() in MODEL_PARTS for part in p.parts[:-1])
    )


def is_dependency_file(path: str) -> bool:
    name = Path(path).name.lower()
    return (
        (name.startswith("requirements") and name.endswith(".txt"))
        or name in DEPENDENCY_NAMES
    )


def is_test_path(path: str) -> bool:
    p = Path(path)
    name = p.name.lower()
    if any(part.lower() in TEST_PATH_PARTS for part in p.parts[:-1]):
        return True
    return (
        name in {"test.py", "tests.py"}
        or name.startswith("test_")
        or "_test." in name
        or ".test." in name
        or ".spec." in name
        or name.endswith("_spec.rb")
    )