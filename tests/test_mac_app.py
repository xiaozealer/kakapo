"""scripts/make_app.sh: Kakapo.app, the studio in its own window (scripts/mac/Kakapo.swift).

Only on a Mac with the Xcode command-line tools; the window itself is checked by hand. What is tested here: the app
builds, its bundle names the install folder, the microphone and the icon, and its own --self-test passes (links,
download names, the port and folder settings, when the studio counts as stopped)."""
import json
import os
import plistlib
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

from kakapo.studio.page import read_page

ROOT = Path(__file__).resolve().parent.parent
MAC = sys.platform == "darwin" and shutil.which("osacompile") is not None


def have_swiftc() -> bool:
    if not MAC or subprocess.run(["xcode-select", "-p"], capture_output=True).returncode:
        return False
    return subprocess.run(["xcrun", "--find", "swiftc"], capture_output=True).returncode == 0


def can_compile_icon() -> bool:
    """This Mac's Xcode compiles an Icon Composer document (actool of Xcode 26 or later): the app then gets the glass icon."""
    if not have_swiftc() or subprocess.run(["xcrun", "--find", "actool"], capture_output=True).returncode:
        return False
    with tempfile.TemporaryDirectory() as out:
        subprocess.run(["xcrun", "actool", str(ROOT / "scripts/mac/Kakapo.icon"), "--compile", out, "--app-icon", "Kakapo", "--platform", "macosx",
                        "--minimum-deployment-target", "12.0", "--output-partial-info-plist", os.path.join(out, "partial.plist")], capture_output=True)
        return all(os.path.exists(os.path.join(out, f)) for f in ("Assets.car", "Kakapo.icns"))


@unittest.skipUnless(MAC, "the Mac app is made on a Mac")
class MakeAppTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.home = self.tmp / "Voice & Studio"  # a folder name that needs care in a plist and in AppleScript
        (self.home / "scripts").mkdir(parents=True)
        shutil.copy(ROOT / "scripts/launch.sh", self.home / "scripts/launch.sh")
        shutil.copy(ROOT / "pyproject.toml", self.home / "pyproject.toml")
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def make(self, **env):
        app = self.tmp / "out" / "Kakapo.app"
        r = subprocess.run(["bash", str(ROOT / "scripts/make_app.sh"), str(self.home), str(app)],
                           capture_output=True, text=True, timeout=600, env={**os.environ, **env})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("made ", r.stdout)
        terms = app / "Contents/Resources/Licenses"
        for name in ("LICENSE", "NOTICE", "sdk/LICENSE", "docs/LICENSING-SCOPE.md"):
            self.assertEqual((terms / name).read_bytes(), (ROOT / name).read_bytes())
        self.assertEqual((terms / "web-licenses.txt").read_bytes(), (ROOT / "src/kakapo/studio/web/licenses.txt").read_bytes())
        return app

    @unittest.skipUnless(have_swiftc(), "needs the Xcode command-line tools (swiftc)")
    def test_the_app_is_a_window_on_the_studio(self):
        app = self.make()
        info = plistlib.loads((app / "Contents/Info.plist").read_bytes())
        self.assertEqual(info["CFBundleDisplayName"], "Kakapo")
        self.assertEqual(info["CFBundleExecutable"], "Kakapo")
        self.assertIn("AGPL-3.0-only", info["NSHumanReadableCopyright"])
        self.assertEqual(info["CFBundleIdentifier"], "dev.kakapo.studio")
        self.assertEqual(Path(info["KakapoHome"]).resolve(), self.home.resolve())
        service, = info["NSServices"]
        self.assertEqual(service["NSMenuItem"]["default"], "Edit with Kakapo…")
        self.assertEqual(service["NSMessage"], "editWithKakapo")
        self.assertEqual(service["NSPortName"], info["CFBundleExecutable"])
        self.assertEqual(set(service["NSSendTypes"]), {"public.file-url", "NSFilenamesPboardType"})
        self.assertEqual(set(service["NSSendFileTypes"]), {"public.audio", "public.video", "public.movie"})
        self.assertEqual(info["CFBundleDocumentTypes"][0]["LSItemContentTypes"], service["NSSendFileTypes"])
        self.assertEqual(info["CFBundleDocumentTypes"][0]["LSHandlerRank"], "Alternate")
        self.assertIn("NSMicrophoneUsageDescription", info)  # recording a voice in the page
        # its languages: macOS then runs it in the system's language (or the one set for it in System Settings)
        self.assertEqual(info["CFBundleLocalizations"], ["en", "zh-Hans"])
        for lang in ("en", "zh-Hans"):
            self.assertTrue((app / f"Contents/Resources/{lang}.lproj").is_dir(), lang)
        version = next(line.split('"')[1] for line in (ROOT / "pyproject.toml").read_text().splitlines() if line.startswith("version"))
        self.assertEqual(info["CFBundleShortVersionString"], version)
        self.assertGreater((app / "Contents/Resources/Kakapo.icns").stat().st_size, 10_000)
        # the Liquid Glass icon, where this Xcode can compile it: in Assets.car, found by its name (macOS renders the glass)
        glass = (app / "Contents/Resources/Assets.car").exists()
        self.assertEqual(glass, can_compile_icon())
        self.assertEqual(info.get("CFBundleIconName"), "Kakapo" if glass else None)
        self.assertEqual(info["CFBundleIconFile"], "Kakapo")  # the same picture as .icns, for macOS before 26
        r = subprocess.run([str(app / "Contents/MacOS/Kakapo"), "--self-test"], capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(r.stdout.strip(), "ok")
        self.assertEqual(subprocess.run(["codesign", "--verify", str(app)], capture_output=True).returncode, 0)
        # built against the current SDK, not only for macOS 12: otherwise macOS runs it as an old app, and WebKit leaves
        # out the popover API (the Models panel then sat open in a corner of the window)
        build = subprocess.run(["otool", "-l", str(app / "Contents/MacOS/Kakapo")], capture_output=True, text=True).stdout
        build = build[build.index("LC_BUILD_VERSION"):].split()
        minos, sdk = build[build.index("minos") + 1], build[build.index("sdk") + 1]
        self.assertEqual(minos, "12.0")
        self.assertGreaterEqual(int(sdk.split(".")[0]), 14, f"sdk {sdk}")
        # making it again replaces it in place
        self.assertEqual(self.make(), app)
        self.assertFalse((app / "Contents/Resources/Scripts").exists())

    @unittest.skipUnless(have_swiftc(), "needs the Xcode command-line tools (swiftc)")
    def test_without_the_icon_compiler_the_app_draws_its_own_icon(self):
        app = self.make(KAKAPO_FLAT_ICON="1")  # as with the command-line tools alone, or an Xcode before 26
        info = plistlib.loads((app / "Contents/Info.plist").read_bytes())
        self.assertFalse((app / "Contents/Resources/Assets.car").exists())
        self.assertNotIn("CFBundleIconName", info)
        self.assertGreater((app / "Contents/Resources/Kakapo.icns").stat().st_size, 10_000)

    def test_without_swiftc_it_makes_the_browser_app(self):
        app = self.make(KAKAPO_APPLET="1")
        self.assertTrue((app / "Contents/Resources/Scripts/main.scpt").exists())
        info = plistlib.loads((app / "Contents/Info.plist").read_bytes())
        self.assertNotIn("NSServices", info)
        self.assertEqual(info["CFBundleIdentifier"], "dev.kakapo.studio")


class AppSourceTest(unittest.TestCase):
    """Anywhere: the app keeps to launch.sh's port and address, and its test hook stays out of the real build."""

    def test_the_app_talks_to_the_studio_like_launch_sh(self):
        swift = (ROOT / "scripts/mac/Kakapo.swift").read_text()
        launch = (ROOT / "scripts/launch.sh").read_text()
        self.assertIn('PORT="${KAKAPO_PORT:-8770}"', launch)
        self.assertIn("var port = 8770", swift)
        self.assertIn('http://127.0.0.1:\\(port)/api/info', swift)
        self.assertIn("KAKAPO_NO_BROWSER", swift)  # launch.sh must not also open a browser tab
        make = (ROOT / "scripts/make_app.sh").read_text()
        self.assertNotIn("APPTEST", make)

    def test_the_icon_is_an_icon_composer_document_of_glass_layers(self):
        # scripts/mac/Kakapo.icon: flat layers only; macOS adds the glass, the highlights and the shadows itself
        icon = ROOT / "scripts/mac/Kakapo.icon"
        doc = json.loads((icon / "icon.json").read_text())
        self.assertIn("macOS", doc["supported-platforms"]["squares"])
        self.assertIn("linear-gradient", doc["fill"])  # the tile's own colour, behind every layer
        layers = [layer for g in doc["groups"] for layer in g["layers"]]
        self.assertEqual({layer["name"] for layer in layers if not layer["glass"]}, {"wave", "eye"})  # flat marks on the glass
        # The flat icon (web page, Linux, the app without Xcode) draws the same bird.
        web = ET.parse(ROOT / "src/kakapo/studio/icon.svg").getroot().find("{*}g")
        shapes = [el for layer in layers for el in ET.parse(icon / "Assets" / layer["image-name"]).getroot().find("{*}g")]
        self.assertCountEqual([(el.tag, tuple(el.attrib.items())) for el in shapes], [(el.tag, tuple(el.attrib.items())) for el in web])
        for g in doc["groups"]:  # glass that floats: it lets what is behind through, bends it, and casts a shadow
            self.assertTrue(g["specular"] and g["translucency"]["enabled"])
            self.assertGreater(g["refractivity-strength"], 0)
            self.assertEqual(g["shadow"]["kind"], "layer-color")
        # The iPhone app has the same layers.
        phone = ROOT / "ios/Kakapo/AppIcon.icon"
        self.assertEqual(json.loads((phone / "icon.json").read_text())["groups"], doc["groups"])
        for layer in layers:
            self.assertEqual((phone / "Assets" / layer["image-name"]).read_bytes(), (icon / "Assets" / layer["image-name"]).read_bytes())
        self.assertLessEqual(len(doc["groups"]), 4)  # Icon Composer's limit
        self.assertCountEqual([p.name for p in (icon / "Assets").iterdir()], [layer["image-name"] for layer in layers])  # no layer file left over
        for layer in layers:
            svg = ET.parse(icon / "Assets" / layer["image-name"]).getroot()
            self.assertEqual(svg.get("viewBox"), "0 0 1024 1024", layer["image-name"])
            self.assertNotIn("filter", (icon / "Assets" / layer["image-name"]).read_text())  # no baked blur or shadow
        self.assertIn("Kakapo.icon", (ROOT / "scripts/make_app.sh").read_text())

    def test_native_icons_and_readme_banners(self):
        # docs/media/icon.png and icon-dark.png: the glass icon as Apple's tool renders it (scripts/mac/export_icon.sh)
        for name in ("icon.png", "icon-dark.png"):
            data = (ROOT / "docs/media" / name).read_bytes()
            self.assertEqual(data[:8], b"\x89PNG\r\n\x1a\n", name)
            width, height, depth, colour = struct.unpack(">IIBB", data[16:26])
            self.assertEqual((width, height, depth, colour), (512, 512, 8, 6), name)  # square, with clear corners (RGBA)
        for readme, lang in (("README.md", "en"), ("README_zh-CN.md", "zh")):
            banner = f"docs/media/readme/banner-{lang}.svg"
            self.assertIn(f"({banner})", (ROOT / readme).read_text())
            name = ET.parse(ROOT / banner).find(".//*[@id='project-name']")
            self.assertIsNotNone(name)
            self.assertEqual(name.text, "Kakapo")
        self.assertIn("Kakapo.icon", (ROOT / "scripts/mac/export_icon.sh").read_text())

    def test_the_page_and_the_app_agree_on_the_window(self):
        # the page's top bars are the window's title bar: the page says it has them, asks for drags and zooms; the app
        # answers each, and without "bars" (an older page) keeps the window's own title bar
        swift = (ROOT / "scripts/mac/Kakapo.swift").read_text()
        page = read_page()
        for what in ("bars", "drag", "zoom"):
            self.assertIn(f'APPHOST.postMessage({{do: "{what}"}})', page)
            self.assertIn(f'case "{what}":', swift)
        self.assertIn('name: "app"', swift)
        self.assertIn("messageHandlers?.app", page)
        for cls in ("macapp", "glass", "fullscreen"):
            self.assertIn(f"'{cls}'", swift)
            self.assertIn(f"html.macapp{'' if cls == 'macapp' else '.' + cls} ", page)
        for var in ("--app-bar", "--app-lights"):
            self.assertIn(f"setProperty('{var}'", swift)
            self.assertIn(f"var({var}", page)
        self.assertIn("if !pageHasBars { setBars(unified: false) }", swift)

    def test_the_app_sees_a_restarted_studio(self):
        # the studio says when it started; the app loads the page again when that changes (a restart can be faster than
        # the app's checks, and the page may be a newer one)
        swift = (ROOT / "scripts/mac/Kakapo.swift").read_text()
        server = (ROOT / "src/kakapo/studio/server.py").read_text()
        self.assertIn('"started": STARTED', server)
        self.assertIn('["started"] as? Double', swift)
        self.assertIn("studioRestarted(shown: self.shownStarted, now: self.studio.started)", swift)

    def test_a_link_that_is_a_button_looks_like_one(self):
        page = read_page()
        self.assertIn("a.btn, a.ib { text-decoration: none; } a.btn { color: inherit; }", page)
        # Script hides stale downloads. Check the rendered link's class and
        # escaping independently of the name used for the current URL.
        self.assertRegex(page, r'<a class="btn" href="\$\{esc\([^)]+\)\}" download>[^<]*Download MP3')

    def test_the_app_sets_the_pages_language(self):
        # the system's language, or the one chosen in the app's Settings: written where the page keeps its own choice,
        # before the page starts; the page's own language switch is hidden in the app
        swift = (ROOT / "scripts/mac/Kakapo.swift").read_text()
        page = read_page()
        self.assertIn("localStorage.setItem('studio.lang'", swift)
        self.assertIn('localStorage.getItem("studio." + k)', page)
        self.assertIn('let LANG = pref("lang")', page)
        self.assertIn("setLang('", swift)
        self.assertRegex(page, r"function setLang\(")
        self.assertIn("html.macapp .langrow { display: none; }", page)
        languages = json.loads(re.search(r'<script type="application/json" id="i18n">(.*?)</script>', page, re.S).group(1))["languages"]
        self.assertEqual(sorted(languages), ["en", "zh"])  # the two the app offers

    def test_the_menu_bar_names_things_the_page_has(self):
        swift = (ROOT / "scripts/mac/Kakapo.swift").read_text()
        page = read_page()
        pressed = re.findall(r'press\("([\w-]+)"\)', swift)
        self.assertGreaterEqual(len(pressed), 9)
        for i in pressed:
            self.assertIn(f'id="{i}"', page, i)
        for fn in ("openSetup", "toggleSidebar", "toggleInspector", "stopAll", "split", "openSheet"):
            self.assertIn(f"{fn}(", swift)
            self.assertRegex(page, rf"function {fn}\(", fn)
        self.assertIn('<dialog id="keys"', page)

    def test_lines_play_at_their_export_level_from_decoded_files(self):
        # playback levelling was taken out on 2026-12-02: an audio element routed through Web Audio
        # (MediaElementAudioSourceNode) cut the start of every line in the Mac app, and the player's volume could only
        # turn lines down. Lines now play as decoded files (AudioBufferSourceNode, as the Projects timeline plays its
        # clips) on its audio clock, at the export's level (gain_db + level_db), turned up no further than its peak ceiling.
        page = read_page()
        for gone in ("createMediaElementSource", "/api/levels", "p.volume =", 'id="m-level"', '<audio id="player">'):
            self.assertNotIn(gone, page)
        player = page[page.index("class LinePlayer extends EventTarget {"):page.index("const PLAYER = new LinePlayer();")]
        self.assertIn("const ctx = pjCtx(), src = ctx.createBufferSource(), amp = ctx.createGain(), g = 10 ** ((+this.gainDb || 0) / 20);", player)
        self.assertIn("amp.gain.value = g > 1 && buf.peak ? Math.min(g, Math.max(1, PEAK_MAX / buf.peak)) : g;", player)
        self.assertIn("const PEAK_MAX = 10 ** (-3 / 20);", page)
        self.assertIn("return (+lay.level_db || 0) + (x ? +x.gain_db || 0 : 0);", page)
        self.assertIn("const x = path ? (L[i] && L[i].path === path ? L[i] : L.find(y => y.path === path)) : null;", page,
                      "a line's level is its file's: a layout from before another line was made still has it")
        self.assertIn("while (LINE_BUF.size > 12)", page, "a chapter is never held whole")

    def test_play_all_decodes_the_next_line_and_starts_it_on_the_audio_clock(self):
        # the Mac app's audio element took about half a second to open a file; a decoded file starts on the sample asked.
        # The next line is decoded while this one plays, and starts where the pause ends on the audio clock, whatever
        # selecting and drawing it takes (measured in the throwaway studio: 0.45 s and 0.70 s, as the layout's pauses)
        page = read_page()
        body = page[page.index("async function playAll()"):page.index("async function exportMp3()")]
        self.assertIn("if (made[i + 1] && made[i + 1].url) lineBuffer(made[i + 1].url);  // the next line is decoded while this one plays", body)
        self.assertIn("due = p.endsAt + (nx.voice === lines()[i].voice ? INFO.gap_same : INFO.gap_change);", body)
        self.assertLess(body.index("await wait(Math.max(0, (due - pjCtx().currentTime) * 1000 - 150));"), body.index("} finally {"))
        self.assertLess(body.index('select(i, false, "playhead"); followRow(i);'), body.index("await playUrl(r.url, i, i === from ? cue : undefined, {when: due, db, pan});"))
        self.assertNotIn("performance.now()", body)
        player = page[page.index("class LinePlayer extends EventTarget {"):page.index("const PLAYER = new LinePlayer();")]
        self.assertIn("const at = Math.max(ctx.currentTime + 0.02, +when || 0);", player)
        self.assertIn("get endsAt() { return this.t0 + this.duration; }", player)
        self.assertIn("if (u) lineBuffer(u);", player, "a file is decoded as soon as it is the player's")

    def test_play_all_starts_at_the_selected_line(self):
        page = read_page()
        body = page[page.index("async function playAll()"):page.index("async function exportMp3()")]
        # the last line selected: from the top, unless the timeline's playhead was put inside it
        self.assertIn("AB.cue && (AB.cue.i === SEL[MODE] || abClipSel()) ? AB.cue.i", body)
        self.assertIn("SEL[MODE] > 0 && SEL[MODE] < L.length - 1 ? SEL[MODE] : 0;", body)
        self.assertIn("for (let k = from, n; k < L.length && PLAYALL; k += n) {", body)  # generating ahead (one, then batches)
        self.assertIn("for (let i = from; i < L.length && PLAYALL; i++) {", body)  # playing
        self.assertNotIn("= 0; i < L.length && PLAYALL", body)

    def test_the_words_of_a_line_sit_tight_in_their_brackets(self):
        # the box is as wide as its words (it had a least width of 12 characters: "(痛苦，沉重      )")
        page = read_page()
        rule = next(line for line in page.splitlines() if line.startswith(".ln .wds input {"))
        self.assertIn("field-sizing: content; min-width: 2ch;", rule)
        self.assertIn('oninput="fitWords(this)"', page)  # where field-sizing is not known, by the box's `size`
        self.assertRegex(page, r"function fitWords\(")

    def test_direction_in_words_has_no_second_mood_and_no_paragraph(self):
        # VoxCPM2 and Drama 3 are told how a line is said in words: Mixed with (IndexTTS mixes two moods itself) is not
        # shown or sent for them, and the Words box explains itself in a tooltip
        page = read_page()
        self.assertIn('const canMix = l => fact("mix") && hasMood(l) && !l.delivery_id;', page)  # a fact of the model's manifest
        self.assertIn('${fact("mix") ? `<span>${t("Mixed with")}</span>', page)
        self.assertIn("mood2: mixed(l) ? l.mood2 : null", page)
        box = page[page.index("function wordsBox(l, i) {"):page.index("const soundLabel = ")]
        self.assertIn('t("Starts with")', box)
        self.assertIn('title="${t("A sound before the line, such as a sigh or a laugh")}"', box)
        self.assertNotIn("Given to", page)
        self.assertIn('if (!modelNote("style_text")) return head;', box)  # Drama 3's manifest has no note for its words

    def test_the_picture_of_an_empty_list_is_the_only_large_icon(self):
        # `.empty .i` also enlarged the icons in the buttons under it (the microphone of Record a Voice…)
        page = read_page()
        self.assertIn(".empty > .i {", page)
        self.assertNotIn(".empty .i {", page)


if __name__ == "__main__":
    unittest.main()
