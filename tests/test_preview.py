import json
import subprocess
from pathlib import Path

import pytest

from harness.policy import HarnessError
from harness.preview import PreviewNotFound, PreviewServer


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def angular_ws(tmp_path):
    """A workspace shaped like an Angular build: dist/<app>/browser with <base href="/">."""
    ws = tmp_path / "br-1"
    browser = ws / "dist" / "hcm" / "browser"
    browser.mkdir(parents=True)
    (browser / "index.html").write_text('<html><head><base href="/"></head><body><app-root></app-root>'
                                        '<script type="module" src="main.js"></script></body></html>')
    (browser / "main.js").write_text("console.log('app')")
    (ws / "src").mkdir()
    (ws / "src" / "index.html").write_text("<html>source, not built</html>")
    (ws / ".buildroom").mkdir()
    (ws / ".buildroom" / "preview.json").write_text(json.dumps({
        "entry": "/dashboard", "routes": ["/dashboard"],
        "storage": {"localStorage": {"token": "demo"}},
        "mocks": [{"method": "GET", "url": "*/api/headcount*", "body": {"total": 42, "note": "</script>"}}],
    }))
    git(ws, "init", "-q")
    git(ws, "-c", "user.email=t@example.com", "-c", "user.name=t", "add", "-A")
    git(ws, "-c", "user.email=t@example.com", "-c", "user.name=t", "commit", "-qm", "build")
    return ws, git(ws, "rev-parse", "HEAD")


def open_preview(ws: Path, sha: str):
    server = PreviewServer(ws.parent)
    info = server.info({"id": ws.name}, {"sha": sha, "passed": True})
    assert info["available"], info
    return server, info, info["url"].split("/")[2]


def test_angular_build_is_found_and_spa_routes_fall_back(angular_ws):
    ws, sha = angular_ws
    server, info, token = open_preview(ws, sha)
    assert info["root"] == "dist/hcm/browser"
    assert info["entry"] == "dashboard" and "dashboard" in info["pages"] and info["mocks"] == 1

    html, media = server.file(token, "dashboard")
    text = html.decode()
    assert media.startswith("text/html")
    assert f'<base href="/preview/{token}/">' in text and '<base href="/">' not in text
    assert '"token": "demo"' in text and "</script>\"" not in text  # data cannot break out of the script
    assert server.file(token, "main.js")[1].startswith("text/javascript")


def test_static_apps_in_several_folders_are_all_listed(tmp_path):
    ws = tmp_path / "br-2"
    for app in ("home-dashboard", "leave-calendar"):
        (ws / app).mkdir(parents=True)
        (ws / app / "index.html").write_text(f'<html><head><link href="styles.css"></head><body>{app}</body></html>')
        (ws / app / "styles.css").write_text("body{}")
    (ws / "tests").mkdir()
    (ws / "tests" / "fixture.html").write_text("<html>test fixture</html>")
    git(ws, "init", "-q")
    git(ws, "-c", "user.email=t@example.com", "-c", "user.name=t", "add", "-A")
    git(ws, "-c", "user.email=t@example.com", "-c", "user.name=t", "commit", "-qm", "apps")
    server, info, token = open_preview(ws, git(ws, "rev-parse", "HEAD"))
    assert info["root"] == "."
    assert info["pages"] == ["home-dashboard/index.html", "leave-calendar/index.html"]
    assert info["entry"] == "home-dashboard/index.html"

    text = server.file(token, "leave-calendar/index.html")[0].decode()
    assert f'<base href="/preview/{token}/leave-calendar/">' in text
    assert server.file(token, "leave-calendar/styles.css")[1].startswith("text/css")


def test_refuses_traversal_dotfiles_and_missing_assets(angular_ws):
    ws, sha = angular_ws
    server, _, token = open_preview(ws, sha)
    for bad in ("../../.buildroom/preview.json", ".git/config", "..%2F..", "missing.js", "a\\b"):
        with pytest.raises(PreviewNotFound):
            server.file(token, bad)
    with pytest.raises(PreviewNotFound):
        server.file("unknown-token", "index.html")


def commit(ws: Path, message: str) -> str:
    git(ws, "add", "-A")
    git(ws, "-c", "user.email=t@example.com", "-c", "user.name=t", "commit", "-qm", message)
    return git(ws, "rev-parse", "HEAD")


def run_on(ws: Path, base: str) -> dict:
    return {"id": ws.name, "base_branch": "main", "data": {"repo_profile": {"base_sha": base}}}


@pytest.fixture
def apps_ws(tmp_path):
    """Two static apps and a root page, committed as the base of a build."""
    ws = tmp_path / "br-3"
    ws.mkdir()
    (ws / "index.html").write_text("<html><head></head><body>root</body></html>")
    for app in ("home-dashboard", "leave-calendar"):
        (ws / app).mkdir()
        (ws / app / "index.html").write_text(f"<html><head></head><body>{app}</body></html>")
        (ws / app / "styles.css").write_text("body{}")
    (ws / "README.md").write_text("demo")
    git(ws, "init", "-q")
    return ws, commit(ws, "base")


def test_only_pages_changed_by_the_build_are_listed(apps_ws):
    ws, base = apps_ws
    (ws / "leave-calendar" / "styles.css").write_text("body{color:red}")
    (ws / "README.md").write_text("changed")
    sha = commit(ws, "build")
    server = PreviewServer(ws.parent)
    info = server.info(run_on(ws, base), {"sha": sha, "passed": True})
    assert info["pages"] == ["leave-calendar/index.html"]
    assert info["entry"] == "leave-calendar/index.html" and info["scoped"] is True
    token = info["url"].split("/")[2]
    assert b"home-dashboard" in server.file(token, "home-dashboard/index.html")[0]  # hidden, not blocked


def test_no_preview_when_the_build_changed_no_page(apps_ws):
    ws, base = apps_ws
    (ws / "README.md").write_text("changed")
    (ws / "tests").mkdir()
    (ws / "tests" / "app.test.js").write_text("test")
    sha = commit(ws, "docs and tests")
    info = PreviewServer(ws.parent).info(run_on(ws, base), {"sha": sha, "passed": True})
    assert not info["available"]
    assert "did not change any UI pages" in info["reason"] and "only_routes" not in info["reason"]


def test_all_pages_when_the_diff_cannot_be_read(apps_ws):
    ws, _ = apps_ws
    (ws / "leave-calendar" / "styles.css").write_text("body{color:red}")
    sha = commit(ws, "build")
    info = PreviewServer(ws.parent).info(run_on(ws, "0" * 40), {"sha": sha, "passed": True})
    assert info["available"] and info["scoped"] is False
    assert info["pages"] == ["home-dashboard/index.html", "index.html", "leave-calendar/index.html"]


def test_only_routes_lists_just_the_routes(angular_ws):
    ws, base = angular_ws
    config = json.loads((ws / ".buildroom" / "preview.json").read_text())
    (ws / ".buildroom" / "preview.json").write_text(json.dumps({**config, "only_routes": True}))
    sha = commit(ws, "only routes")
    info = PreviewServer(ws.parent).info(run_on(ws, base), {"sha": sha, "passed": True})
    assert info["pages"] == ["dashboard"] and info["entry"] == "dashboard" and info["scoped"] is True


def test_built_app_without_only_routes_has_no_preview(angular_ws):
    ws, base = angular_ws
    (ws / "src" / "index.html").write_text("<html>source changed</html>")
    sha = commit(ws, "source change")
    info = PreviewServer(ws.parent).info(run_on(ws, base), {"sha": sha, "passed": True})
    assert not info["available"] and "only_routes" in info["reason"]


def test_not_available_without_passed_checks_or_after_commit_moves(angular_ws):
    ws, sha = angular_ws
    server = PreviewServer(ws.parent)
    assert not server.info({"id": ws.name}, {"sha": sha, "passed": False})["available"]
    assert not server.info({"id": ws.name}, {"sha": "0" * 40, "passed": True})["available"]

    server, _, token = open_preview(ws, sha)
    (ws / "x.txt").write_text("x")
    git(ws, "add", "-A")
    git(ws, "-c", "user.email=t@example.com", "-c", "user.name=t", "commit", "-qm", "next")
    server._links[token].head_checked = 0
    with pytest.raises(PreviewNotFound):
        server.file(token, "index.html")


def test_evidence_urls_are_tied_to_the_run_and_checked_commit(angular_ws):
    ws, sha = angular_ws
    server, _, token = open_preview(ws, sha)
    url = f"http://user:pw@localhost:8080/preview/{token}/dashboard?tab=1#top"
    assert server.evidence_url(url, ws.name, sha) == (
        "preview", "http://localhost:8080/preview/<redacted>/dashboard?tab=1#top")
    assert server.evidence_url("http://127.0.0.1:8123/calculator/", ws.name, sha) == (
        "local", "http://127.0.0.1:8123/calculator/")
    for bad_url, run_id, checked in (
        (url, "br-other", sha),                                       # another run's link
        (url, ws.name, "0" * 40),                                     # not the checked commit
        ("http://localhost:8080/preview/unknown/", ws.name, sha),     # unknown or expired link
        ("https://example.com/app", ws.name, sha),                    # not the preview, not local
        ("file:///C:/app/index.html", ws.name, sha),
    ):
        with pytest.raises(HarnessError):
            server.evidence_url(bad_url, run_id, checked)
