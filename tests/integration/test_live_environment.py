"""Checks against the *real* yolo26 environment on this machine.

These are not hermetic: they verify the installation itself.
Run with:  pytest -m env
"""

from __future__ import annotations

import pytest

from restaurant_ai.core.environment import (
    Status,
    check_conda_env,
    check_cuda,
    check_jupyter_kernel,
    check_opencv_distributions,
    check_packages,
    check_python_version,
    check_user_site_disabled,
)

pytestmark = pytest.mark.env


def test_python_version() -> None:
    assert check_python_version().status is Status.PASS


def test_running_in_yolo26() -> None:
    result = check_conda_env()
    assert result.status is Status.PASS, result.detail


def test_user_site_isolated() -> None:
    assert check_user_site_disabled().status is Status.PASS


def test_required_packages() -> None:
    failures = [r for r in check_packages() if r.status is not Status.PASS]
    assert not failures, failures


def test_single_opencv() -> None:
    result = check_opencv_distributions()
    assert result.status is Status.PASS, result.detail


def test_jupyter_kernel_points_here() -> None:
    result = check_jupyter_kernel()
    assert result.status is Status.PASS, result.detail


@pytest.mark.gpu
def test_cuda_usable() -> None:
    result = check_cuda(require_gpu=True)
    assert result.status is Status.PASS, result.detail
