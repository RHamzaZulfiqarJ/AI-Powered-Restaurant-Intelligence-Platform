# AI-Powered Restaurant Intelligence Platform

Computer-vision pipeline that turns restaurant cameras into table-level occupancy:
- people counts and seated guests per table;
- table states (empty, occupied, away, needs cleaning);
- durations and dining sessions;
- history.

Tables are found automatically, so no drawing is needed for a new restaurant.

This repository holds two services:
- the **Python pipeline**, which watches the cameras;
- in [`server/`](server/README.md), the **ASP.NET Core server** (MVC, SQL Server), which stores everything and serves the dashboard, analytics, layout editor and settings to staff.

They talk through the [pipeline contract](docs/pipeline_contract.md).

- **Start here:** [docs/architecture.md](docs/architecture.md), then [docs/installation.md](docs/installation.md) (set-up, auto-start, health, after an outage)
- **Final report:** [reports/phase_reports/final.md](reports/phase_reports/final.md); plan and status: [docs/PROJECT_PLAN.md](docs/PROJECT_PLAN.md)
- **AI pipeline and data:** [docs/ai_pipeline.md](docs/ai_pipeline.md), [docs/dataset.md](docs/dataset.md), [docs/scenario_matrix.md](docs/scenario_matrix.md)
- **Interfaces:** [contract](docs/pipeline_contract.md) ([schemas](contracts/v1/)); [server API](docs/server_api.md); [pipeline's local API](docs/api.md); [databases](docs/database.md)
- **Demonstration:** [docs/demo.md](docs/demo.md) · **Module test reports:** [reports/module_reports/](reports/module_reports/)

> **Status:** Phases 1–3 completed (Modules 1.1–3.17, approved 2026-12-11). Testing used public stock footage only; accuracy on restaurant CCTV is measured at deployment.

---

## Requirements

| Component | Version |
|---|---|
| OS | Windows 10/11 or Linux (x86-64) |
| Miniconda | 24+ |
| Python | 3.12 (managed by conda) |
| NVIDIA driver | Supporting CUDA 13.0+ (optional: CPU works, slower) |
| .NET SDK | 10+ (the server) |
| SQL Server | LocalDB or any SQL Server (the server's database) |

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

While the server is unreachable, events wait in the local database and are sent when it returns. `/api/metrics/performance` shows the bridge under `bridge`: link state, backlog, errors.

**The server:** see [server/README.md](server/README.md) (`cd server; dotnet run --project RestaurantServer`, then `http://localhost:5100`).

**Both, started by Windows:** `.\scripts\service\install_autostart.ps1` ([docs/installation.md](docs/installation.md)).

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
docs/              architecture, installation, AI pipeline, dataset, scenarios, APIs, databases, plan
models/            model weights (git-ignored; SHA-256 in models/manifest.json)
notebooks/         Phase 1–2 evidence notebooks
reports/           module reports, phase reports, benchmarks
scripts/
  evaluate/        replays and scorers per module (mostly CPU, on cached detections)
  measure/         stream, push, soak and whole-system benchmarks of a running system
  integration/     compare the server's data with the pipeline's history
  service/         auto-start of both services (Task Scheduler), status
  demo/            start everything for a demonstration
  run/             produce detection logs and run the service on a clip (GPU)
  layout/          optional hand-drawn layouts: reference picture, editor, render
  export/          regenerate the API docs, config schemas and contract files
  verify_env.py    check the installation
src/restaurant_ai/ the pipeline package (camera, detection, tracking, posture,
                   occupancy, layout discovery, timers, database, pipeline, api,
                   contract, ...)
tests/             unit and integration tests
main.py            starts the camera services and the local API
server/            the ASP.NET Core server (MVC, SQL Server) and its tests; tailwind/ styles
```

## Security & privacy

- Camera credentials live only in `.env` (git-ignored). Never put RTSP URLs in JSON config.
- CCTV footage, frames, model weights and databases are never committed (`.gitignore` + pre-commit size check).
- Faces are blurred in every picture that leaves the pipeline (video stream, snapshots); messages to the server carry no pictures or camera addresses.
- Notebooks must not embed frames showing real customers; write such outputs to git-ignored folders.
