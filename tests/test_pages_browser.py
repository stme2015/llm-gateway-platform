"""Opens the screens in a real Chrome. The AI is fake, and its answer tries to run a script."""

import asyncio
import re
import shutil
import socket
import subprocess
import threading
import time
from pathlib import Path

import httpx
import pytest
import uvicorn

from control_plane import traces as trace_paths
from gateway import main
from shared.redis_client import connect_redis
from shared.settings import settings
from tests import fakes

ATTACK = (
    "<script>document.title='hacked'</script><img src=x onerror=\"document.title='hacked'\">"
)
SHOWN = "&lt;script&gt;document.title='hacked'&lt;/script&gt;&lt;img src=x onerror="
PLACES = (
    "C:/Program Files/Google/Chrome/Application/chrome.exe",
    "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe",
)


def find_chrome():
    names = ("chrome", "google-chrome", "chromium")
    found = [shutil.which(name) for name in names] + [p for p in PLACES if Path(p).exists()]
    return next(filter(None, found), None)


CHROME = find_chrome()


@pytest.fixture
def address(own_database, monkeypatch):
    """A gateway with a real port, because a browser needs one."""
    monkeypatch.setattr(main, "ready_providers", lambda: fakes.ALL)
    monkeypatch.setattr(trace_paths, "ready_providers", lambda: fakes.ALL)
    monkeypatch.setattr(settings, "admin_password", "pw")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(main.app, port=port, log_level="warning"))
    thread = threading.Thread(target=server.run)
    thread.start()
    while not server.started:
        assert thread.is_alive()
        time.sleep(0.05)
    main.app.state.http = fakes.FakeAIs(big=lambda: fakes.answer(ATTACK)).http()
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join()


async def save_traces():
    connection = connect_redis()
    while not await connection.xlen(settings.trace_stream):
        await asyncio.sleep(0.05)
    await fakes.save_traces(connection)
    await connection.delete(settings.trace_stream)
    await connection.aclose()


def open_page(url, folder):
    """Returns the page as it is after its scripts have run."""
    command = [
        CHROME, "--headless=new", "--disable-gpu", "--no-first-run", f"--user-data-dir={folder}",
        "--virtual-time-budget=5000", "--dump-dom", url,
    ]
    return subprocess.run(command, capture_output=True, timeout=60).stdout.decode()


@pytest.mark.skipif(CHROME is None, reason="Chrome is not installed, so nothing was checked")
def test_html_in_texts_is_shown_and_never_runs(address, tmp_path):
    password = {"X-Admin-Password": "pw"}
    with httpx.Client(base_url=address) as site:
        body = {"messages": [{"role": "user", "content": ATTACK}]}
        r = site.post("/api/demo/chat/completions", json=body)
        assert r.json()["choices"][0]["message"]["content"] == ATTACK
        trace = r.headers["x-tomato-trace-id"]
        team = {"name": "<img src=x>", "blocked_topics": [ATTACK]}
        assert site.post("/api/teams", json=team, headers=password).status_code == 200
        r = site.post("/api/prompts/a/versions", json={"text": ATTACK}, headers=password)
        assert r.status_code == 200
    asyncio.run(save_traces())

    # How often the text must be visible. A trace shows it as question and as answer.
    for path, times in (("/traces", 1), (f"/traces/{trace}", 2), ("/teams", 1), ("/prompts", 1)):
        html = open_page(address + path, tmp_path / "chrome")
        assert html.count(SHOWN) >= times, path
        assert "hacked" not in re.search("<title>(.*?)</title>", html)[1], path
        assert "<img" not in html, path
