"""On Windows: the studio that runs in WSL2, opened in Edge. Kakapo.ps1 starts this as its browser."""
import json
import os
import sys
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

sys.stdout.reconfigure(encoding="utf-8")
OUT = Path(os.environ["OUT"])
url = next(a.split("=", 1)[1] for a in sys.argv if a.startswith("--app="))
print("opened with", sys.argv[1:])
expect.set_options(timeout=30000)

with sync_playwright() as p:
    browser = p.chromium.launch(channel="msedge")
    print("Edge", browser.version)
    for lang, fits, server, use, skip in (("en", "Should fit", "Depends on server", "Download and use", "Not now"),
                                          ("zh", "应该放得下", "取决于服务", "下载并使用", "暂不")):
        context = browser.new_context(viewport={"width": 1320, "height": 860})
        context.add_init_script(f"localStorage.setItem('studio.lang', '{lang}')")
        page = context.new_page()
        posts = []
        page.on("request", lambda r: posts.append(r.url) if r.method == "POST" and "/setup" in r.url else None)
        page.goto(url)
        dialog = page.locator("dialog.narrator-setup")
        expect(dialog).to_be_visible()
        expect(dialog).to_contain_text("Stand-in GPU")
        rows = page.request.get(url + "api/narrators").json()
        (OUT / "narrators.json").write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
        expect(dialog.get_by_role("radio")).to_have_count(len(rows["options"]))
        vox = dialog.locator('[data-narrator="openbmb.voxcpm2"]')
        expect(vox.locator(".fit")).to_have_text(fits)
        expect(dialog.locator('[data-narrator="fishaudio.drama3"] .fit')).to_have_text(server)
        dialog.get_by_role("radio", name="VoxCPM2").check()
        go = dialog.get_by_role("button", name=use)
        expect(go).to_be_disabled()
        dialog.get_by_role("checkbox").check()
        expect(go).to_be_enabled()
        page.screenshot(path=str(OUT / f"chooser-{lang}.jpg"), type="jpeg", quality=45)
        dialog.get_by_role("button", name=skip).click()
        expect(dialog).to_have_count(0)
        page.reload(wait_until="networkidle")
        expect(dialog).to_have_count(0)
        assert not posts, posts
        print("ok   ", lang)
        context.close()
    browser.close()
