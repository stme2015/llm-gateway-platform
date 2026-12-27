import re

import pytest

from control_plane.pages import MENU, WEB


@pytest.mark.parametrize("address, title", MENU)
def test_every_page_has_the_menu_and_the_safety_header(gateway, address, title):
    r = gateway.get(address)
    assert r.status_code == 200
    assert f"<h1>{title}</h1>" in r.text
    assert f'<a href="{address}" aria-current="page">{title}</a>' in r.text
    assert r.text.count("aria-current") == 1
    for link, _ in MENU:
        assert f'<a href="{link}"' in r.text
    policy = r.headers["content-security-policy"]
    assert "script-src 'self';" in policy
    assert "unsafe" not in policy


@pytest.mark.parametrize("address", [link for link, _ in MENU])
def test_every_file_of_a_page_exists(gateway, address):
    files = re.findall(r'(?:src|href)="(/static/[^"]+)"', gateway.get(address).text)
    assert len(files) == 3
    for file in files:
        r = gateway.get(file)
        assert r.status_code == 200
        assert r.headers["content-type"].startswith(
            "text/css" if ".css" in file else "text/javascript"
        )


def test_a_trace_has_its_own_page(gateway):
    r = gateway.get("/traces/some-id")
    assert "/static/trace.js" in r.text
    assert "content-security-policy" in r.headers


def test_no_script_turns_text_into_html():
    for file in WEB.glob("*.js"):
        text = file.read_text(encoding="utf-8")
        for danger in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval("):
            assert danger not in text, file.name


def test_pages_have_no_inline_scripts_or_styles():
    # The safety header blocks them, so they would silently do nothing.
    for file in WEB.glob("*.html"):
        text = file.read_text(encoding="utf-8")
        assert not re.search(r"<script(?! src)|<style|\sstyle=|\son\w+=", text), file.name
