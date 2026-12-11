# Installation and operation

How to set up both services on a restaurant computer, start them by themselves with Windows, check they are healthy, and what to do after an outage. For development set-up see the [README](../README.md); for what each part does see [architecture.md](architecture.md).

## 1. What the computer needs

| Component | Version | For |
|---|---|---|
| Windows | 10 or 11 (x86-64) | Both services (Task Scheduler for auto-start) |
| NVIDIA GPU and driver | CUDA 13.0 or newer | The pipeline at full speed (CPU works, slower) |
| Miniconda | 24+ | The Python environment `yolo26` (Python 3.12) |
| .NET SDK | 10 (LTS) or newer | The server |
| SQL Server | LocalDB (with SQL Server Express or Visual Studio), or any SQL Server | The server's database |
| Node.js | 20+ (optional) | Only to rebuild the page styles (Tailwind) after changing them |

## 2. The pipeline (Python)

```powershell
conda env create -f environment.yml
conda activate yolo26
pip install -r requirements.txt
pip install -e . --no-deps
copy .env.example .env          # then fill in: camera URLs, RAI_SERVER_KEY
rai-verify-env --require-gpu
```

- **Cameras:** `config/cameras.json` names each camera and its source; RTSP addresses go in `.env` only (`url_env`). A network camera's address can later be changed from the dashboard (**Live → Camera address**, admin or manager): the pipeline tries it, writes that one line of `.env` and restarts the camera.
- **The server:** `config/bridge.json`: `"enabled": true`, `"server_url": "http://<server>:5100"`; the key in `.env` as `RAI_SERVER_KEY` (the same key as the server's `Pipelines:<id>:Key`).
- **Models:** the weights in `models/` (checked against `models/manifest.json`).

## 3. The server (ASP.NET Core)

```powershell
cd server
dotnet user-secrets --project RestaurantServer set "Pipelines:restaurant-01:Key" "<a long random key>"
dotnet user-secrets --project RestaurantServer set "Pipelines:restaurant-01:VideoUrl" "http://localhost:8000"
dotnet user-secrets --project RestaurantServer set "Bootstrap:AdminUser" "admin"
dotnet user-secrets --project RestaurantServer set "Bootstrap:AdminPassword" "<10+ characters: upper, lower, digit, symbol>"
dotnet run --project RestaurantServer          # http://localhost:5100
```

- **Database:** created on the first start (`RestaurantMonitor` on `(localdb)\MSSQLLocalDB`) and upgraded by migrations on later starts. Another SQL Server: set `ConnectionStrings:Restaurant` the same way.
- **First admin:** created from `Bootstrap:AdminUser` / `Bootstrap:AdminPassword` while there is no user; other users on the Settings page.
- **From the SQLite database of 3.11–3.15:** stop the old server, then once: `dotnet run --project RestaurantServer -- import-sqlite RestaurantServer/App_Data/restaurant.db`.
- **Phones and tablets:** start with `-- --urls http://0.0.0.0:5100` on a trusted network; use HTTPS when the network is not trusted.

## 4. Start by itself with Windows

```powershell
.\scripts\service\install_autostart.ps1 -DryRun          # shows the steps, changes nothing
.\scripts\service\install_autostart.ps1 -Camera ipcam    # installs
Start-ScheduledTask -TaskName 'RestaurantMonitor Server'; Start-ScheduledTask -TaskName 'RestaurantMonitor Pipeline'
```

What it does:
1. publishes the server to `deploy\server` (Release);
2. writes `deploy\server\appsettings.Local.json` from the server's user secrets, readable by your account only (an installed server runs as Production, where user secrets are not read);
3. registers two tasks, **RestaurantMonitor Server** and **RestaurantMonitor Pipeline** (30 s later), each kept running by `scripts\service\run_forever.ps1`: started again 10 s after it stops; output in `logs\server.log` and `logs\pipeline.log` (rotated at 10 MB).

Options: `-AtStartup` starts with Windows before anyone signs in (asks for your Windows password once); `-ListenOnNetwork` makes the server reachable from other devices; `-Port`. After updating the code, run it again. Undo: `.\scripts\service\uninstall_autostart.ps1 [-RemoveFiles]`.

## 5. Is it healthy?

```powershell
.\scripts\service\status.ps1          # tasks, both services answering, last log lines
```

- **Dashboard:** the header shows **Live** when connected (**Cameras offline** when the pipeline is not); the alert bar shows lost links, cameras offline, tables waiting for cleaning. **Settings → Cameras** shows each camera's state, with the processing rate and delay under **Details**.
- **Pipeline:** `http://localhost:8000/api/metrics/performance`: processing rate per camera, latencies, memory, the bridge (`backlog` should stay near 0).
- **Server:** `http://localhost:5100/api/v1/pipelines` (admin or manager): each pipeline's link and the age of its live state.

## 6. After an outage

Nothing needs to be done: the pipeline keeps working and storing while the server or network is down, and sends everything when it can (drilled in `tests/integration/test_system_drills.py`). To confirm:

```powershell
& $py scripts\integration\compare_history.py      # asks for the admin password (or RAI_SERVER_PASSWORD in .env)
```

It compares the server's data with the pipeline's history: everything confirmed must be there, in its latest form (exit code 0). Changes still on their way are counted and left out; rows the pipeline has already pruned (older than 365 days) are counted as "only on the server".

## 7. Measuring performance

With both services running (and the camera of interest):

```powershell
& $py scripts\measure\benchmark_system.py --minutes 15
```

Writes `reports\benchmarks\system_benchmark.md`: processing rate, detection and cycle times, frame age, memory and GPU use, the server's live-state age, and the comparison at the end.

## 8. Troubleshooting

| What you see | What to do |
|---|---|
| Server stops at start: "Database provider 'Sqlite' is not supported" | Remove an old `Database:Provider` setting; copy old data with `import-sqlite` |
| Server cannot reach the database | `sqllocaldb info MSSQLLocalDB`; or set `ConnectionStrings:Restaurant` |
| "Cameras offline" on the dashboard | Is `main.py` running? `logs\pipeline.log`; `config/bridge.json` address and `RAI_SERVER_KEY` |
| Batches refused (401) | The key in `.env` and the server's `Pipelines:<id>:Key` differ |
| No video on the dashboard | `Pipelines:<id>:VideoUrl` must point at the pipeline's local API |
| A network camera moved to another IP address | **Live → Camera address**: type the new IP, **Test and save** |
| No **Camera address** button | Only admins and managers see it, and only for network cameras of a connected pipeline of contract 1.1 (Module 3.17) or newer |
| Styles look wrong after a change | `cd server/tailwind; npm install; npm run build` |
