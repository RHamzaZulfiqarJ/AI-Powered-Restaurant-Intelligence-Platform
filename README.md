# AI-Powered Restaurant Intelligence Platform

Turns restaurant cameras into live, table-level information for staff:

- people counted and seated guests per table;
- table states: empty, occupied, away, needs cleaning;
- how long each table has been in each state, dining sessions and their history;
- plates on each table, read as **has food** or **empty**.

Tables are found automatically, so a new restaurant needs no drawing. Faces are blurred in every picture that leaves the system.

The repository holds two services that run side by side:

```text
 camera(s) ──► Python pipeline (main.py) ──────────► ASP.NET Core server (server/) ──► browser
               people, tables, plates, timers         stores history, serves the
               local API + live video, port 8000      dashboard, port 5100
```

- **The Python pipeline** watches the cameras. It runs the AI models, keeps its own history in SQLite, and serves a local API and the live video.
- **The ASP.NET Core server** (MVC, SQL Server) receives everything over the [pipeline contract](docs/pipeline_contract.md). It serves the dashboard, analytics, layout editor and settings to staff, with logins and roles.

> **Status:** Phases 1–3 completed (Modules 1.1–3.17). Phase 4: 4.1 (processing at 10 frames per second) and 4.2 (plates: has food or empty) completed. Next: 4.3, eating detection per seated guest. All testing used public stock footage and a phone camera; accuracy on restaurant CCTV is measured at deployment. Plan and progress: [docs/PROJECT_PLAN.md](docs/PROJECT_PLAN.md).

---

## Contents

1. [Requirements](#1-requirements)
2. [Get the code](#2-get-the-code)
3. [Set up the Python pipeline](#3-set-up-the-python-pipeline)
4. [Set up the server](#4-set-up-the-server)
5. [Connect the two](#5-connect-the-two)
6. [Run it](#6-run-it)
7. [Use your own camera](#7-use-your-own-camera)
8. [Troubleshooting](#8-troubleshooting)
9. [Development](#9-development)
10. [Project layout](#10-project-layout)
11. [Further documentation](#11-further-documentation)
12. [Security and privacy](#12-security-and-privacy)

---

## 1. Requirements

| Component | Version | Needed for |
|---|---|---|
| OS | Windows 10/11 (x86-64). Linux works for the pipeline; the server needs a SQL Server it can reach | Everything below is written for Windows PowerShell |
| [Git](https://git-scm.com/) | any recent | Getting the code |
| [Miniconda](https://docs.anaconda.com/miniconda/) | 24+ | The Python environment `yolo26` (Python 3.12) |
| NVIDIA GPU and driver | driver supporting CUDA 13.0+ | Full speed. **Optional**: the pipeline runs on the CPU too, more slowly |
| [.NET SDK](https://dotnet.microsoft.com/download) | 10 or newer | The server |
| SQL Server | **LocalDB** (comes with Visual Studio or SQL Server Express) or any SQL Server | The server's database |
| Node.js | 20+ (optional) | Only to rebuild the dashboard styles after changing them |

Check what you have:

```powershell
git --version
conda --version
nvidia-smi                       # optional: shows the GPU and the CUDA version the driver supports
dotnet --list-sdks               # needs a 10.x (or newer) entry
sqllocaldb info MSSQLLocalDB     # LocalDB is installed if this prints its details
```

## 2. Get the code

```powershell
git clone https://github.com/RHamzaZulfiqarJ/AI-Powered-Restaurant-Intelligence-Platform.git
cd AI-Powered-Restaurant-Intelligence-Platform
```

All commands below run from this folder (the **project folder**) unless they say otherwise.

## 3. Set up the Python pipeline

### 3.1 Environment and packages

```powershell
conda env create -f environment.yml          # creates "yolo26" with Python 3.12
conda activate yolo26                         # also sets PYTHONNOUSERSITE=1 (keeps user-level packages out)
pip install -r requirements-dev.txt           # exact pinned versions, CUDA PyTorch included
pip install -e . --no-deps                    # this project, in editable mode
```

- **Runtime-only machine** (no tests or notebooks): use `requirements.txt` instead of `requirements-dev.txt`.
- **No NVIDIA GPU:** before installing, edit `requirements.txt`: change the `--extra-index-url .../cu130` line to `https://download.pytorch.org/whl/cpu`, and remove the `+cu130` suffixes from `torch` and `torchvision`.
- **Notebooks** (optional): `python -m ipykernel install --user --name yolo26 --display-name "Python (yolo26)" --env PYTHONNOUSERSITE 1`

### 3.2 Settings file `.env`

```powershell
copy .env.example .env
```

`.env` is git-ignored and holds everything machine-specific or secret. You fill in the server key in [step 5](#5-connect-the-two) and camera addresses in [step 7](#7-use-your-own-camera). Leave `RAI_CPU_AFFINITY` empty unless you know which cores to use. A core number the machine doesn't have stops the pipeline at start-up.

### 3.3 Models

Model weights are not in git. `models/manifest.json` records the SHA-256 of each one, and every file is checked against it when loaded.

| Model | File | How you get it |
|---|---|---|
| People and body points | `models/pose/yolo26s-pose.pt` | Downloaded automatically on first start (Ultralytics) |
| Objects on tables | `models/detection/yolo26s.pt` | Downloaded automatically on first start |
| Table finder | `models/open_vocab/yoloe-26s-seg.pt` | Downloaded automatically on first start |
| Face blurring (YuNet) | `models/privacy/face_detection_yunet_2023mar.onnx` | **Download it yourself** (command below). The pipeline doesn't start without it |
| Plates: detector and has-food / empty classifier | `models/plates/plate_detector_r2.pt`, `models/plates/plate_classifier_r3.pt` | **Trained for this project, not public.** Ask the maintainers for the two files. Without them the plate check switches itself off with a warning and everything else works |

Download the face model:

```powershell
mkdir models\privacy -Force
curl.exe -L -o models\privacy\face_detection_yunet_2023mar.onnx https://media.githubusercontent.com/media/opencv/opencv_zoo/main/models/face_detection_yunet/face_detection_yunet_2023mar.onnx
```

To retrain the plate models instead, see [reports/module_reports/4.2_plates.md](reports/module_reports/4.2_plates.md). The datasets are built from Open Images V7 and LVIS by the scripts in `scripts/datasets/`, and trained with `scripts/train/train_plates.py`.

### 3.4 Test footage

The default camera `cam01` plays a free public stock clip in real time, so you can try everything without a camera. Download it (Mixkit Stock Video Free License):

```powershell
mkdir data\raw\public_mixkit -Force
curl.exe -L -o data\raw\public_mixkit\mixkit_4385-1080.mp4 https://assets.mixkit.co/videos/4385/4385-1080.mp4
```

The clip is a time-lapse of a dining room, so guests come and go within seconds.

### 3.5 Check the installation

```powershell
rai-verify-env --require-gpu      # leave out --require-gpu without an NVIDIA GPU; add --no-kernel if you skipped the notebook kernel
python main.py --list-cameras     # the configured cameras
```

## 4. Set up the server

Secrets are kept in your user profile with `dotnet user-secrets`, never in the repository. First make a key that the pipeline will use to sign in to the server:

```powershell
python -c "import secrets; print(secrets.token_hex(32))"     # copy the 64-character result
```

Then, from the `server` folder:

```powershell
cd server
dotnet user-secrets --project RestaurantServer set "Pipelines:restaurant-01:Key" "<the key from above>"
dotnet user-secrets --project RestaurantServer set "Pipelines:restaurant-01:VideoUrl" "http://localhost:8000"
dotnet user-secrets --project RestaurantServer set "Bootstrap:AdminUser" "admin"
dotnet user-secrets --project RestaurantServer set "Bootstrap:AdminPassword" "<10+ characters: upper, lower, digit, symbol>"
cd ..
```

- **Database:** on the first start the server creates `RestaurantMonitor` on `(localdb)\MSSQLLocalDB`, and later versions upgrade it by themselves. To use another SQL Server, set `ConnectionStrings:Restaurant` the same way.
- **First admin:** created from `Bootstrap:AdminUser` / `Bootstrap:AdminPassword` on the first start, while there is no user yet. More users are added on the Settings page.
- **Styles:** the built stylesheet is committed, so Node.js isn't needed to run the server.

More on the server, its API and its tests: [server/README.md](server/README.md).

## 5. Connect the two

1. **The key:** in `.env`, set `RAI_SERVER_KEY` to the same key you gave the server in step 4.
2. **The link:** in `config/bridge.json`, set `"enabled": true` and `"server_url": "http://localhost:5100"` (use the server machine's address if it runs elsewhere).

The link is off in a fresh copy, so the pipeline also runs on its own. While the server is unreachable, the pipeline keeps everything in its local database and sends it when the server is back.

## 6. Run it

Two terminals, with the server first.

**Terminal 1: the server**

```powershell
cd server
dotnet run --project RestaurantServer
```

Wait for `Now listening on: http://localhost:5100`.

**Terminal 2: the pipeline**

```powershell
conda activate yolo26
python main.py                    # the cameras enabled in config/cameras.json (by default cam01, the stock clip)
```

The first start takes longer while the models download.

**Open http://localhost:5100** and sign in with the admin account from step 4. The pages:

| Page | What |
|---|---|
| **Live** | The camera with faces blurred, tables coloured by state, plates outlined (green has food, orange empty, grey undecided), guests and times per table, alerts |
| **Analytics** | Meals, stay lengths, table turnover, table and seat use, busy hours |
| **Layout** | Correct or redraw the tables found automatically |
| **Settings** | Alert thresholds, users, camera health |

The pipeline also has its own pages, for checking without the server: `http://127.0.0.1:8000/live` (video and table states) and `http://127.0.0.1:8000/docs` (its API).

Other ways to start:

```powershell
python main.py --camera ipcam     # choose cameras (repeatable); --list-cameras shows them
python main.py --no-pipeline      # history only: no cameras, no GPU
.\scripts\demo\run_demo.ps1       # opens the server, the pipeline and the browser together
```

To make both start with Windows and restart by themselves, see [docs/installation.md](docs/installation.md) (`scripts\service\install_autostart.ps1`).

## 7. Use your own camera

Three kinds of camera are already configured in `config/cameras.json`:

| Camera id | Source | What to set |
|---|---|---|
| `cam01` | The stock clip (step 3.4) | Nothing |
| `webcam` | A USB or built-in webcam | `python main.py --find-webcams` finds its number; set `index` in `config/cameras.json` |
| `ipcam` | A network camera or a phone camera app on the same Wi-Fi (RTSP or HTTP) | Its address in `.env` as `RAI_CAMERA_IPCAM_URL` |

**A phone as a camera:** install a camera app that streams over Wi-Fi, such as *IP Webcam* (Android) or *DroidCam*. Start its server, then put the video address it shows in `.env`:

```text
RAI_CAMERA_IPCAM_URL=http://192.168.1.23:8080/video      # IP Webcam
RAI_CAMERA_IPCAM_URL=http://192.168.1.23:4747/video      # DroidCam
RAI_CAMERA_IPCAM_URL=rtsp://<user>:<password>@192.168.1.50:554/stream
```

Then `python main.py --camera ipcam`. Later, an admin or manager can change a network camera's address from the dashboard (**Live → Camera address**). Camera addresses, which can hold passwords, are kept only in `.env`, never in JSON files.

**Tips for good results:**
- **Camera position:** high and looking down at the tables, like a ceiling camera.
- **Table discovery:** a new view needs a little while, with the tables in sight (ideally with someone seated), before tables appear. Plates are only checked on tables that have been found.

## 8. Troubleshooting

| What you see | Cause and fix |
|---|---|
| `ipcam: its stream URL is not set` although `.env` has it | The terminal has `PYTHONPATH` set to another copy of the code, which then looks for `.env` in its own folder. Run `Remove-Item Env:PYTHONPATH`, or open a new terminal |
| `CPUs [...] do not exist` at start-up | `RAI_CPU_AFFINITY` in `.env` names cores this machine doesn't have. Leave it empty |
| `YuNet model missing` | Download the face model (step 3.3) |
| `plate check unavailable` | The plate weights aren't in `models/plates/` (step 3.3). Everything else works |
| `Weights not found` or a hash mismatch | Delete the file named in the message and start again to download it fresh (automatic models only) |
| The server can't reach its database | `sqllocaldb info MSSQLLocalDB`; or set `ConnectionStrings:Restaurant` |
| Dashboard says **Cameras offline** | Is `main.py` running? Check `config/bridge.json` (step 5) and `logs\pipeline.log` |
| Pipeline's batches refused (401) | `RAI_SERVER_KEY` in `.env` and the server's `Pipelines:restaurant-01:Key` differ |
| No video on the dashboard | The server's `Pipelines:restaurant-01:VideoUrl` must point at the pipeline (`http://localhost:8000`) |
| Very slow on a machine with a GPU | `rai-verify-env --require-gpu` shows whether PyTorch sees CUDA. If not, reinstall with the CUDA index (step 3.1) |

More, including what to do after an outage: [docs/installation.md](docs/installation.md#8-troubleshooting).

## 9. Development

```powershell
pre-commit install                            # lint, format, type check and secret scan on every commit
pytest                                        # all hermetic unit tests
pytest -m integration                         # real models on footage (downloads weights, needs data/raw)
ruff check . ; ruff format --check . ; mypy   # what pre-commit runs
cd server ; dotnet test                       # the server's tests (throwaway databases on LocalDB)
```

- **Workflow:** every module is planned, approved, built, tested and reported in [reports/module_reports/](reports/module_reports/), with the measured results.
- **Styles:** after changing dashboard views or styles, rebuild them: `cd server/tailwind; npm install; npm run build`.

## 10. Project layout

```text
config/            JSON settings: cameras, models, thresholds, plates, layouts (+ schemas)
contracts/v1/      pipeline contract: JSON Schemas and example messages
data/              footage, cached detections, history database, labels (mostly git-ignored)
docs/              architecture, installation, AI pipeline, dataset, APIs, databases, plan
models/            model weights (git-ignored; SHA-256 in models/manifest.json)
notebooks/         Phase 1–2 evidence notebooks
reports/           module reports, phase reports, benchmarks
scripts/
  datasets/        build and review training sets (plates)
  train/           training (GPU)
  evaluate/        replays and scorers per module (mostly CPU)
  measure/         speed, soak and whole-system benchmarks
  run/             detection logs and the service on a clip (GPU)
  layout/          optional hand-drawn layouts
  service/         auto-start of both services (Windows Task Scheduler), status
  demo/            start everything for a demonstration
  integration/     compare the server's data with the pipeline's history
  export/          regenerate API docs, config schemas and contract files
src/restaurant_ai/ the pipeline package: camera, detection, tracking, posture, occupancy,
                   layout discovery, plates, timers, database, pipeline, api, bridge, contract
tests/             unit and integration tests
main.py            starts the camera services and the local API
server/            the ASP.NET Core server (MVC, SQL Server), its tests, tailwind/ styles
```

## 11. Further documentation

| Topic | Document |
|---|---|
| How the parts fit together | [docs/architecture.md](docs/architecture.md) |
| Installing on a restaurant computer, auto-start, health, outages | [docs/installation.md](docs/installation.md) |
| The AI pipeline, step by step, with measured accuracy | [docs/ai_pipeline.md](docs/ai_pipeline.md) |
| Test footage and labels | [docs/dataset.md](docs/dataset.md), [docs/scenario_matrix.md](docs/scenario_matrix.md) |
| Interfaces | [pipeline contract](docs/pipeline_contract.md), [server API](docs/server_api.md), [pipeline's local API](docs/api.md), [databases](docs/database.md) |
| A 10-minute demonstration | [docs/demo.md](docs/demo.md) |
| Plan, status and reports | [docs/PROJECT_PLAN.md](docs/PROJECT_PLAN.md), [reports/](reports/) |

## 12. Security and privacy

- **Secrets:** camera addresses and keys live only in `.env` and the server's user secrets. Never put them in JSON settings or commit them.
- **Never committed:** footage, frames, model weights and databases (`.gitignore`, plus a size check in pre-commit).
- **Faces** are blurred in every picture that leaves the pipeline (live video, snapshots). Messages to the server carry no pictures or camera addresses.
- **The pipeline's local API (port 8000) has no login:** let only the server reach it, and never expose it to the internet. Serve the dashboard over HTTPS on an untrusted network.
