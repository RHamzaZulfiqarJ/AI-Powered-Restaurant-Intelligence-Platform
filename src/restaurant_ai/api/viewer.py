"""The ``/live`` viewer page (Module 3.4): every running camera's stream with its
table states. Plain HTML and JavaScript, no external resources (works offline on
the restaurant network). The full dashboard is Module 3.7."""

VIEWER_HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Live cameras</title>
<style>
  :root {
    --bg: #f6f7f9; --card: #ffffff; --text: #1d232b; --muted: #5c6773; --line: #dde2e8;
    --occupied: #c0392b; --away: #d68910; --empty: #1e8449; --unknown: #7f8c8d;
    --cleaning: #6c3483;
  }
  @media (prefers-color-scheme: dark) {
    :root {
      --bg: #12161b; --card: #1b2128; --text: #e6e9ed; --muted: #9aa5b1; --line: #2c343d;
    }
  }
  * { box-sizing: border-box; }
  body { margin: 0; padding: 16px; background: var(--bg); color: var(--text);
         font: 14px/1.4 system-ui, -apple-system, "Segoe UI", sans-serif; }
  header { display: flex; justify-content: space-between; align-items: baseline;
           gap: 12px; flex-wrap: wrap; margin-bottom: 16px; }
  h1 { font-size: 20px; margin: 0; }
  .muted { color: var(--muted); }
  #grid { display: grid; gap: 16px;
          grid-template-columns: repeat(auto-fit, minmax(min(100%, 480px), 1fr)); }
  .card { background: var(--card); border: 1px solid var(--line); border-radius: 8px;
          overflow: hidden; }
  .card h2 { font-size: 15px; margin: 0; padding: 10px 12px; display: flex;
             justify-content: space-between; gap: 8px; }
  .video { background: #000; aspect-ratio: 16 / 9; display: flex; align-items: center;
           justify-content: center; }
  .video img { width: 100%; height: 100%; object-fit: contain; display: block; }
  .video .msg { color: #bbb; padding: 16px; text-align: center; }
  .info { padding: 10px 12px; display: flex; flex-direction: column; gap: 8px; }
  .chips { display: flex; flex-wrap: wrap; gap: 6px; }
  .chip { border-radius: 999px; padding: 2px 10px; color: #fff; font-size: 12px;
          background: var(--unknown); white-space: nowrap; }
  .chip.occupied { background: var(--occupied); } .chip.away { background: var(--away); }
  .chip.empty { background: var(--empty); } .chip.needs_cleaning { background: var(--cleaning); }
  .note { font-size: 12px; }
</style>
</head>
<body>
<header>
  <h1>Live cameras</h1>
  <span class="muted note">Faces are blurred. Frames about 3 per second.
    <a href="/docs">API</a></span>
</header>
<div id="grid"><p class="muted">Loading cameras...</p></div>
<script>
const grid = document.getElementById("grid");
const minutes = s => s < 60 ? Math.round(s) + " s" : Math.round(s / 60) + " min";

function card(cam) {
  const el = document.createElement("section");
  el.className = "card";
  el.innerHTML = `<h2><span></span><span class="muted note status"></span></h2>
    <div class="video"></div>
    <div class="info"><div class="muted totals"></div><div class="chips"></div></div>`;
  el.querySelector("h2 span").textContent = cam.name;
  const video = el.querySelector(".video");
  if (cam.running) {
    const img = document.createElement("img");
    img.alt = "Live video of " + cam.camera_id + " (faces blurred)";
    img.src = "/stream/" + encodeURIComponent(cam.camera_id);
    img.onerror = () => { video.innerHTML = '<div class="msg">Stream unavailable. '
      + 'Reload the page to retry.</div>'; };
    video.appendChild(img);
  } else {
    video.innerHTML = '<div class="msg">Not running. Start it with '
      + '<code>python main.py --camera ' + cam.camera_id + '</code></div>';
  }
  el.dataset.camera = cam.camera_id;
  return el;
}

async function load() {
  const cams = await (await fetch("/api/cameras")).json();
  grid.innerHTML = "";
  if (!cams.length) { grid.innerHTML = '<p class="muted">No cameras configured.</p>'; }
  cams.sort((a, b) => b.running - a.running);
  for (const cam of cams) grid.appendChild(card(cam));
  refresh();
  setInterval(refresh, 2000);
}

async function refresh() {
  let data;
  try { data = await (await fetch("/api/occupancy/current")).json(); } catch { return; }
  for (const cam of data.cameras) {
    const el = grid.querySelector(`[data-camera="${CSS.escape(cam.camera_id)}"]`);
    if (!el) continue;
    el.querySelector(".status").textContent =
      cam.status === "live" ? "camera " + (cam.camera_status || "?") : cam.status.replace("_", " ");
    const totals = el.querySelector(".totals");
    const chips = el.querySelector(".chips");
    chips.innerHTML = "";
    if (cam.status !== "live") { totals.textContent = ""; continue; }
    const people = cam.people ? cam.people.smoothed : 0;
    totals.textContent = cam.tables.length
      ? `${people} people · ${cam.totals.in_use} of ${cam.totals.tables} tables in use`
        + ` · ${cam.totals.guests} guests`
      : `${people} people · no tables found yet (they are discovered automatically)`;
    for (const t of cam.tables) {
      const chip = document.createElement("span");
      chip.className = "chip " + t.state;
      chip.textContent = `${t.table} ${t.state.replace("_", " ")} ${minutes(t.state_seconds)}`
        + (t.party ? ` · ${t.party}` : "");
      chips.appendChild(chip);
    }
  }
}
load();
</script>
</body>
</html>
"""
