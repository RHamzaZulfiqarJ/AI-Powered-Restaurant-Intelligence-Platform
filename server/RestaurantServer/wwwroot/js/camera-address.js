// A network camera's address, changed from the Live page (Module 3.17). Helpers in common.js.
//
// GET /api/v1/network-cameras lists the network cameras this user may change (admins, and
// managers of the camera's branch), running or not, with what may be shown of the address:
// host:port only. PUT sends what was typed to the pipeline, which tries it (one frame within
// 10 s), keeps it in its .env and restarts the camera. A full address may hold a password: it
// is sent once and never shown again, so the field shows the IP and port only. The list of
// cameras to choose from is shown only when there is more than one.
"use strict";

const CameraAddress = (() => {
  const A = { cameras: [], chosen: null, busy: false, onChange: () => {} };
  const keyOf = (c) => `${c.pipeline_id}/${c.camera_id}`;

  async function init(onChange) {
    A.onChange = onChange || A.onChange;
    $("address-open").addEventListener("click", open);
    $("address-cancel").addEventListener("click", () => $("address-dialog").close());
    $("address-full").addEventListener("change", fillInput);
    $("address-form").addEventListener("submit", (e) => { e.preventDefault(); save(true); });
    $("address-anyway").addEventListener("click", () => save(false));
    $("address-input").addEventListener("input", () => { $("address-anyway").hidden = true; result("", ""); });
    await refresh().catch(() => {});
  }

  async function refresh() {
    A.cameras = await api("/api/v1/network-cameras");
    $("address-open").classList.toggle("hidden", A.cameras.length === 0);
    if (!A.cameras.some((c) => keyOf(c) === A.chosen)) A.chosen = A.cameras.length ? keyOf(A.cameras[0]) : null;
  }

  async function open() {
    result("", "");
    $("address-anyway").hidden = true;
    $("address-dialog").showModal();
    render();
    try { await refresh(); render(); } catch (e) { result("bad", e.message); }
  }

  const chosen = () => A.cameras.find((c) => keyOf(c) === A.chosen) || null;

  function render() {
    const list = $("address-cameras");
    list.replaceChildren(...A.cameras.map((c) => {
      const button = el("button", { type: "button", "aria-pressed": String(keyOf(c) === A.chosen) },
        el("span", {}, el("strong", { text: c.name || c.camera_id }), el("span", { class: "muted small", text: c.running ? " · on" : " · off" })),
        el("span", { class: "addr", text: c.address || "no address yet" }));
      button.addEventListener("click", () => { A.chosen = keyOf(c); result("", ""); $("address-anyway").hidden = true; render(); });
      return el("li", {}, button);
    }));
    list.classList.toggle("hidden", A.cameras.length < 2); // one camera: nothing to choose
    const camera = chosen();
    $("address-full").disabled = !camera || !camera.address; // nothing to keep: a full address is needed
    if (camera && !camera.address) $("address-full").checked = true;
    $("address-start-row").classList.toggle("hidden", !camera || camera.running);
    fillInput();
    $("address-save").disabled = !camera || A.busy;
  }

  function fillInput() {
    const camera = chosen();
    const full = $("address-full").checked;
    const input = $("address-input");
    input.closest("label").firstChild.textContent = full ? "Full address" : "IP address";
    input.placeholder = full ? "rtsp://user:password@192.168.1.40:554/stream" : "192.168.1.40";
    input.value = full || !camera ? "" : camera.address || "";
    $("address-hint").textContent = full
      ? "The camera's complete address, as given by the camera or its app. A password in it is kept on the camera computer only."
      : "Only the IP (and port) changes; the rest of the address stays the same.";
  }

  function result(kind, text) {
    const box = $("address-result");
    box.className = `result ${kind}`;
    box.textContent = text;
  }

  async function save(test) {
    const camera = chosen();
    const address = $("address-input").value.trim();
    if (!camera || A.busy) return;
    if (!address) { result("bad", "Enter the camera's address."); $("address-input").focus(); return; }
    A.busy = true;
    for (const id of ["address-save", "address-cancel", "address-anyway"]) $(id).disabled = true;
    result("busy", test ? "Testing the camera… this can take up to 30 seconds." : "Saving…");
    try {
      const done = await api(`/api/v1/network-cameras/${encodeURIComponent(camera.pipeline_id)}/${encodeURIComponent(camera.camera_id)}`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ address, test, start: !camera.running && $("address-start").checked }),
      });
      result("ok", done.restarted ? `Saved. The camera restarted with ${done.address}.`
        : done.started ? `Saved. The camera is on with ${done.address}.`
        : `Saved: ${done.address}. It is used when the camera is turned on.`);
      $("address-anyway").hidden = true;
      $("address-full").checked = false;
      await refresh().catch(() => {});
      render();
      A.onChange();
    } catch (e) {
      if (e.message === "signed out") return;
      result("bad", e.message);
      $("address-anyway").hidden = !test;
    } finally {
      A.busy = false;
      for (const id of ["address-save", "address-cancel", "address-anyway"]) $(id).disabled = false;
    }
  }

  return { init };
})();
