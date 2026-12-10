// Restaurant analytics (Module 3.14): figures for a period from /api/v1/analytics/summary,
// and the alerts of the period from /api/v1/alerts. Helpers in common.js.
"use strict";

const DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
const STEPS = [0.2, 0.4, 0.6, 0.8]; // heatmap: five shades of one colour, light = little use
const A = { me: null, cameras: [] };

const percent = (v) => (v == null ? "–" : `${Math.round(v * 100)} %`);
const hour = (h) => `${String(h).padStart(2, "0")}:00`;

async function start() {
  A.me = await api("/api/v1/auth/me");
  $("who").textContent = `${A.me.user_name} · ${A.me.roles.join(", ")}`;
  $("signout").addEventListener("click", async () => {
    try { await api("/api/v1/auth/logout", { method: "POST" }); } finally { location.href = "/login.html"; }
  });
  A.cameras = await api("/api/v1/cameras");
  for (const c of A.cameras) {
    $("f-camera").append(el("option", { value: `${c.pipeline_id}/${c.camera_id}`, text: c.name || c.camera_id }));
  }
  const saved = recall("analytics.range");
  if (saved && [...$("f-range").options].some((o) => o.value === saved)) $("f-range").value = saved;
  $("f-range").addEventListener("change", () => { remember("analytics.range", $("f-range").value); load(); });
  $("f-camera").addEventListener("change", load);
  $("filters").addEventListener("submit", (e) => e.preventDefault());
  await load();
}

function period() {
  const to = new Date();
  const from = new Date(to);
  const choice = $("f-range").value;
  if (choice === "today") from.setHours(0, 0, 0, 0);
  else from.setDate(from.getDate() - Number(choice));
  return { from: from.toISOString(), to: to.toISOString() };
}

async function load() {
  const { from, to } = period();
  let q = `from=${encodeURIComponent(from)}&to=${encodeURIComponent(to)}`;
  const camera = $("f-camera").value;
  if (camera) {
    const [pipeline, id] = camera.split("/");
    q += `&pipeline_id=${encodeURIComponent(pipeline)}&camera_id=${encodeURIComponent(id)}`;
  }
  $("f-status").textContent = "Loading…";
  try {
    const [summary, alerts] = await Promise.all([
      api(`/api/v1/analytics/summary?${q}`),
      api("/api/v1/alerts?active=false&limit=500"),
    ]);
    render(summary);
    const [start, end] = [new Date(from), new Date(to)];
    renderAlerts(alerts.filter((a) => new Date(a.raised_at) >= start && new Date(a.raised_at) < end
      && (!camera || `${a.pipeline_id}/${a.camera_id}` === camera || (a.camera_id == null && camera.startsWith(`${a.pipeline_id}/`)))));
    $("f-status").textContent = `Updated ${clock(new Date().toISOString())}`;
  } catch (e) {
    if (e.message !== "signed out") $("f-status").textContent = `Could not load: ${e.message}`;
  }
}

function render(r) {
  const s = r.sessions;
  $("a-sessions").textContent = String(s.completed);
  $("a-sessions-sub").textContent = `${s.short_excluded} short stops, ${s.abandoned} abandoned not counted`;
  $("a-average").textContent = duration(s.average_seconds);
  $("a-median").textContent = s.median_seconds == null ? "" : `half stay under ${duration(s.median_seconds)}`;
  const t = r.turnover;
  $("a-turnover").textContent = t.sessions_per_table_hour == null ? "–" : t.sessions_per_table_hour.toFixed(2);
  $("a-turnover-sub").textContent = `meals per table-hour · ${t.table_hours_observed} table-hours seen`;
  $("a-time").textContent = percent(r.utilisation.time);
  $("a-seats").textContent = r.utilisation.seats == null ? "of the time tables were seen" : `seats filled: ${percent(r.utilisation.seats)}`;
  const c = r.cleaning;
  $("a-cleaning").textContent = duration(c.average_delay_seconds);
  $("a-cleaning-sub").textContent = c.sessions_needing
    ? `${c.sessions_needing} tables · 9 in 10 within ${duration(c.p90_delay_seconds)}` : "no tables waited";

  renderHeatmap(r.heatmap, r.timezone);
  renderParty(s.by_party);
  renderFit(r.party_fit);
}

/** Weekday × hour, one colour from light (little use) to dark (much use); empty = not seen. */
function renderHeatmap(cells, zone) {
  $("heat-zone").textContent = `restaurant time (${zone})`;
  const byCell = new Map(cells.map((c) => [`${c.weekday}/${c.hour}`, c]));
  const hours = cells.length ? [Math.min(...cells.map((c) => c.hour)), Math.max(...cells.map((c) => c.hour))] : [0, 23];
  const span = [];
  for (let h = hours[0]; h <= hours[1]; h++) span.push(h);

  const W = 34, H = 26, left = 40, top = 20;
  const root = svg("svg", {
    viewBox: `0 0 ${left + span.length * W} ${top + 7 * H}`, role: "img",
    "aria-label": "Share of time tables were in use, by weekday and hour",
  });
  span.forEach((h, i) => {
    if (span.length > 12 && h % 2) return; // every other label when narrow
    const label = svg("text", { x: left + i * W + W / 2, y: top - 6, class: "axis", "text-anchor": "middle" });
    label.textContent = String(h).padStart(2, "0");
    root.append(label);
  });
  DAYS.forEach((day, d) => {
    const label = svg("text", { x: 0, y: top + d * H + H / 2 + 4, class: "axis" });
    label.textContent = day;
    root.append(label);
    span.forEach((h, i) => {
      const cell = byCell.get(`${d}/${h}`);
      const level = cell?.use == null ? null : STEPS.filter((s) => cell.use >= s).length;
      const rect = svg("rect", {
        x: left + i * W + 1, y: top + d * H + 1, width: W - 2, height: H - 2, rx: 3,
        class: level == null ? "cell none" : `cell l${level}`,
      });
      const title = svg("title");
      title.textContent = level == null
        ? `${day} ${hour(h)}: not seen`
        : `${day} ${hour(h)}: in use ${percent(cell.use)} of ${cell.observed_hours} table-hours seen`;
      rect.append(title);
      root.append(rect);
    });
  });
  $("heatmap").replaceChildren(root);

  const ranges = ["under 20 %", "20–40 %", "40–60 %", "60–80 %", "80 % or more"];
  $("heat-legend").replaceChildren(
    ...ranges.map((text, i) => el("span", {}, el("span", { class: `swatch l${i}`, "aria-hidden": "true" }), text)),
    el("span", {}, el("span", { class: "swatch none", "aria-hidden": "true" }), "not seen"));

  const seen = cells.filter((c) => c.use != null);
  const busiest = seen.reduce((best, c) => (!best || c.use > best.use ? c : best), null);
  $("heat-summary").textContent = busiest
    ? `Busiest: ${DAYS[busiest.weekday]} ${hour(busiest.hour)}, tables in use ${percent(busiest.use)} of the time.`
    : "No table use recorded in this period.";

  const table = $("heat-table");
  table.replaceChildren(el("thead", {}, el("tr", {},
    el("th", { text: "Day" }), ...span.map((h) => el("th", { text: String(h).padStart(2, "0") })))));
  const body = el("tbody");
  DAYS.forEach((day, d) => {
    body.append(el("tr", {}, el("th", { text: day }),
      ...span.map((h) => el("td", { text: percent(byCell.get(`${d}/${h}`)?.use) }))));
  });
  table.append(body);
}

function renderParty(rows) {
  const table = $("by-party");
  table.replaceChildren(el("thead", {}, el("tr", {},
    el("th", { text: "Party" }), el("th", { class: "num", text: "Meals" }), el("th", { class: "num", text: "Average stay" }))));
  const body = el("tbody");
  for (const r of rows) {
    body.append(el("tr", {},
      el("td", { text: r.party === "1" ? "1 guest" : `${r.party} guests` }),
      el("td", { class: "num", text: String(r.sessions) }),
      el("td", { class: "num", text: duration(r.average_seconds) })));
  }
  if (!rows.length) body.append(el("tr", {}, el("td", { colspan: "3", class: "muted", text: "No meals in this period." })));
  table.append(body);
}

function renderFit(fit) {
  const facts = [
    ["Meals with a known table size", String(fit.sessions_with_capacity)],
    ["Half the seats or more left empty", percent(fit.half_empty_share)],
    ["Empty seats per meal", fit.average_empty_seats == null ? "–" : fit.average_empty_seats.toFixed(1)],
  ];
  $("fit-facts").replaceChildren(...facts.flatMap(([k, v]) => [el("dt", { text: k }), el("dd", { text: v })]));
  const table = $("fit-pairs");
  table.replaceChildren(el("thead", {}, el("tr", {},
    el("th", { text: "Table seats" }), el("th", { text: "Party" }), el("th", { class: "num", text: "Meals" }))));
  const body = el("tbody");
  for (const p of fit.pairs) {
    body.append(el("tr", {},
      el("td", { text: String(p.capacity) }), el("td", { text: String(p.party) }),
      el("td", { class: "num", text: String(p.sessions) })));
  }
  table.append(body);
}

function renderAlerts(alerts) {
  const table = $("alert-history");
  table.replaceChildren(el("thead", {}, el("tr", {},
    el("th", { text: "Raised" }), el("th", { text: "Level" }), el("th", { text: "Alert" }),
    el("th", { text: "Lasted" }), el("th", { text: "Seen by" }))));
  const body = el("tbody");
  for (const a of alerts) {
    const end = a.cleared_at ? new Date(a.cleared_at) : new Date();
    body.append(el("tr", {},
      el("td", { text: new Date(a.raised_at).toLocaleString([], { dateStyle: "short", timeStyle: "short" }) }),
      el("td", { class: `sev-${a.severity}`, text: a.severity === "critical" ? "‼ Critical" : "! Warning" }),
      el("td", { text: a.message }),
      el("td", { text: (a.cleared_at ? "" : "ongoing, ") + duration((end - new Date(a.raised_at)) / 1000) }),
      el("td", { text: a.acknowledged_by || "–" })));
  }
  if (!alerts.length) body.append(el("tr", {}, el("td", { colspan: "5", class: "muted", text: "No alerts in this period." })));
  table.append(body);
}

start().catch((e) => {
  if (e.message !== "signed out") $("f-status").textContent = `Error: ${e.message}`;
});
