"""The studio page's Projects view (a timeline of tracks and clips): the sidebar section, the view, the calls it makes to
the projects API of docs/design/CONTRACTS.md §5 with the right methods, the plan panel, and that every string it adds goes
through the translation table. Reads the assembled page only (no browser)."""

import json
import re
import unittest
from html.parser import HTMLParser

from kakapo.studio.page import read_page
from tests.studio_sources import frontend, function

TABLE = re.compile(r'<script type="application/json" id="i18n">(.*?)</script>', re.S)
LIT = r'"((?:[^"\\\n]|\\.)*)"'
WORDS = re.compile(r"[A-Za-z]{2,}")


def page():
    return read_page()


def block(src):
    """The script of the Projects view, between its two marker comments."""
    a, b = src.index("// ---- Projects:"), src.index("// ---- end of Projects")
    return src[a:b]


class Region(HTMLParser):
    """The markup inside the elements with the given ids: its text and its attributes, with what they are marked with."""

    VOID = {"input", "br", "hr", "img", "meta", "link", "use", "source", "path", "circle", "rect"}

    def __init__(self, ids):
        super().__init__(convert_charrefs=True)
        self.ids, self.depth, self.stack, self.texts, self.attrs, self.found = set(ids), 0, [], [], [], set()

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        inside = self.depth > 0 or a.get("id") in self.ids
        if a.get("id") in self.ids:
            self.found.add(a["id"])
        if inside:
            for attr, flag in (("title", "data-i18n-title"), ("aria-label", "data-i18n-aria"), ("placeholder", "data-i18n-placeholder")):
                if WORDS.search(a.get(attr) or ""):
                    self.attrs.append((a.get("id") or tag, attr, a[attr], flag in a))
        if tag in self.VOID:
            return
        self.stack.append((tag, inside, "data-i18n" in a or "data-i18n-html" in a))
        if inside:
            self.depth += 1

    def handle_endtag(self, tag):
        while self.stack:
            t, inside, _ = self.stack.pop()
            if inside:
                self.depth -= 1
            if t == tag:
                break

    def handle_data(self, data):
        if self.depth and WORDS.search(data) and self.stack and self.stack[-1][0] not in ("style", "script"):
            self.texts.append((data.strip(), self.stack[-1][2]))


NEW_MARKUP = ["projsec", "projview", "newprojsheet", "plansheet", "pjfixmenu", "pjexmenu", "pjmoremenu", "pjaddmenu"]


class ProjectsView(unittest.TestCase):
    def setUp(self):
        self.src = page()
        self.js = block(self.src)
        self.zh = json.loads(TABLE.search(self.src).group(1))["zh"]

    def test_the_sidebar_has_one_projects_list_under_exports(self):
        """Exports first, then Projects: books, My Chapters and the projects on their own in one list, the one changed
        last first, with one + (New Project…, Open a Book…, New Chapter). There is no Books or Chapter section."""
        m = re.search(r'<div id="projsec">(.*?)\n    </div>', self.src, re.S)
        self.assertTrue(m, "the Projects section, always shown: books need no projects API")
        self.assertIn('<h2 data-i18n>Projects</h2>', m.group(1))
        for part in ('id="projlist"', 'id="projaddbtn"', 'id="tab-sample"', 'id="tab-own"'):
            self.assertIn(part, m.group(1))
        self.assertLess(self.src.index('id="tab-exports"'), self.src.index('id="projsec"'), "Exports on top")
        self.assertNotIn('<h2 data-i18n>Books</h2>', self.src)
        self.assertNotIn('<h2 data-i18n>Chapter</h2>', self.src)
        for gone in ('id="booklist"', 'id="bookaddbtn"', 'id="ownaddbtn"', 'id="ownlist"', 'id="tab-editaudio"'):
            self.assertNotIn(gone, self.src)
        for part in ('id="newmenu" popover role="menu"', 'id="new-proj"', 'id="new-book"', 'id="new-own"'):
            self.assertIn(part, self.src)
        def function(name):  # (the sidebar is not in the Projects block)
            k = self.src.index(f"function {name}(")
            return self.src[k:self.src.index("\n}\n", k) + 3]

        side = frontend("api/editor.ts")
        for part in ("updated: +b.updated", "updated: OWN_T", "updated: Date.parse(p.updated) / 1000",
                     "[...books, ...projects, ...own].sort((a, b) => b.updated - a.updated)"):
            self.assertIn(part, side)
        self.assertRegex(self.src, r"e\.status === 404[^\n]*PJ\.list = null;[^\n]*return renderSide\(\);", "no projects API: books and chapters only")
        menu = self.src[self.src.index('$("projaddbtn").onclick'):]
        self.assertIn('$("new-proj").hidden = PJ.list == null; $("new-own").hidden = !OWNS;', menu[:400])
        self.assertIn(".menu button[hidden] { display: none; }", self.src, "(.menu button sets display)")

    def test_the_project_view_is_switched_like_exports(self):
        for part in ('<section id="projview"', 'id="pjtl"', 'id="pjplay"', 'id="pjfiles"', 'id="pjzin"', 'id="pjzout"', 'id="pjexport"',
                     'id="pj-actions"', '<video id="pjvideo" muted'):
            self.assertIn(part, self.src)
        self.assertIn("body.projmode #main, body.projmode #exportsview { display: none !important; }", self.src)
        self.assertIn("body.projmode #projview { display: grid; }", self.src)
        for name in ("setMode", "openExports"):
            body = function(self.src, name)
            self.assertIn("beginNavigation();", body, name)
            self.assertIn("pjLeave();", body, "leaving the project view when another view opens")
        self.assertIn("exLeave();", function(self.src, "setMode"))
        self.assertIn('if (document.body.classList.contains("projmode")) return pjInspector();', self.src, "the inspector shows the selected clip")

    def test_each_route_is_called_with_its_method(self):
        calls = {
            "GET /api/projects": r'pjApi\("GET", "/api/projects"\)',
            "POST /api/projects": r'pjApi\("POST", "/api/projects", \{name',
            "GET /api/projects/{id}": r'pjApi\("GET", pjUrl\(pjShown\(\) \? "\?all=1" : ""\)\)',
            "PATCH /api/projects/{id}": r'pjSend\("PATCH", "", \{name',
            "DELETE /api/projects/{id}": r'pjApi\("DELETE", `/api/projects/\$\{encodeURIComponent\(pid\)\}` \+ query\)',
            "POST /api/projects/{id}/tracks": r'pjSend\("POST", "/tracks", \{name',
            "PATCH /api/projects/{id}/tracks/{tid}": r'pjSend\("PATCH", "/tracks/" \+',
            "DELETE /api/projects/{id}/tracks/{tid}": r'pjSend\("DELETE", "/tracks/" \+',
            "POST /api/projects/{id}/import": r'destination = pjUrl\("/import"\);[\s\S]*?fetch\(destination, \{method: "POST", body: fd\}\)',
            "PATCH /api/projects/{id}/clips/{cid}": r'pjSend\("PATCH", "/clips/" \+',
            "DELETE /api/projects/{id}/clips/{cid}": r'pjSend\("DELETE", "/clips/" \+',
            "POST /api/projects/{id}/export": r'pjApi\("POST", pjUrl\("/export"\), \{format\}\)',
            "POST /api/projects/{id}/run": r'pjApi\("POST", pjUrl\("/run"\), \{plan:',
            "GET /api/artifacts/{key}": r'pjApi\("GET", artUrl\(key\)\)',
            "GET /api/artifacts/{key}/audio": r'fetch\(artUrl\(key, "/audio"\)\)',
            "GET /api/artifacts/{key}/peaks": r'pjApi\("GET", artUrl\(key, "/peaks\?n=\d+"\)\)',
            "GET /api/capabilities": r'pjApi\("GET", "/api/capabilities"\)',
        }
        for route, pattern in calls.items():
            self.assertRegex(self.js, pattern, route)
        self.assertIn('const pjUrl = (rest = "") => `/api/projects/${encodeURIComponent(PJ.id)}${rest}`;', self.js)
        self.assertIn('const artUrl = (key, rest = "") => `/api/artifacts/${encodeURIComponent(key)}${rest}`;', self.js)
        self.assertIn('async function pjSend(method, path, body) {', self.js)
        self.assertIn("r = await pjApi(method, pjUrl(path), body);", self.js)
        self.assertIn('fd.append("file", f)', self.js, "the import's multipart field is named file")

    def test_a_project_in_the_sidebar_has_a_right_click_menu(self):
        """Rename, Duplicate and Delete Project… on a project's row, as a chapter of your own has; ⌘⌫ deletes, after asking."""
        for part in ('id="pjsidemenu" popover role="menu" aria-label="Project"', 'id="pjs-rename"', 'id="pjs-dup"', 'id="pjs-del" class="destructive"'):
            self.assertIn(part, self.src)
        self.assertIn('const p = e.target.closest("[data-pid]");\n  if (p) { e.preventDefault(); $("pjsidemenu").dataset.pid = p.dataset.pid;', self.src)
        self.assertIn('$("pjs-del").onclick = () => pjDelete(pjSidePid());', self.src)
        self.assertIn('$("pjs-dup").onclick = () => pjDuplicate(pjSidePid());', self.src)
        self.assertIn('(e.key === "Delete" || (e.key === "Backspace" && e.metaKey))', self.src)
        # WebKit (Kakapo.app) does not focus a clicked button: the row pressed last is remembered instead
        self.assertIn('PJ_SIDE = r ? sideOf(r) : null; }, true);', self.src)
        self.assertIn("it = row ? sideOf(row) : PJ_SIDE", self.src)
        self.assertIn(":data-bid=", frontend("features/library/Library.vue"))
        # a book's row: Chapters…, Delete Book… (the Chapters sheet's Delete Book… asks the same)
        for part in ('id="bksidemenu" popover role="menu" aria-label="Book"', 'id="bks-del" class="destructive"',
                     '$("bks-del").onclick = () => { $("bksidemenu").hidePopover(); bookDelete($("bksidemenu").dataset.bid); };',
                     '$("bk-del").onclick = () => bookDelete(BOOK.id);', "if (it.pid) pjDelete(it.pid); else bookDelete(it.bid);"):
            self.assertIn(part, self.src, part)
        # macOS opens a right-click menu as the button goes down; WebKit's release outside it would close it at once
        opener = self.src[self.src.index("function openPopAt("):]
        opener = opener[:opener.index("\n}\n")]
        self.assertIn('if (PTR_DOWN) addEventListener("pointerup", () => requestAnimationFrame(() => { if (!pop.matches(":popover-open")) show(); })', opener)
        self.assertIn("async function pjDelete(pid = PJ.id, expected) {", self.src)
        self.assertIn('const query = expected ? "?expected=" + encodeURIComponent(expected) : "";', self.src)
        self.assertIn('if (!await ask(t("Delete the project “{name}”?"', self.src, "a project is deleted only after asking")
        self.assertIn("if (PJ.id === pid) { PJ.id = null; PJ.p = null; PJ.sel = null; setMode(MODE); }", self.src, "another open project stays open")
        self.assertRegex(self.js, r'fd\.append\("track", track\)')
        self.assertRegex(self.js, r'fd\.append\("start_s", ')

    def test_clips_are_moved_trimmed_and_levelled_with_the_contracts_fields(self):
        for part in ("{start_s: r3(st.start), trim: {start_s: r3(st.trim), end_s: end0}}", "{trim: {start_s: r3(tr0), end_s: r3(tr0 + st.dur)}}",
                     "{start_s: r3(st.start), ...(st.track !== c.track ? {track: st.track} : {})}", 'pjEditAudio("clip-gain", {gain_db: db}, c)', "{chosen: ${j}}"):
            self.assertIn(part, self.js)
        for part in ("mute: !r.mute", "solo: !r.solo", "gain_db:"):
            self.assertIn(part, frontend("features/timeline/Timeline.vue"))

    def test_the_plan_panel(self):
        self.assertIn("function showPlan(steps, onRun, redo) {", self.js)
        self.assertIn('<dialog id="plansheet"', self.src)
        self.assertIn('id="plango" data-i18n>Run</button>', self.src)
        self.assertIn('id="plancancel" data-i18n>Cancel</button>', self.src)
        self.assertIn('pjStarter("music")', self.js)
        self.assertIn('pjStarter("clean")', self.js)
        self.assertIn("showPlan([step], pjRunPlan);", self.js)

    def test_the_lowering_is_told_in_a_sentence(self):
        self.assertIn("function lowerText(lw) {", self.js)
        for part in ('t("followed {list}"', 't("approximated {list}"', 't("left out {list}"', 't("The model {what}."'):
            self.assertIn(part, self.js)

    def test_no_new_string_is_left_untranslated(self):
        keys = [json.loads('"' + k + '"') for k in re.findall(r"(?<![\w.$])t\(" + LIT, self.js)]
        for m in re.finditer(r"(?<![\w.$])tn\([^,]+, " + LIT + r", " + LIT, self.js):
            keys += [json.loads('"' + m.group(1) + '"'), json.loads('"' + m.group(2) + '"')]
        self.assertGreater(len(keys), 80)
        self.assertEqual([k for k in keys if not str(self.zh.get(k, "")).strip()], [], "keys of the Projects view with no Chinese")
        # text written straight into the markup the script builds: between two tags, outside ${…}, must be no words
        bare = []
        for tpl in re.findall(r"`((?:[^`\\]|\\.)*)`", self.js, re.S):
            flat = re.sub(r"\$\{(?:[^{}]|\{(?:[^{}]|\{[^{}]*\})*\})*\}", "", tpl)
            bare += [s.strip() for s in re.findall(r">([^<>]*)<", flat) if WORDS.search(s)]
        self.assertEqual(bare, [], "words in the view's markup that do not go through t()")
        region = Region(NEW_MARKUP)
        region.feed(self.src[:self.src.index("<script>")])
        self.assertEqual(region.found, set(NEW_MARKUP))
        self.assertEqual([x for x, marked in region.texts if not marked], [], "static text without data-i18n")
        self.assertEqual([x for x in region.attrs if not x[3]], [], "titles, labels or placeholders without their data-i18n flag")


if __name__ == "__main__":
    unittest.main()
