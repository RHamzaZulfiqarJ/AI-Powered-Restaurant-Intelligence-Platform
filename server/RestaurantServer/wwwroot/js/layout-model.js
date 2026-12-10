// Layout logic for the editor (Module 3.15): geometry, seats, checks. No page code, so it
// is tested with Node (tests/unit/test_layout_model.py). The checks follow the pipeline's
// own (table_mapping/model.py); the pipeline checks again before it uses a layout.
//
// Points are normalised [x, y] in 0..1 of the camera picture.
"use strict";

(function (root) {
  const ID_PATTERN = /^[A-Za-z0-9][A-Za-z0-9_.-]{0,39}$/;
  const MIN_AREA = 2e-5;
  const MAX_SEAT_OVERLAP = 0.3;
  const SEAT_TYPES = ["chair", "booth", "stool", "sofa", "high_chair"];
  const ZONE_KINDS = ["walkway", "staff_only", "ignore"];

  const clone = (value) => JSON.parse(JSON.stringify(value));
  const round = (v) => Math.round(v * 1e5) / 1e5; // ~0.01 px at 1280 px: tidy JSON

  function signedArea(poly) {
    let sum = 0;
    for (let i = 0; i < poly.length; i++) {
      const [x1, y1] = poly[i];
      const [x2, y2] = poly[(i + 1) % poly.length];
      sum += x1 * y2 - x2 * y1;
    }
    return sum / 2;
  }

  const area = (poly) => Math.abs(signedArea(poly));

  function cross(o, a, b) {
    return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0]);
  }

  /** Do segments p1-p2 and p3-p4 cross or touch? */
  function segmentsIntersect(p1, p2, p3, p4) {
    const d1 = cross(p3, p4, p1), d2 = cross(p3, p4, p2), d3 = cross(p1, p2, p3), d4 = cross(p1, p2, p4);
    if (((d1 > 0 && d2 < 0) || (d1 < 0 && d2 > 0)) && ((d3 > 0 && d4 < 0) || (d3 < 0 && d4 > 0))) return true;
    const on = (p, q, r) => Math.min(p[0], r[0]) <= q[0] && q[0] <= Math.max(p[0], r[0])
      && Math.min(p[1], r[1]) <= q[1] && q[1] <= Math.max(p[1], r[1]);
    return (d1 === 0 && on(p3, p1, p4)) || (d2 === 0 && on(p3, p2, p4))
      || (d3 === 0 && on(p1, p3, p2)) || (d4 === 0 && on(p1, p4, p2));
  }

  /** No edge crosses another (except neighbours at their shared corner). */
  function isSimple(poly) {
    const n = poly.length;
    for (let i = 0; i < n; i++) {
      for (let j = i + 1; j < n; j++) {
        if (j === i + 1 || (i === 0 && j === n - 1)) continue; // neighbours
        if (segmentsIntersect(poly[i], poly[(i + 1) % n], poly[j], poly[(j + 1) % n])) return false;
      }
    }
    for (let i = 0; i < n; i++) {
      const [a, b] = [poly[i], poly[(i + 1) % n]];
      if (a[0] === b[0] && a[1] === b[1]) return false; // a corner twice
    }
    return true;
  }

  function isConvex(poly) {
    let sign = 0;
    for (let i = 0; i < poly.length; i++) {
      const c = cross(poly[i], poly[(i + 1) % poly.length], poly[(i + 2) % poly.length]);
      if (c !== 0) {
        if (sign !== 0 && Math.sign(c) !== sign) return false;
        sign = Math.sign(c);
      }
    }
    return true;
  }

  /** The part of `subject` inside the convex polygon `clipper` (Sutherland–Hodgman). */
  function clip(subject, clipper) {
    const ccw = signedArea(clipper) > 0;
    const inside = (p, a, b) => (ccw ? cross(a, b, p) >= 0 : cross(a, b, p) <= 0);
    const meet = (p, q, a, b) => {
      const [x1, y1, x2, y2, x3, y3, x4, y4] = [...p, ...q, ...a, ...b];
      const d = (x1 - x2) * (y3 - y4) - (y1 - y2) * (x3 - x4);
      if (d === 0) return p;
      const t = ((x1 - x3) * (y3 - y4) - (y1 - y3) * (x3 - x4)) / d;
      return [x1 + t * (x2 - x1), y1 + t * (y2 - y1)];
    };
    let output = subject;
    for (let i = 0; i < clipper.length && output.length; i++) {
      const a = clipper[i], b = clipper[(i + 1) % clipper.length];
      const input = output;
      output = [];
      for (let j = 0; j < input.length; j++) {
        const p = input[j], q = input[(j + 1) % input.length];
        if (inside(q, a, b)) {
          if (!inside(p, a, b)) output.push(meet(p, q, a, b));
          output.push(q);
        } else if (inside(p, a, b)) {
          output.push(meet(p, q, a, b));
        }
      }
    }
    return output;
  }

  /** Shared area as a share of the smaller polygon; null when neither is convex (the pipeline checks it). */
  function overlapFraction(a, b) {
    let shared;
    if (isConvex(b)) shared = clip(a, b);
    else if (isConvex(a)) shared = clip(b, a);
    else return null;
    const smaller = Math.min(area(a), area(b));
    return shared.length >= 3 && smaller > 0 ? area(shared) / smaller : 0;
  }

  function bbox(poly) {
    const xs = poly.map((p) => p[0]), ys = poly.map((p) => p[1]);
    return { x0: Math.min(...xs), y0: Math.min(...ys), x1: Math.max(...xs), y1: Math.max(...ys) };
  }

  function rect(x0, y0, x1, y1) {
    const [l, r] = [Math.min(x0, x1), Math.max(x0, x1)].map((v) => round(Math.min(1, Math.max(0, v))));
    const [t, b] = [Math.min(y0, y1), Math.max(y0, y1)].map((v) => round(Math.min(1, Math.max(0, v))));
    return [[l, t], [r, t], [r, b], [l, b]];
  }

  /** Move by (dx, dy), limited so that every polygon stays inside the picture. */
  function limitMove(polys, dx, dy) {
    const boxes = polys.filter(Boolean).map(bbox);
    if (!boxes.length) return [dx, dy];
    const x0 = Math.min(...boxes.map((b) => b.x0)), x1 = Math.max(...boxes.map((b) => b.x1));
    const y0 = Math.min(...boxes.map((b) => b.y0)), y1 = Math.max(...boxes.map((b) => b.y1));
    return [Math.min(1 - x1, Math.max(-x0, dx)), Math.min(1 - y1, Math.max(-y0, dy))];
  }

  const shift = (poly, dx, dy) => poly.map(([x, y]) => [round(x + dx), round(y + dy)]);

  /** Seats as the table area split into non-overlapping cells, as automatic discovery does. */
  function makeSeats(tableId, polygon, count, type = "chair") {
    const n = Math.max(1, Math.min(20, Math.round(count)));
    const b = bbox(polygon);
    const wide = b.x1 - b.x0 >= b.y1 - b.y0;
    const rows = n === 1 ? 1 : 2;
    const cols = Math.ceil(n / rows);
    const seats = [];
    for (let i = 0; i < n; i++) {
      const col = Math.floor(i / rows);
      const lastAlone = n % 2 === 1 && col === cols - 1; // an odd seat takes a whole end
      const row = lastAlone ? 0 : i % rows;
      const span = lastAlone ? rows : 1;
      // along the long side: columns; across it: rows
      const [u0, u1] = [col / cols, (col + 1) / cols];
      const [v0, v1] = [row / rows, (row + span) / rows];
      const at = (u, v) => (wide
        ? [b.x0 + u * (b.x1 - b.x0), b.y0 + v * (b.y1 - b.y0)]
        : [b.x0 + v * (b.x1 - b.x0), b.y0 + u * (b.y1 - b.y0)]);
      const corners = [at(u0, v0), at(u1, v0), at(u1, v1), at(u0, v1)].map(([x, y]) => [round(x), round(y)]);
      seats.push({ id: `${tableId}-S${i + 1}`, type, polygon: corners });
    }
    return seats;
  }

  function allIds(layout) {
    const ids = [];
    for (const t of layout.tables || []) {
      ids.push(t.id);
      for (const s of t.seats || []) ids.push(s.id);
    }
    for (const z of layout.zones || []) ids.push(z.id);
    return ids;
  }

  /** The first free id like T1, T2, … */
  function nextId(layout, prefix) {
    const taken = new Set(allIds(layout));
    for (let i = 1; ; i++) if (!taken.has(`${prefix}${i}`)) return `${prefix}${i}`;
  }

  /** Rename a table; its seats named after it ("A1-S1") follow. */
  function renameTable(table, newId) {
    const old = table.id;
    table.id = newId;
    for (const s of table.seats || []) {
      if (s.id.startsWith(`${old}-`)) s.id = newId + s.id.slice(old.length);
    }
  }

  function polygonProblem(poly) {
    if (!Array.isArray(poly) || poly.length < 3) return "needs at least 3 corners";
    if (poly.some((p) => !Array.isArray(p) || p.length !== 2 || p.some((v) => typeof v !== "number" || !isFinite(v)))) {
      return "corners must be [x, y] numbers";
    }
    if (poly.some(([x, y]) => x < 0 || x > 1 || y < 0 || y > 1)) return "goes outside the picture";
    if (!isSimple(poly)) return "edges cross each other";
    if (area(poly) < MIN_AREA) return "is too small";
    return null;
  }

  /** Everything the pipeline would refuse, as [{ kind, id, message }]. Empty = can be saved. */
  function validate(layout) {
    const problems = [];
    const add = (kind, id, message) => problems.push({ kind, id, message });
    const checkId = (kind, id) => {
      if (typeof id !== "string" || !ID_PATTERN.test(id)) {
        add(kind, id, `ID "${id}" must start with a letter or digit and use only letters, digits, _ . - (at most 40)`);
      }
    };
    for (const t of layout.tables || []) {
      checkId("table", t.id);
      const p = polygonProblem(t.polygon);
      if (p) add("table", t.id, `Table ${t.id} ${p}`);
      if (t.tabletop != null) {
        const q = polygonProblem(t.tabletop);
        if (q) add("table", t.id, `Tabletop of ${t.id} ${q}`);
      }
      if (!t.seats || t.seats.length === 0) add("table", t.id, `Table ${t.id} needs at least 1 seat`);
      if (t.capacity != null && !(Number.isInteger(t.capacity) && t.capacity >= 1)) {
        add("table", t.id, `Capacity of ${t.id} must be a whole number of 1 or more, or empty`);
      }
      for (const s of t.seats || []) {
        checkId("seat", s.id);
        if (!SEAT_TYPES.includes(s.type)) add("seat", s.id, `Seat ${s.id}: unknown type "${s.type}"`);
        const q = polygonProblem(s.polygon);
        if (q) add("seat", s.id, `Seat ${s.id} ${q}`);
      }
    }
    for (const z of layout.zones || []) {
      checkId("zone", z.id);
      if (!ZONE_KINDS.includes(z.kind)) add("zone", z.id, `Zone ${z.id}: unknown kind "${z.kind}"`);
      const q = polygonProblem(z.polygon);
      if (q) add("zone", z.id, `Zone ${z.id} ${q}`);
    }
    const ids = allIds(layout);
    for (const id of new Set(ids.filter((x, i) => ids.indexOf(x) !== i))) {
      add("layout", id, `ID "${id}" is used more than once`);
    }
    const seats = (layout.tables || []).flatMap((t) => t.seats || []).filter((s) => !polygonProblem(s.polygon));
    for (let i = 0; i < seats.length; i++) {
      for (let j = i + 1; j < seats.length; j++) {
        const f = overlapFraction(seats[i].polygon, seats[j].polygon);
        if (f != null && f > MAX_SEAT_OVERLAP) {
          add("seat", seats[i].id, `Seats ${seats[i].id} and ${seats[j].id} overlap by ${Math.round(f * 100)} % `
            + `(at most ${MAX_SEAT_OVERLAP * 100} %): one person could match both`);
        }
      }
    }
    return problems;
  }

  const LayoutModel = {
    ID_PATTERN, MIN_AREA, MAX_SEAT_OVERLAP, SEAT_TYPES, ZONE_KINDS,
    clone, area, isSimple, isConvex, clip, overlapFraction, bbox, rect, limitMove, shift,
    makeSeats, allIds, nextId, renameTable, polygonProblem, validate,
  };
  if (typeof module !== "undefined" && module.exports) module.exports = LayoutModel;
  else root.LayoutModel = LayoutModel;
})(typeof window !== "undefined" ? window : globalThis);
