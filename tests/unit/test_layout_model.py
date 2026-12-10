"""Module 3.15 — the editor's layout logic (``wwwroot/js/layout-model.js``) under Node.

* geometry and seat placement against known answers;
* **the same verdict as the pipeline:** layouts the editor makes are accepted by
  ``CameraLayout`` (the pipeline's own check), and broken layouts are refused by both —
  so the browser does not let through what the pipeline would refuse, nor block what it
  would take.

Skipped without Node.js.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from restaurant_ai.core.paths import project_root
from restaurant_ai.table_mapping.io import layout_path, load_layout
from restaurant_ai.table_mapping.model import CameraLayout

MODEL = project_root() / "server" / "RestaurantServer" / "wwwroot" / "js" / "layout-model.js"
NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="Node.js is not installed")


def run(tmp_path: Path, body: str) -> Any:
    """Run ``body`` (JavaScript; ``M`` is the layout model) and return its result as JSON."""
    script = tmp_path / "case.js"
    script.write_text(
        f"const M = require({json.dumps(str(MODEL))});\n"
        f"const out = (() => {{ {body} }})();\n"
        "process.stdout.write(JSON.stringify(out));\n",
        encoding="utf-8",
    )
    assert NODE is not None
    done = subprocess.run([NODE, str(script)], capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


SQUARE = [[0.1, 0.1], [0.3, 0.1], [0.3, 0.3], [0.1, 0.3]]
BOWTIE = [[0.1, 0.1], [0.3, 0.3], [0.3, 0.1], [0.1, 0.3]]


def test_geometry(tmp_path: Path) -> None:
    out = run(
        tmp_path,
        f"""
        const sq = {SQUARE}, bow = {BOWTIE};
        const right = [[0.2, 0.1], [0.4, 0.1], [0.4, 0.3], [0.2, 0.3]];
        const far = [[0.6, 0.6], [0.7, 0.6], [0.7, 0.7], [0.6, 0.7]];
        const touching = [[0.3, 0.1], [0.5, 0.1], [0.5, 0.3], [0.3, 0.3]];
        return {{
          area: M.area(sq), simple: M.isSimple(sq), bowtie: M.isSimple(bow),
          convex: M.isConvex(sq),
          half: M.overlapFraction(sq, right), none: M.overlapFraction(sq, far),
          touch: M.overlapFraction(sq, touching),
          moved: M.limitMove([sq], 0.8, -0.5), rect: M.rect(0.5, 0.4, -0.2, 0.2),
        }};
        """,
    )
    assert out["area"] == pytest.approx(0.04)
    assert out["simple"] and not out["bowtie"] and out["convex"]
    assert out["half"] == pytest.approx(0.5)
    assert out["none"] == 0 and out["touch"] == pytest.approx(0)
    assert out["moved"] == pytest.approx([0.7, -0.1])  # stops at the picture's edge
    assert out["rect"] == [[0, 0.2], [0.5, 0.2], [0.5, 0.4], [0, 0.4]]  # clamped, ordered


@pytest.mark.parametrize(
    ("polygon", "problem"),
    [
        ([[0.1, 0.1], [0.2, 0.2]], "at least 3"),
        ([[0.1, 0.1], [1.2, 0.1], [0.1, 0.3]], "outside"),
        (BOWTIE, "cross"),
        ([[0.1, 0.1], [0.101, 0.1], [0.101, 0.101]], "too small"),
        (SQUARE, None),
    ],
)
def test_polygon_problems(tmp_path: Path, polygon: list[list[float]], problem: str | None) -> None:
    out = run(tmp_path, f"return M.polygonProblem({polygon});")
    assert (out is None) if problem is None else (problem in out)


@pytest.mark.parametrize("count", range(1, 9))
def test_seats_split_the_table_without_overlap(tmp_path: Path, count: int) -> None:
    out = run(
        tmp_path,
        f"""
        const table = [[0.2, 0.3], [0.5, 0.3], [0.5, 0.45], [0.2, 0.45]];
        const seats = M.makeSeats("A1", table, {count}, "booth");
        let worst = 0;
        for (let i = 0; i < seats.length; i++)
          for (let j = i + 1; j < seats.length; j++)
            worst = Math.max(worst, M.overlapFraction(seats[i].polygon, seats[j].polygon));
        return {{ seats, worst, total: seats.reduce((a, s) => a + M.area(s.polygon), 0),
                  table: M.area(table) }};
        """,
    )
    seats = out["seats"]
    assert [s["id"] for s in seats] == [f"A1-S{i + 1}" for i in range(count)]
    assert {s["type"] for s in seats} == {"booth"}
    assert out["worst"] == pytest.approx(0, abs=1e-9)
    assert out["total"] == pytest.approx(out["table"])  # the cells fill the table area
    for s in seats:
        xs = [p[0] for p in s["polygon"]]
        ys = [p[1] for p in s["polygon"]]
        assert min(xs) >= 0.2 - 1e-9 and max(xs) <= 0.5 + 1e-9
        assert min(ys) >= 0.3 - 1e-9 and max(ys) <= 0.45 + 1e-9


def test_names_and_renaming(tmp_path: Path) -> None:
    out = run(
        tmp_path,
        """
        const layout = { tables: [{ id: "T1", seats: [{ id: "T1-S1" }, { id: "W2" }] }],
                         zones: [{ id: "T2" }] };
        const next = M.nextId(layout, "T");
        M.renameTable(layout.tables[0], "Window");
        return { next, ids: M.allIds(layout) };
        """,
    )
    assert out["next"] == "T3"  # T1 a table, T2 a zone
    assert out["ids"] == ["Window", "Window-S1", "W2", "T2"]


# ------------------------------------------------------------------ same verdict as the pipeline


def editor_layout(tmp_path: Path, script: str) -> dict[str, Any]:
    """The base layout (config/layouts/cam01.json) changed by ``script`` the way the editor does."""
    base = json.loads(load_layout(layout_path("cam01")).model_dump_json())
    result: dict[str, Any] = run(
        tmp_path, f"const layout = {json.dumps(base)};\n{script}\nreturn layout;"
    )
    return result


ACCEPTED = {
    "unchanged": "",
    "new table": (
        'const p = M.rect(0.02, 0.02, 0.12, 0.1); const id = M.nextId(layout, "T");'
        'layout.tables.push({ id, label: "", group: null, polygon: p, tabletop: null,'
        " seats: M.makeSeats(id, p, 5) });"
    ),
    "moved table": (
        "const t = layout.tables[0];"
        "const [dx, dy] = M.limitMove([t.polygon, ...t.seats.map(s => s.polygon)], -0.4, 0.3);"
        "t.polygon = M.shift(t.polygon, dx, dy);"
        "for (const s of t.seats) s.polygon = M.shift(s.polygon, dx, dy);"
    ),
    "renamed, reseated, relabelled": (
        'const t = layout.tables[1]; M.renameTable(t, "Window-2"); t.label = "By the window";'
        't.capacity = 3; t.seats = M.makeSeats(t.id, t.polygon, 3, "sofa");'
    ),
    "zone added": (
        'layout.zones.push({ id: M.nextId(layout, "Z"), kind: "walkway", label: "",'
        " polygon: M.rect(0.8, 0.8, 0.95, 0.95) });"
    ),
    "corner added": (
        "const p = layout.tables[0].polygon;"
        "p.splice(1, 0, [(p[0][0] + p[1][0]) / 2, p[0][1] - 0.01]);"
    ),
}

REFUSED = {
    "corner outside": "layout.tables[0].polygon[0] = [1.2, 0.3];",
    "crossing edges": "const p = layout.tables[0].polygon; [p[1], p[2]] = [p[2], p[1]];",
    "no seats": "layout.tables[0].seats = [];",
    "duplicate id": "layout.tables[1].id = layout.tables[0].id;",
    "bad id": 'layout.tables[0].id = "-bad id";',
    "capacity 0": "layout.tables[0].capacity = 0;",
    "unknown seat type": 'layout.tables[0].seats[0].type = "throne";',
    "unknown zone kind": 'layout.zones[0].kind = "garden";',
    "overlapping seats": (
        "const t = layout.tables[0]; t.seats[1].polygon = t.seats[0].polygon.map(p => [...p]);"
    ),
}


@pytest.mark.parametrize("case", sorted(ACCEPTED))
def test_what_the_editor_accepts_the_pipeline_accepts(tmp_path: Path, case: str) -> None:
    layout = editor_layout(tmp_path, ACCEPTED[case])
    problems = run(tmp_path, f"return M.validate({json.dumps(layout)});")
    assert problems == [], problems
    CameraLayout.model_validate(layout)  # the pipeline's check: no error


@pytest.mark.parametrize("case", sorted(REFUSED))
def test_what_the_editor_refuses_the_pipeline_refuses(tmp_path: Path, case: str) -> None:
    layout = editor_layout(tmp_path, REFUSED[case])
    problems = run(tmp_path, f"return M.validate({json.dumps(layout)});")
    assert problems, f"the editor let through: {case}"
    assert all(p["message"] for p in problems)
    with pytest.raises(ValidationError):
        CameraLayout.model_validate(layout)
