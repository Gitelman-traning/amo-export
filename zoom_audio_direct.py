"""One-shot recovery through Zoom's Audio only download. No player scraping or video fallback."""
from pathlib import Path
import os
import re
import tempfile
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright


def on_zoom(url):
    target = urlsplit(url)
    return (target.scheme == "https" and target.port in (None, 443) and not target.username
            and re.fullmatch(r"(?:[a-z0-9-]+\.)*zoom\.(?:us|com)", target.hostname or ""))


def control(page, pattern):
    for role in ("button", "menuitem", "link"):
        for item in page.get_by_role(role, name=re.compile(pattern, re.I)).all():
            if item.is_visible():
                return item


def choose_audio(page):
    from playwright.sync_api import expect
    prefix = r"^(?:download (?:all|recording(?:s)?)|download\s*\(\d+\)|скачать все|загрузить все)"
    bulk = control(page, prefix)
    if not bulk:
        more = control(page, r"^more(?: actions| options)?$")
        if more:
            more.click(timeout=5000)
            page.wait_for_timeout(1000)
        bulk = control(page, prefix)
    if not bulk:
        raise ValueError("menu unavailable")
    bulk.click(timeout=6000)
    dialog = page.get_by_role("dialog").filter(has_text=re.compile("select files to download", re.I))
    dialog.wait_for(state="visible", timeout=15000)
    rows = dialog.get_by_role("treeitem")
    rows.first.wait_for(timeout=8000)
    leaves = []
    for index in range(rows.count()):
        item = rows.nth(index)
        if item.get_by_role("checkbox").count() == 1:
            leaves.append(item)
    targets = [leaf for leaf in leaves if re.search(r"\baudio only\b", leaf.inner_text(), re.I)]
    if len(targets) != 1:
        raise ValueError("ambiguous audio")
    for leaf in leaves:
        box = leaf.get_by_role("checkbox")
        wanted = leaf is targets[0]
        if box.is_checked() != wanted:
            box.press("Space", timeout=4500)
            if wanted:
                expect(box).to_be_checked(timeout=3000)
            else:
                expect(box).not_to_be_checked(timeout=3000)
    if sum(int(item.get_by_role("checkbox").is_checked()) for item in leaves) != 1:
        raise ValueError("selection failed")
    if not targets[0].get_by_role("checkbox").is_checked():
        raise ValueError("audio not selected")
    selected = dialog.get_by_role("button", name=re.compile(r"^download\s*(?:\(\s*1\s*\))?$", re.I))
    expect(selected).to_be_enabled(timeout=6000)
    return selected


def download(url, code, preview=False):
    if not on_zoom(url) or not urlsplit(url).path.startswith("/rec/share/"):
        raise ValueError("wrong host")
    with sync_playwright() as pw:
        allowed = {"HOME", "PATH", "LANG", "TMPDIR", "TZ", "XDG_RUNTIME_DIR", "SYSTEMROOT", "USERPROFILE", "TEMP", "TMP"}
        browser = pw.chromium.launch(channel="chrome", headless=True,
                                     env={k: v for k, v in os.environ.items() if k.upper() in allowed})
        ctx = browser.new_context(locale="en-US", timezone_id="Europe/Moscow", accept_downloads=not preview)
        page = ctx.new_page()
        page.set_default_timeout(15000)
        page.route("**/*", lambda route: route.abort() if route.request.resource_type in ("media", "image") else route.continue_())
        page.goto(url, wait_until="domcontentloaded", timeout=45000)
        page.wait_for_timeout(3500)
        if not on_zoom(page.url):
            raise ValueError("unexpected redirect")
        field = page.locator("input[type=password]:visible,input#passcode:visible,input#password:visible")
        if field.count() == 1:
            field.fill(str(code))
            field.press("Enter")
            page.wait_for_timeout(6000)
        page.locator("video").first.wait_for(state="attached", timeout=18000)
        if not on_zoom(page.url):
            raise ValueError("unexpected host")
        page.wait_for_timeout(1800)
        action = choose_audio(page)
        if preview:
            return True
        with page.expect_download(timeout=45000) as result:
            action.click()
        file = result.value
        if not file.suggested_filename.lower().endswith(".m4a"):
            raise ValueError("not audio")
        with tempfile.NamedTemporaryFile(delete=False, suffix=".m4a") as f:
            name = f.name
        try:
            file.save_as(name)
            with open(name, "rb") as f:
                if f.read(8)[4:] != b"ftyp" or os.path.getsize(name) < 1024:
                    raise ValueError("invalid audio")
            return name
        except BaseException:
            Path(name).unlink(missing_ok=True)
            raise
