# AI-Powered Restaurant Intelligence Platform

Computer-vision pipeline that turns restaurant cameras into table-level occupancy:
- people counts and seated guests per table;
- table states (empty, occupied, away, needs cleaning);
- durations and dining sessions;
- history.

Tables are found automatically, so no drawing is needed for a new restaurant.

This repository holds the **Python pipeline** and, in [`server/`](server/README.md), the **ASP.NET Core server** that receives the pipeline's data through the [pipeline contract](docs/pipeline_contract.md) (plan §4.3). The server stores the data now (Module 3.11); users, dashboard, analytics and alerts are built on it next.

- **Plan, architecture and status:** [docs/PROJECT_PLAN.md](docs/PROJECT_PLAN.md) (status tracker in §20)
- **Pipeline contract** (for the ASP.NET Core side): [docs/pipeline_contract.md](docs/pipeline_contract.md), schemas in [contracts/v1/](contracts/v1/)
- **Local API** (diagnostics, live video, live push): [docs/api.md](docs/api.md)
- **Module test reports:** [reports/module_reports/](reports/module_reports/)

> **Status:** Phases 1–2 and Modules 3.1–3.11 completed (the Python pipeline and the ASP.NET Core server's ingest); next: the public API, dashboard, analytics and editor (3.12–3.15) and integration (3.16). Testing uses public stock footage only until a restaurant deployment.

---

## Requirements

| Component | Version |
|---|---|
| OS | Windows 10/11 or Linux (x86-64) |
| Miniconda | 24+ |
| Python | 3.12 (managed by conda) |
| NVIDIA driver | Supporting CUDA 13.0+ (optional: CPU works, slower) |

## Installation

All development uses the Miniconda environment **`yolo26`**.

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

## Running

```bash
python main.py                     # the cameras enabled in config/cameras.json + the local API
python main.py --camera ipcam      # choose cameras (repeatable); --list-cameras shows them
python main.py --no-pipeline       # history only, no cameras or GPU
```

Then open `http://127.0.0.1:8000/live` (live video and table states) or `/docs` (API). Cameras, ports and other settings are described in [docs/api.md](docs/api.md#starting-it).

**Sending to the ASP.NET Core server:**
1. In `config/bridge.json`, set `"enabled": true` and `"server_url"` to the server's address.
2. Put the pipeline's key in `.env` as `RAI_SERVER_KEY`.
3. Run `main.py` as usual.

While the server is unreachable, events wait in the local database and are sent when it returns. `/api/metrics/performance` shows the bridge under `bridge`: link state, backlog, errors. See [docs/pipeline_contract.md](docs/pipeline_contract.md).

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
config/            JSON configuration (cameras, models, thresholds, layouts) + schemas
contracts/v1/      pipeline contract: JSON Schemas and example messages (generated)
data/              footage, cached detections, history database, labels (mostly git-ignored)
docs/              plan, pipeline contract, local API, database
models/            model weights (git-ignored; SHA-256 in models/manifest.json)
notebooks/         Phase 1–2 evidence notebooks
reports/           module reports, phase reports, benchmarks
scripts/
  evaluate/        replays and scorers per module (mostly CPU, on cached detections)
  measure/         stream, push and soak measurements of a running system
  run/             produce detection logs and run the service on a clip (GPU)
  layout/          optional hand-drawn layouts: reference picture, editor, render
  export/          regenerate the API docs, config schemas and contract files
  verify_env.py    check the installation
src/restaurant_ai/ the pipeline package (camera, detection, tracking, posture,
                   occupancy, layout discovery, timers, database, pipeline, api,
                   contract, ...)
tests/             unit and integration tests
main.py            starts the camera services and the local API
```

## Security & privacy

- Camera credentials live only in `.env` (git-ignored). Never put RTSP URLs in JSON config.
- CCTV footage, frames, model weights and databases are never committed (`.gitignore` + pre-commit size check).
- Faces are blurred in every picture that leaves the pipeline (video stream, snapshots); messages to the server carry no pictures or camera addresses.
- Notebooks must not embed frames showing real customers; write such outputs to git-ignored folders.
