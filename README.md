# AI-Powered Restaurant Intelligence Platform

Computer-vision system that turns restaurant CCTV footage into table-level occupancy
intelligence: people counts, seated customers per table, occupied/empty durations,
and historical analytics, served through a FastAPI backend and a browser dashboard.

- **Architecture & roadmap:** [docs/PROJECT_PLAN.md](docs/PROJECT_PLAN.md)
- **Module test reports:** [reports/module_reports/](reports/module_reports/)

> **Status:** Phase 1 in progress. See the status tracker in the project plan.

---

## Requirements

| Component | Version |
|---|---|
| OS | Windows 10/11 or Linux (x86-64) |
| Miniconda | 24+ |
| Python | 3.12 (managed by conda) |
| NVIDIA driver | Supporting CUDA 13.0+ (optional: CPU works, slower) |

## Installation

All development and notebook execution uses the Miniconda environment **`yolo26`**.

```bash
# 1. Create the environment
conda env create -f environment.yml          # creates "yolo26" with Python 3.12

# 2. Activate. environment.yml sets PYTHONNOUSERSITE=1, which isolates the env from
#    user-level site-packages (otherwise unrelated packages leak in).
conda activate yolo26

# 3. Install exact pinned dependencies (includes CUDA PyTorch from the PyTorch index)
pip install -r requirements-dev.txt           # development machine
# pip install -r requirements.txt             # production / runtime-only machine

# 4. Install this project in editable mode
pip install -e . --no-deps

# 5. Register the Jupyter kernel (isolated from user site-packages)
python -m ipykernel install --user --name yolo26 --display-name "Python (yolo26)" --env PYTHONNOUSERSITE 1

# 6. Configure secrets
cp .env.example .env                          # then fill in camera URLs

# 7. Verify everything
rai-verify-env --require-gpu                  # omit --require-gpu on CPU-only machines
```

**CPU-only machines:** replace the `--extra-index-url .../cu130` line in `requirements.txt`
with `https://download.pytorch.org/whl/cpu` and drop the `+cu130` suffixes.

## Development workflow

```bash
pre-commit install          # lint, format, type-check and secret scan on every commit
pytest                      # all hermetic tests
pytest -m env               # verify the real installation (yolo26, CUDA, kernel)
pytest -m integration       # real models on footage (downloads weights, needs data/raw)
ruff check . && ruff format --check . && mypy
```

## Project layout

```text
config/      JSON configuration (tables, zones, thresholds) + JSON schemas
data/        footage, frames and ground-truth labels (git-ignored, private)
docs/        project plan and technical documentation
models/      model weights (git-ignored)
notebooks/   exploration and evidence notebooks, per phase
reports/     module test reports, phase reports, benchmarks
scripts/     operational helper scripts
src/restaurant_ai/   the application package
tests/       unit / integration / performance tests
```

## Security & privacy

- Camera credentials live only in `.env` (git-ignored). Never put RTSP URLs in JSON config.
- CCTV footage, frames and model weights are never committed (`.gitignore` + pre-commit size check).
- Notebooks must not embed frames showing real customers; write such outputs to git-ignored folders.
