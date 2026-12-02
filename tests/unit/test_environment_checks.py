"""Hermetic unit tests for the environment checks (no dependency on the real env)."""

from __future__ import annotations

import importlib.metadata as md
from typing import Any, ClassVar

import pytest

from restaurant_ai.core.environment import (
    CheckResult,
    EnvironmentReport,
    Status,
    check_conda_env,
    check_opencv_distributions,
    check_packages,
    check_python_version,
    check_user_site_disabled,
)


class TestPythonVersion:
    def test_expected_minor_passes(self) -> None:
        assert check_python_version((3, 12, 7), (3, 12)).status is Status.PASS

    @pytest.mark.parametrize("version", [(3, 11, 9), (3, 13, 0), (2, 7, 18)])
    def test_other_versions_fail(self, version: tuple[int, int, int]) -> None:
        assert check_python_version(version, (3, 12)).status is Status.FAIL


class TestCondaEnv:
    def test_matching_prefix_passes(self) -> None:
        result = check_conda_env(r"C:\envs\yolo26", r"C:\envs\yolo26\python.exe", "yolo26")
        assert result.status is Status.PASS

    def test_wrong_env_fails_and_names_it(self) -> None:
        result = check_conda_env(r"C:\miniconda3", r"C:\miniconda3\python.exe", "yolo26")
        assert result.status is Status.FAIL
        assert "miniconda3" in result.detail

    def test_similar_name_is_not_accepted(self) -> None:
        result = check_conda_env("/envs/yolo26_backup", "/envs/yolo26_backup/bin/python", "yolo26")
        assert result.status is Status.FAIL


class TestUserSite:
    def test_flag_disables(self) -> None:
        assert check_user_site_disabled(True, 1, None).status is Status.PASS

    def test_env_var_disables(self) -> None:
        assert check_user_site_disabled(True, 0, "1").status is Status.PASS

    def test_enabled_fails(self) -> None:
        assert check_user_site_disabled(True, 0, None).status is Status.FAIL


class TestPackages:
    REQUIRED: ClassVar[dict[str, tuple[str, str]]] = {
        "alpha": ("alpha", "1.2"),
        "beta": ("beta_mod", "2.0"),
    }

    def _version_of(self, versions: dict[str, str]) -> Any:
        def inner(dist: str) -> str:
            if dist not in versions:
                raise md.PackageNotFoundError(dist)
            return versions[dist]

        return inner

    def test_all_present_and_new_enough(self) -> None:
        results = check_packages(
            self.REQUIRED, self._version_of({"alpha": "1.2.0", "beta": "2.5+cu130"}), lambda m: None
        )
        assert [r.status for r in results] == [Status.PASS, Status.PASS]

    def test_missing_package_fails(self) -> None:
        results = check_packages(self.REQUIRED, self._version_of({"alpha": "1.3"}), lambda m: None)
        assert results[1].status is Status.FAIL
        assert "not installed" in results[1].detail

    def test_too_old_fails(self) -> None:
        results = check_packages(
            self.REQUIRED, self._version_of({"alpha": "1.1.9", "beta": "2.0"}), lambda m: None
        )
        assert results[0].status is Status.FAIL

    def test_import_error_fails(self) -> None:
        def broken(module: str) -> None:
            if module == "beta_mod":
                raise ImportError("DLL load failed")

        results = check_packages(
            self.REQUIRED, self._version_of({"alpha": "1.2", "beta": "2.0"}), broken
        )
        assert results[1].status is Status.FAIL
        assert "DLL load failed" in results[1].detail


class TestOpenCvDistributions:
    def test_single_passes(self) -> None:
        assert check_opencv_distributions(["opencv-python"]).status is Status.PASS

    def test_conflict_fails(self) -> None:
        result = check_opencv_distributions(["opencv-python", "opencv-python-headless"])
        assert result.status is Status.FAIL
        assert "headless" in result.detail

    def test_none_fails(self) -> None:
        assert check_opencv_distributions([]).status is Status.FAIL


class TestReport:
    def test_warn_does_not_fail_report(self) -> None:
        report = EnvironmentReport(
            "t", {}, [CheckResult("a", Status.PASS, ""), CheckResult("b", Status.WARN, "")]
        )
        assert report.ok

    def test_any_fail_fails_report(self) -> None:
        report = EnvironmentReport(
            "t", {}, [CheckResult("a", Status.PASS, ""), CheckResult("b", Status.FAIL, "")]
        )
        assert not report.ok
        assert report.to_dict()["ok"] is False
        assert "| b | FAIL |" in report.to_markdown()
