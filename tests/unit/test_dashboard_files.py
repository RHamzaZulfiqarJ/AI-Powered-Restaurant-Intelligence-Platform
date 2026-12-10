"""Modules 3.13 to 3.15b — static checks of the server's pages (no server, no browser).

The pages are Razor views (``server/RestaurantServer/Views``) in one shared layout; their
scripts and the built stylesheet are in ``wwwroot``.

* the scripts are valid JavaScript (``node --check``, skipped without Node.js);
* the views obey the server's Content-Security-Policy: no inline scripts, no inline
  styles, no event handlers, no resources from other sites (the network may be offline);
* data is inserted as text, never as HTML (no ``innerHTML``);
* the vendored SignalR client is the recorded file (SHA-256);
* the page links are in the layout once, and each page marks itself;
* the built stylesheet matches its Tailwind source (rebuilt and compared; skipped
  without the build tools in ``server/tailwind/node_modules``).
"""

from __future__ import annotations

import hashlib
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from restaurant_ai.core.paths import project_root

SERVER = project_root() / "server"
PROJECT = SERVER / "RestaurantServer"
WWWROOT = PROJECT / "wwwroot"
VIEWS = PROJECT / "Views"
TAILWIND = SERVER / "tailwind"
OWN = [p for p in WWWROOT.rglob("*") if p.is_file() and "lib" not in p.relative_to(WWWROOT).parts]
SIGNALR = WWWROOT / "lib" / "signalr" / "signalr.min.js"
SIGNALR_SHA256 = "97e9b97e642a72e5a470917147a2bf79f86cad829a5c6786adb10614d248bb95"
LAYOUT = VIEWS / "Shared" / "_Layout.cshtml"
PAGES = {  # view: (its script, its key in the layout's page links)
    "Home/Index.cshtml": ("~/js/dashboard.js", "live"),
    "Analytics/Index.cshtml": ("~/js/analytics.js", "analytics"),
    "Layout/Index.cshtml": ("~/js/editor.js", "layout"),
    "Settings/Index.cshtml": ("~/js/settings.js", "settings"),
}
ALL_VIEWS = sorted(p.relative_to(VIEWS).as_posix() for p in VIEWS.rglob("*.cshtml"))


def text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def test_the_page_files_exist() -> None:
    assert {"Shared/_Layout.cshtml", "Account/Login.cshtml", *PAGES} <= set(ALL_VIEWS)
    names = {p.relative_to(WWWROOT).as_posix() for p in OWN}
    assert {
        "css/app.css",
        "js/common.js",
        "js/theme.js",
        "js/dashboard.js",
        "js/analytics.js",
        "js/editor.js",
        "js/layout-model.js",
        "js/settings.js",
    } <= names
    assert not list(WWWROOT.glob("*.html")), "pages are views now (3.15b), not files in wwwroot"


@pytest.mark.parametrize(
    "script", sorted(p.relative_to(WWWROOT).as_posix() for p in WWWROOT.glob("js/*.js"))
)
def test_scripts_are_valid_javascript(script: str) -> None:
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js is not installed")
    done = subprocess.run([node, "--check", str(WWWROOT / script)], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr


@pytest.mark.parametrize("view", ALL_VIEWS)
def test_views_obey_the_content_security_policy(view: str) -> None:
    html = text(VIEWS / view)
    for script in re.findall(r"<script\b[^>]*>(.*?)</script>", html, flags=re.S):
        assert script.strip() == "", "inline script (blocked by script-src 'self')"
    assert not re.search(r"<script\b(?![^>]*\bsrc=)", html), "script without src"
    assert "<style" not in html, "inline <style> (blocked by style-src 'self')"
    assert not re.search(r"\sstyle=", html), "style attribute (blocked by style-src 'self')"
    assert not re.search(r"\son[a-z]+=", html), "inline event handler"
    for ref in re.findall(r'(?:src|href)="([^"]+)"', html):
        # ~/ and / are this server; @… is an address the view computes from its own list
        assert ref.startswith(("~/", "/", "@")) or ref == "data:,", f"not from this server: {ref}"


def test_no_resources_from_other_sites() -> None:
    allowed = {
        "http://www.w3.org/2000/svg",  # an XML namespace, not a download
        "https://tailwindcss.com",  # the licence comment at the top of the built stylesheet
    }
    for path in [*OWN, *VIEWS.rglob("*.cshtml")]:
        for url in re.findall(r"https?://[^\s\"'`)*]+", text(path)):
            assert url in allowed, f"{path.name}: {url}"


def test_data_is_inserted_as_text() -> None:
    for path in WWWROOT.joinpath("js").glob("*.js"):
        source = text(path)
        assert "innerHTML" not in source and "insertAdjacentHTML" not in source, path.name
        assert 'setAttribute("style"' not in source, path.name


def test_the_vendored_signalr_client_is_the_recorded_file() -> None:
    assert hashlib.sha256(SIGNALR.read_bytes()).hexdigest() == SIGNALR_SHA256
    assert SIGNALR_SHA256 in text(SIGNALR.parent / "README.md")


def test_the_layout_loads_the_theme_first_and_the_helpers_before_page_scripts() -> None:
    layout = text(LAYOUT)
    head = layout[: layout.index("</head>")]
    assert head.index("~/js/theme.js") < head.index("~/css/app.css")  # no flash of the wrong theme
    assert layout.index("~/js/common.js") < layout.index('RenderSectionAsync("Scripts"')
    login = text(VIEWS / "Account" / "Login.cshtml")
    assert "~/js/theme.js" in login and "~/css/app.css" in login


@pytest.mark.parametrize("view", sorted(PAGES))
def test_each_page_adds_its_script_last(view: str) -> None:
    html = text(VIEWS / view)
    scripts = re.findall(r'<script src="([^"]+)"', html[html.index("@section Scripts") :])
    assert scripts[-1] == PAGES[view][0]
    if view.startswith("Layout/"):
        assert scripts.index("~/js/layout-model.js") < scripts.index("~/js/editor.js")


def test_the_page_links_are_in_the_layout_once() -> None:
    layout = text(LAYOUT)
    assert re.findall(r'\("([^"]+)", "[^"]+", "([^"]+)"\)', layout) == [
        ("/", "live"),
        ("/analytics", "analytics"),
        ("/layout", "layout"),
        ("/settings", "settings"),
    ]
    assert 'aria-current="page"' in layout
    for view in PAGES:
        assert '<nav class="pages"' not in text(VIEWS / view), (
            f"{view}: page links belong in the layout"
        )


@pytest.mark.parametrize("view", sorted(PAGES))
def test_each_page_marks_itself_in_the_page_links(view: str) -> None:
    assert f'ViewData["Page"] = "{PAGES[view][1]}";' in text(VIEWS / view)


def test_the_built_stylesheet_matches_its_source(tmp_path: Path) -> None:
    cli = TAILWIND / "node_modules" / ".bin" / "tailwindcss"
    if shutil.which("npx") is None or not (cli.exists() or cli.with_suffix(".cmd").exists()):
        pytest.skip("the Tailwind build tools are not installed (npm install in server/tailwind)")
    out = tmp_path / "app.css"
    done = subprocess.run(
        f'npx tailwindcss -i ./app.css -o "{out}" --minify',
        cwd=TAILWIND,
        capture_output=True,
        text=True,
        shell=True,
        timeout=120,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    assert out.read_bytes() == (WWWROOT / "css" / "app.css").read_bytes(), (
        "wwwroot/css/app.css is out of date: run npm run build in server/tailwind"
    )


def layer(css: str, name: str) -> str:
    """The text of ``@layer <name>{…}`` in the built stylesheet (braces matched)."""
    start = css.index(f"@layer {name}{{") + len(f"@layer {name}{{")
    depth, i = 1, start
    while depth:
        depth += {"{": 1, "}": -1}.get(css[i], 0)
        i += 1
    return css[start : i - 1]


def test_no_class_of_ours_is_also_a_tailwind_utility() -> None:
    """A word in a view or script that is a utility name (``inline``, ``table``, …) makes
    Tailwind generate that utility, which then overrides our class of the same name."""
    css = text(WWWROOT / "css" / "app.css")
    names = re.compile(r"\.([a-zA-Z][\w-]*)(?=[\s{.,:>\[)])")
    utilities = set(names.findall(layer(css, "utilities")))
    components = set(names.findall(layer(css, "components")))
    same_effect = {"grid", "hidden"}  # the utility sets what our class sets anyway
    assert utilities & components <= same_effect, sorted(utilities & components - same_effect)
