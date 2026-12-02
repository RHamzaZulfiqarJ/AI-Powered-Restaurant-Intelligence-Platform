"""Unit tests for paths, runtime settings and logging setup."""

from __future__ import annotations

import json
import logging
from collections.abc import Iterator
from pathlib import Path

import pytest

from restaurant_ai.core import paths
from restaurant_ai.core.logging_setup import JsonFormatter, setup_logging
from restaurant_ai.core.settings import Environment, LogLevel, RuntimeSettings


@pytest.fixture(autouse=True)
def _clear_path_cache() -> None:
    paths.project_root.cache_clear()


class TestPaths:
    def test_root_contains_pyproject(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("RAI_PROJECT_ROOT", raising=False)
        assert (paths.project_root() / "pyproject.toml").is_file()

    def test_env_override(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        monkeypatch.setenv("RAI_PROJECT_ROOT", str(tmp_path))
        assert paths.project_root() == tmp_path.resolve()
        assert paths.data_dir() == tmp_path.resolve() / "data"

    def test_env_override_must_exist(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        monkeypatch.setenv("RAI_PROJECT_ROOT", str(tmp_path / "missing"))
        with pytest.raises(FileNotFoundError):
            paths.project_root()

    def test_config_dir_override(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        monkeypatch.setenv("RAI_CONFIG_DIR", str(tmp_path))
        assert paths.config_dir() == tmp_path.resolve()


class TestSettings:
    def test_defaults(self, monkeypatch: pytest.MonkeyPatch) -> None:
        for var in ("RAI_ENV", "RAI_LOG_LEVEL", "RAI_LOG_JSON"):
            monkeypatch.delenv(var, raising=False)
        settings = RuntimeSettings(_env_file=None)
        assert settings.env is Environment.DEVELOPMENT
        assert settings.log_level is LogLevel.INFO
        assert not settings.is_production

    def test_env_vars_override(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("RAI_ENV", "production")
        monkeypatch.setenv("RAI_LOG_JSON", "true")
        settings = RuntimeSettings(_env_file=None)
        assert settings.is_production
        assert settings.log_json

    def test_invalid_value_rejected(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("RAI_LOG_LEVEL", "LOUD")
        with pytest.raises(ValueError, match="log_level"):
            RuntimeSettings(_env_file=None)


class TestLogging:
    @pytest.fixture(autouse=True)
    def _restore_root_logger(self) -> Iterator[None]:
        root = logging.getLogger()
        saved_handlers, saved_level = list(root.handlers), root.level
        yield
        for handler in list(root.handlers):
            root.removeHandler(handler)
            handler.close()  # release file handles so Windows can delete tmp_path
        for handler in saved_handlers:
            root.addHandler(handler)
        root.setLevel(saved_level)

    def test_json_formatter_keeps_extra_fields(self) -> None:
        record = logging.makeLogRecord(
            {
                "name": "x",
                "levelname": "INFO",
                "msg": "hello %s",
                "args": ("world",),
                "camera_id": "cam01",
            }
        )
        payload = json.loads(JsonFormatter().format(record))
        assert payload["msg"] == "hello world"
        assert payload["camera_id"] == "cam01"

    def test_setup_writes_rotating_file(self, tmp_path: Path) -> None:
        settings = RuntimeSettings(_env_file=None, log_json=True, log_level=LogLevel.DEBUG)
        setup_logging(settings, log_directory=tmp_path, log_file_name="t.log")
        logging.getLogger("restaurant_ai.test").info("ping", extra={"table_id": "T-01"})
        for handler in logging.getLogger().handlers:
            handler.flush()
        line = (tmp_path / "t.log").read_text(encoding="utf-8").strip().splitlines()[-1]
        assert json.loads(line)["table_id"] == "T-01"

    def test_setup_is_idempotent(self, tmp_path: Path) -> None:
        settings = RuntimeSettings(_env_file=None)
        setup_logging(settings, log_directory=tmp_path)
        setup_logging(settings, log_directory=tmp_path)
        assert len(logging.getLogger().handlers) == 2  # console + file, not duplicated
