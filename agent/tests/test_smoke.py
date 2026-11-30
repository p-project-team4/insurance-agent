"""패키지 import와 버전 확인 smoke 테스트."""


def test_package_imports_and_has_version() -> None:
    import nl2sql_core

    assert nl2sql_core.__version__ == "0.1.0"


def test_subpackages_import() -> None:
    import importlib

    for name in ("contracts", "engine", "data"):
        importlib.import_module(f"nl2sql_core.{name}")
