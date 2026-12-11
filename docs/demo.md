# Demonstration walkthrough

About 10 minutes, on the stock clip (camera `cam01`) or a live camera. Start everything with:

```powershell
.\scripts\demo\run_demo.ps1                 # stock clip
.\scripts\demo\run_demo.ps1 -Camera ipcam   # your phone camera
```

It opens the server and the pipeline in two windows and the dashboard in the browser. Record the screen with Windows Game Bar (**Win+Alt+R** to start and stop); recordings contain video frames, so keep them out of the repository.

| # | Show | Say |
|---|---|---|
| 1 | **Sign in** | Each user sees only their branches' cameras; roles admin, manager, viewer |
| 2 | **Live**: summary, video, table map, cards | Faces are blurred before anything leaves the pipeline. Tables were found automatically. States change within a second or two of people sitting down or leaving; timers count the time in each state |
| 3 | **Alerts bar** | Raised and cleared by the server from the live state: lost link, camera offline, long cleaning wait, long stay, over capacity |
| 4 | **Analytics**: period, heatmap, party sizes | Figures come from the stored history: meals, average stay, turnover, table and seat use, cleaning wait |
| 5 | **Layout**: move a table, Save | The pipeline checks the layout and uses it at once ("in use"); **More → Back to the automatic layout** undoes it |
| 6 | **Settings**: switch an alert off and on | Every threshold can be changed without a restart |
| 6b | **Camera address** (Live), and the theme menu (Light / Dark / System) | A network camera that moved to another IP is fixed from the browser: the new address is tried first and kept on the camera computer only |
| 7 | **An outage**: close the server window, wait 30 s, start it again | The pipeline keeps working and holds everything back; the dashboard reconnects by itself; the lost-link alert clears |
| 8 | **The check**: `& $py scripts\integration\compare_history.py` | Everything the pipeline recorded is on the server, exactly once, in its latest form |
| 9 | **SSMS**: `(localdb)\MSSQLLocalDB` → RestaurantMonitor | The same data in SQL Server tables |

Afterwards close both windows (or stop the auto-start tasks if they run).
