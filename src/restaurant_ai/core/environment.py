"""Environment verification (Module 1.1).

Checks that the process is running inside the expected Miniconda environment,
that the environment is isolated from user-level site-packages, that required
packages are importable at supported versions, and whether CUDA is usable.

Usable three ways:

* CLI:       ``rai-verify-env`` (or ``python scripts/verify_env.py``)
* Notebook:  ``from restaurant_ai.core.environment import run_all_checks``
* Tests:     individual ``check_*`` functions are pure and unit-testable.
"""

from __future__ import annotations

import argparse
import importlib
import importlib.metadata as md
import json
import logging
import os
import platform
import site
import sys
import time
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any

from packaging.version import InvalidVersion, Version

logger = logging.getLogger(__name__)

EXPECTED_ENV_NAME = "yolo26"
EXPECTED_PYTHON = (3, 12)

# distribution name -> (import name, minimum version)
REQUIRED_PACKAGES: dict[str, tuple[str, str]] = {
    "torch": ("torch", "2.9"),
    "torchvision": ("torchvision", "0.24"),
    "ultralytics": ("ultralytics", "8.4"),
    "opencv-python": ("cv2", "4.10"),
    "numpy": ("numpy", "2.0"),
    "pandas": ("pandas", "2.2"),
    "scipy": ("scipy", "1.14"),
    "shapely": ("shapely", "2.0"),
    "pydantic": ("pydantic", "2.9"),
    "pydantic-settings": ("pydantic_settings", "2.6"),
    "jsonschema": ("jsonschema", "4.23"),
    "python-dotenv": ("dotenv", "1.0"),
    "psutil": ("psutil", "6.0"),
    "lap": ("lap", "0.5"),
    "fastapi": ("fastapi", "0.115"),
    "uvicorn": ("uvicorn", "0.32"),
}

# Distributions that each ship a ``cv2`` module; more than one installed causes
# undefined behaviour (whichever was installed last wins, GUI support may vanish).
OPENCV_DISTRIBUTIONS = (
    "opencv-python",
    "opencv-python-headless",
    "opencv-contrib-python",
    "opencv-contrib-python-headless",
)


class Status(StrEnum):
    PASS = "PASS"  # noqa: S105 - check status, not a credential
    WARN = "WARN"
    FAIL = "FAIL"


@dataclass(frozen=True)
class CheckResult:
    name: str
    status: Status
    detail: str
    data: dict[str, Any] = field(default_factory=dict)


@dataclass
class EnvironmentReport:
    generated_at: str
    platform: dict[str, str]
    checks: list[CheckResult]

    @property
    def ok(self) -> bool:
        return all(c.status is not Status.FAIL for c in self.checks)

    def to_dict(self) -> dict[str, Any]:
        return {
            "generated_at": self.generated_at,
            "ok": self.ok,
            "platform": self.platform,
            "checks": [asdict(c) for c in self.checks],
        }

    def to_markdown(self) -> str:
        lines = [
            "| Check | Status | Detail |",
            "|---|---|---|",
            *(f"| {c.name} | {c.status.value} | {c.detail} |" for c in self.checks),
        ]
        return "\n".join(lines)


# --------------------------------------------------------------------------- #
# Individual checks
# --------------------------------------------------------------------------- #
def check_python_version(
    version_info: tuple[int, ...] = tuple(sys.version_info[:3]),
    expected: tuple[int, int] = EXPECTED_PYTHON,
) -> CheckResult:
    actual = ".".join(map(str, version_info))
    if tuple(version_info[:2]) == expected:
        return CheckResult("python_version", Status.PASS, f"Python {actual}")
    return CheckResult(
        "python_version",
        Status.FAIL,
        f"Python {actual}; expected {expected[0]}.{expected[1]}.x",
    )


def check_conda_env(
    prefix: str = sys.prefix,
    executable: str = sys.executable,
    expected_name: str = EXPECTED_ENV_NAME,
) -> CheckResult:
    env_name = Path(prefix).name
    data = {"prefix": prefix, "executable": executable}
    if env_name == expected_name:
        return CheckResult("conda_env", Status.PASS, f"Running in '{env_name}'", data)
    return CheckResult(
        "conda_env",
        Status.FAIL,
        f"Running in '{env_name}' ({prefix}); expected the '{expected_name}' environment",
        data,
    )


def check_user_site_disabled(
    enable_user_site: bool | None = site.ENABLE_USER_SITE,
    no_user_site_flag: int = sys.flags.no_user_site,
    env_value: str | None = os.environ.get("PYTHONNOUSERSITE"),
) -> CheckResult:
    """User site-packages leak unrelated, unpinned packages into the environment."""
    disabled = bool(no_user_site_flag) or enable_user_site is False or bool(env_value)
    if disabled:
        return CheckResult("user_site_isolation", Status.PASS, "User site-packages disabled")
    return CheckResult(
        "user_site_isolation",
        Status.FAIL,
        "User site-packages are enabled; set PYTHONNOUSERSITE=1 "
        "(conda env config vars set PYTHONNOUSERSITE=1 -n yolo26)",
    )


def _parse(version: str) -> Version | None:
    try:
        return Version(version)
    except InvalidVersion:
        return None


def check_packages(
    required: dict[str, tuple[str, str]] = REQUIRED_PACKAGES,
    version_of: Callable[[str], str] = md.version,
    importer: Callable[[str], Any] = importlib.import_module,
) -> list[CheckResult]:
    results: list[CheckResult] = []
    for dist, (module, minimum) in required.items():
        name = f"package:{dist}"
        try:
            installed = version_of(dist)
        except md.PackageNotFoundError:
            results.append(CheckResult(name, Status.FAIL, "not installed"))
            continue
        try:
            importer(module)
        except Exception as exc:  # import errors can be anything (DLL load, ABI…)
            results.append(
                CheckResult(name, Status.FAIL, f"{installed} installed but import failed: {exc}")
            )
            continue
        parsed, floor = _parse(installed), Version(minimum)
        if parsed is None or parsed.release < floor.release:
            results.append(CheckResult(name, Status.FAIL, f"{installed} < required {minimum}"))
        else:
            results.append(CheckResult(name, Status.PASS, installed, {"version": installed}))
    return results


def check_opencv_distributions(
    installed: Iterable[str] | None = None,
) -> CheckResult:
    if installed is None:
        found = []
        for dist in OPENCV_DISTRIBUTIONS:
            try:
                md.version(dist)
                found.append(dist)
            except md.PackageNotFoundError:
                pass
    else:
        found = [d for d in installed if d in OPENCV_DISTRIBUTIONS]

    if len(found) == 1:
        return CheckResult("opencv_single_distribution", Status.PASS, found[0])
    if not found:
        return CheckResult("opencv_single_distribution", Status.FAIL, "no OpenCV installed")
    return CheckResult(
        "opencv_single_distribution",
        Status.FAIL,
        f"conflicting OpenCV distributions installed: {', '.join(found)}",
    )


def check_opencv_gui() -> CheckResult:
    """The table-mapping tool (Module 2.1) needs HighGUI; headless builds lack it."""
    import cv2

    build = cv2.getBuildInformation()
    gui_line = next((ln.strip() for ln in build.splitlines() if ln.strip().startswith("GUI:")), "")
    has_gui = bool(gui_line) and not gui_line.endswith("NONE")
    status = Status.PASS if has_gui else Status.WARN
    return CheckResult("opencv_gui", status, gui_line or "GUI backend unknown")


def check_cuda(require_gpu: bool = False) -> CheckResult:
    """Verify CUDA availability and run a numerical GPU-vs-CPU sanity test."""
    import torch

    data: dict[str, Any] = {
        "torch": torch.__version__,
        "torch_cuda_build": torch.version.cuda,
    }
    if not torch.cuda.is_available():
        status = Status.FAIL if require_gpu else Status.WARN
        return CheckResult("cuda", status, "CUDA not available; inference will run on CPU", data)

    device = torch.device("cuda:0")
    props = torch.cuda.get_device_properties(device)
    data.update(
        device=props.name,
        compute_capability=f"{props.major}.{props.minor}",
        vram_gb=round(props.total_memory / 1024**3, 2),
        cudnn=torch.backends.cudnn.version(),  # type: ignore[no-untyped-call]
        device_count=torch.cuda.device_count(),
    )

    generator = torch.Generator().manual_seed(0)
    a = torch.randn(1024, 1024, generator=generator)
    b = torch.randn(1024, 1024, generator=generator)
    expected = a @ b
    start = time.perf_counter()
    actual = (a.to(device) @ b.to(device)).cpu()
    torch.cuda.synchronize()
    data["matmul_ms_first_call"] = round((time.perf_counter() - start) * 1000, 2)
    max_err = (expected - actual).abs().max().item()
    data["matmul_max_abs_error"] = max_err

    # TF32 may be used on Ampere+, so allow a loose tolerance.
    if max_err > 1e-1:
        return CheckResult("cuda", Status.FAIL, f"GPU result mismatch (max err {max_err})", data)
    detail = (
        f"{props.name} (sm_{props.major}{props.minor}, {data['vram_gb']} GB), "
        f"CUDA {torch.version.cuda}, cuDNN {data['cudnn']}"
    )
    return CheckResult("cuda", Status.PASS, detail, data)


def check_jupyter_kernel(
    kernel_name: str = EXPECTED_ENV_NAME,
    executable: str = sys.executable,
) -> CheckResult:
    """The registered kernel must launch *this* interpreter, isolated from user site."""
    try:
        from jupyter_client.kernelspec import KernelSpecManager, NoSuchKernel
    except ImportError:
        return CheckResult("jupyter_kernel", Status.WARN, "jupyter_client not installed")

    try:
        spec = KernelSpecManager().get_kernel_spec(kernel_name)
    except NoSuchKernel:
        return CheckResult("jupyter_kernel", Status.FAIL, f"kernel '{kernel_name}' not registered")

    kernel_python = Path(spec.argv[0]).resolve()
    data = {"argv0": str(kernel_python), "env": dict(spec.env), "display": spec.display_name}
    if not kernel_python.exists():
        return CheckResult(
            "jupyter_kernel", Status.FAIL, f"kernel interpreter missing: {kernel_python}", data
        )
    if kernel_python != Path(executable).resolve():
        return CheckResult(
            "jupyter_kernel",
            Status.FAIL,
            f"kernel '{kernel_name}' points to {kernel_python}, not {executable}",
            data,
        )
    if spec.env.get("PYTHONNOUSERSITE") != "1":
        return CheckResult(
            "jupyter_kernel",
            Status.FAIL,
            "kernel does not set PYTHONNOUSERSITE=1 (user site-packages would leak in)",
            data,
        )
    return CheckResult(
        "jupyter_kernel", Status.PASS, f"'{spec.display_name}' → {kernel_python}", data
    )


# --------------------------------------------------------------------------- #
# Orchestration
# --------------------------------------------------------------------------- #
def _guard(name: str, fn: Callable[[], CheckResult]) -> CheckResult:
    try:
        return fn()
    except Exception as exc:
        logger.exception("Environment check %s crashed", name)
        return CheckResult(name, Status.FAIL, f"check crashed: {exc!r}")


def run_all_checks(require_gpu: bool = False, include_kernel: bool = True) -> EnvironmentReport:
    checks: list[CheckResult] = [
        check_python_version(),
        check_conda_env(),
        check_user_site_disabled(),
        *check_packages(),
        check_opencv_distributions(),
        _guard("opencv_gui", check_opencv_gui),
        _guard("cuda", lambda: check_cuda(require_gpu=require_gpu)),
    ]
    if include_kernel:
        checks.append(_guard("jupyter_kernel", check_jupyter_kernel))

    return EnvironmentReport(
        generated_at=datetime.now(UTC).isoformat(timespec="seconds"),
        platform={
            "system": platform.platform(),
            "machine": platform.machine(),
            "processor": platform.processor(),
            "python": sys.version.split()[0],
            "executable": sys.executable,
        },
        checks=checks,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Verify the yolo26 development/runtime environment."
    )
    parser.add_argument("--require-gpu", action="store_true", help="Fail if CUDA is unavailable.")
    parser.add_argument("--no-kernel", action="store_true", help="Skip the Jupyter kernel check.")
    parser.add_argument("--json", type=Path, help="Write the full report to this JSON file.")
    args = parser.parse_args(argv)

    report = run_all_checks(require_gpu=args.require_gpu, include_kernel=not args.no_kernel)
    print(report.to_markdown())
    print(f"\nOverall: {'OK' if report.ok else 'FAILED'}")
    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(json.dumps(report.to_dict(), indent=2) + "\n", encoding="utf-8")
    return 0 if report.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
