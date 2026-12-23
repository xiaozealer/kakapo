"""The studio page's Projects view doing real work (docs/design/CONTRACTS.md §8 and §9): following a plan's job, the intents
menus and their sheet, clips of other kinds, licence and rights, a chapter copied to the timeline, and project files. Checks
that the page calls each route with its method, that every string it adds has both languages, and that the Projects part
names no model and no plugin id. Reads index.html only (no browser)."""

import glob
import json
import re
import tomllib
import unittest
from pathlib import Path

from tests.studio_sources import frontend, function
from tests.test_studio_timeline import LIT, TABLE, Region, block, page

ROOT = Path(__file__).resolve().parents[1]


def js_keys(js):
    """Every key the script passes to t() and tn()."""
    keys = [json.loads('"' + k + '"') for k in re.findall(r"(?<![\w.$])t\(" + LIT, js)]
    for m in re.finditer(r"(?<![\w.$])tn\([^,]+, " + LIT + r", " + LIT, js):
        keys += [json.loads('"' + m.group(1) + '"'), json.loads('"' + m.group(2) + '"')]
    return keys


NEW_MARKUP = ["chmore", "chmoremenu", "pjaddbtn", "pjaddimenu", "intentsheet", "licsheet", "savesheet", "plansheet", "pjmoremenu",
              "newprojsheet", "pjfixmenu"]


class FrameworkPage(unittest.TestCase):
    def setUp(self):
        self.src = page()
        self.js = block(self.src)
        self.zh = json.loads(TABLE.search(self.src).group(1))["zh"]

    def test_every_element_the_code_asks_for_by_id_is_on_the_page(self):
        ids = set(re.findall(r'\bid="([^"$]+)"', self.src + frontend()))
        made = {"pjknob", "abknob"}  # drawn by the code itself, later
        asked = set(re.findall(r'\$\("([A-Za-z0-9_-]+)"\)', self.src))
        self.assertEqual(sorted(asked - ids - made), [], "a view that was removed left code behind (Edit Audio's sidebtn2 did)")

    def test_each_route_is_called_with_its_method(self):
        calls = {
            "GET /api/jobs/{id}": r'pjApi\("GET", `/api/jobs/\$\{encodeURIComponent\(id\)\}`\)',
            "POST /api/jobs/{id}/cancel": r'pjApi\("POST", `/api/jobs/\$\{encodeURIComponent\(job\.id\)\}/cancel`\)',
            "GET /api/intents": r'pjApi\("GET", `/api/intents\?project=\$\{encodeURIComponent\(PJ\.id\)\}\$\{clip \? "&clip=" \+ encodeURIComponent\(clip\) : ""\}`\)',
            "POST /api/projects/{id}/intents/{intent}/plan": (r'pjApi\("POST", pjUrl\(`/intents/\$\{encodeURIComponent\(it\.id\)\}/plan`\), '
                                                r'\{\.\.\.\(clip \? \{clip\} : \{\}\), \.\.\.\(track \? \{track\} : \{\}\), '
                                                r'\.\.\.\(INTENT\.provider \? \{model: INTENT\.provider\} : \{\}\), params\}\)'),
            "GET /api/projects/{id}/licence": r'pjApi\("GET", pjUrl\("/licence"\)\)',
            "PATCH /api/projects/{id} policy": r'pjApi\("PATCH", pjUrl\(\), \{policy\}\)',
            "PATCH /api/projects/{id} attest": r'pjApi\("PATCH", pjUrl\(\), \{attest: \[condition\]\}\)',
            "PATCH /api/artifacts/{key}/rights": r'pjApi\("PATCH", artUrl\(key, "/rights"\), \{basis, note: note \|\| ""\}\)',
            "POST /api/projects/{id}/duplicate": r'pjApi\("POST", `/api/projects/\$\{encodeURIComponent\(pid\)\}/duplicate`, \{\}\)',
            "POST /api/projects/open-archive": r'fetch\("/api/projects/open-archive", \{method: "POST", body: fd\}\)',
            "POST /api/books/{book}/chapters/{n}/open": r'abUrl\(ch, "/open"\), \{\}',
            "GET /api/projects/{id}?all=1": r'pjApi\("GET", pjUrl\(pjShown\(\) \? "\?all=1" : ""\)\)',
            "POST /api/own/project": r'"/api/own/project", \{lines: L\.map\(.*?\), mode: MODE === "sample" \? "sample" : "own"\}',
            "POST (the chapter copy)": r'pjApi\("POST", url, body\)',
            "POST /api/projects/{id}/run": r'pjApi\("POST", pjUrl\("/run"\), \{plan:',
        }
        for route, pattern in calls.items():
            self.assertRegex(self.js, pattern, route)
        # the project file is a download: a link to the archive, so a GET, with the takes chosen in the sheet
        save = function(self.js, "pjSaveFile")
        self.assertIn('const query = expected ? "&expected=" + encodeURIComponent(expected) : "";', save)
        self.assertIn('a.href = pjUrl(`/archive?takes=${takes}` + query)', save)
        self.assertIn('$("save-chosen").checked ? "chosen" : "all"', save)
        self.assertIn('value="all" checked', self.src)
        self.assertIn('value="chosen"', self.src)
        self.assertIn('fd.append("file", f)', function(self.js, "pjOpenFile"), "the archive's multipart field is named file")

    def test_jobs_are_followed_not_the_old_progress(self):
        self.assertNotIn("/api/progress", self.js, "a plan's progress comes from its job")
        follow = function(self.js, "pjFollow")
        self.assertIn("await pjLoad()", follow, "the project is read again as steps end")
        self.assertIn('const PJ_DONE = ["done", "failed", "cancelled"];', self.js)
        html = function(self.js, "pjJobHtml") + function(self.js, "pjStepsHtml")
        for part in ("s.plugin.name", "loc(s.reason)", "s.cache_hit", "s.error", "s.stage"):
            self.assertIn(part, html + function(self.js, "pjStepWord"), part)
        self.assertIn("pjFollow(r && r.job,", function(self.js, "pjRunPlan"))
        self.assertIn('$("planstop").onclick = () => pjStopJob();', self.js)
        self.assertIn('id="planstop" hidden data-i18n>Stop</button>', self.src)

    def test_intents_fill_the_menus_and_the_built_in_entries_stay_without_them(self):
        menu = function(self.js, "pjIntentMenu")
        self.assertIn('which === "add" ? x.group === "add" : x.group !== "add"', menu)
        self.assertIn('$("pj-music").hidden = $("pj-clean").hidden = false', menu, "a server without intents keeps the two starters")
        self.assertIn("if (e.status === 404 || e.status === 405) PJ.intents = null;", function(self.js, "pjIntents"))
        items = function(self.js, "pjIntentItems")
        self.assertIn("const why = pjIntentWhy(x, c), off = why && !pjNoModel(x);", items)
        self.assertIn("x.available === false ? loc(x.missing)", function(self.js, "pjIntentWhy"), "an intent not available says why")
        self.assertIn('${off ? "disabled" : ""}', items, "one whose model is not set up stays pressable: it opens Models")
        for kind in ("longtext", "number", "lang", "choice", "voice"):
            self.assertIn(f'p.type === "{kind}"', function(self.js, "intentRender"), kind)
        self.assertIn("showPlan(rows, async () => { await pjRunPlan(r.plan, rows);", function(self.js, "pjIntentPlan"), "the server's plan runs as it is")
        self.assertIn('pjStarter("music")', self.js)

    def test_clips_of_other_kinds(self):
        words = function(self.js, "pjWords")
        self.assertIn('c.kind === "speech"', words)
        self.assertIn('c.kind === "music" || c.kind === "effect"', words)
        self.assertIn('[{op: "speak/1", clip: cid, args: {}}]', function(self.js, "pjSpeak"), "the words are the clip's, saved as typed")
        state = function(self.js, "pjClipState")
        for part in ('c.status === "failed"', "c.error", 'c.status === "pending"', "pjOver(c)"):
            self.assertIn(part, state)
        self.assertIn("checks.overrun_s", self.js)
        self.assertIn(".pj-clip.overrun {", self.src)
        self.assertIn("const tr = pjHeard(c);", function(self.js, "pjTranscript"))
        self.assertIn("const pjHeard = c => { const tr = c.checks && c.checks.transcript; return tr && (!tr.take || tr.take === pjTake(c)) ? tr : null; };",
                      self.js, "a transcript is shown only with the take it heard")
        self.assertIn("pjSeek(", function(self.js, "pjSeg"), "a transcript's segment moves the playhead")
        self.assertIn("lowerText(a.lowering)", function(self.js, "pjOrigin"))

    def test_licence_and_rights(self):
        for p in ("personal", '"commercial-safe"', "hosted"):
            self.assertIn(p + ": [t(", self.js.replace("  ", ""), p)
        render = function(self.js, "licRender")
        for part in ("rep.findings", "loc(x.message)", "x.next", "sum.models", "sum.sources", "rep && rep.note"):
            self.assertIn(part, render, part)
        nxt = function(self.js, "licNext")
        for action in ('"policy"', '"attest"', '"rights"'):
            self.assertIn(f"n.action === {action}", nxt)
        export = function(self.js, "pjExport")
        self.assertIn("e.status === 409", export)
        self.assertIn("openLicence(", export, "a refused export opens the sheet")
        self.assertIn("r.licence_path", export, "the done message names the licence summary file")
        self.assertIn('pjApi("POST", pjUrl("/export"), {format})', export)
        self.assertIn("pjRights(key, PJ_ART_V[key])", self.js, "an imported clip says whose recording it is")

    def test_a_right_click_gives_what_can_be_done_with_a_clip_or_at_a_place_on_a_track(self):
        self.assertIn('<div class="menu" id="pjctx" popover role="menu" aria-label="Actions" data-i18n-aria></div>', self.src)
        self.assertIn('$("pjtl").addEventListener("contextmenu", pjContext);', self.js)
        ctx = function(self.js, "pjContext")
        self.assertIn('if (!inner || e.target.closest(".pj-th, .pj-ruler, input, textarea")) return;', ctx,
                      "a name being typed keeps the system's menu")
        self.assertLess(ctx.index("return;  // a name"), ctx.index("e.preventDefault();"))
        clip = ctx[:ctx.index("const row = ")]
        self.assertIn("pjSelect(c.id);", clip, "the clip clicked is the one selected")
        self.assertIn('((await pjIntents(c.id)) || []).filter(it => it.group !== "add")', clip, "the manual clip actions")
        self.assertIn('return clipContextMenu(CTX)', clip)
        menu = function(self.js, "clipContextMenu")
        self.assertIn('moreTools("tune", t("More clip tools"))', menu)
        self.assertIn('backTo(t("Back to clip"))', menu)
        self.assertIn('pjIntentItems(list, c)', menu)
        self.assertIn('class="destructive" data-do="del">${ic("trash")}${t("Delete Clip")}</button>', menu)
        place = ctx[ctx.index("const row = "):]
        self.assertIn("(e.clientX - inner.getBoundingClientRect().left - PJ_HEAD) / (strip ? AB.pps : PJ.pps)", place, "the time clicked")
        self.assertIn('((await pjIntents()) || []).filter(it => it.group === "add")', place, "the Add menu's tasks")
        self.assertIn('t("At {time}", {time: evClock(at)})', place, "the menu says where")
        self.assertIn('[["", t("Add a File Here…")]]', place)
        self.assertIn("CTX = {strip, at, track: tr ? tr.id : null, kind, x, y, chapter, line,", place)
        self.assertIn("pjClip(c.id) !== c", clip, "a late response cannot reuse a different clip with the same ID")
        self.assertIn("editWithAI()", menu)
        self.assertIn("lineContextMenu(CTX)", place)
        self.assertIn("editWithAI()", function(self.js, "lineContextMenu"))
        self.assertIn('$("lines").addEventListener("contextmenu", lineContext)', self.js)
        self.assertIn('new CustomEvent("studio:edit", {detail})', self.js)
        self.assertIn("openPopAt(menu, x, y);", place)
        at = function(self.js, "pjAddAt")
        self.assertIn("pjIntent(id, {track: at.track && PJ_ADD_KIND[id] === at.kind ? at.track : null, values: {start_s: r1(at.at)}});", at,
                      "on the track clicked when it is one of the task's kind, else on a new one; starting where the click was")
        self.assertIn('const PJ_ADD_KIND = {"add-speech": "dialogue", "add-music": "music", "add-effect": "effects"};', self.js)
        self.assertIn('f.click();', function(self.js, "pjFileAt"))
        self.assertIn('else pjImport(files, d.tid || undefined, at);', self.js)
        self.assertIn('<input type="file" class="vh" id="pjfileat" multiple hidden>', self.src)
        click = self.js[self.js.index('$("pjctx").addEventListener("click"'):self.js.index('$("pjfileat").onchange')]
        self.assertIn("if (!c.clip) return pjAddAt(b.dataset.intent, c); pjSelect(c.clip); return pjIntent(b.dataset.intent);", click,
                      "a task goes through its sheet and plan, as from the toolbar")
        self.assertIn('if (b.dataset.do === "del") return pjDelClip(c.clip);', click)
        self.assertIn("if (e.button !== 0 || (e.ctrlKey && /Mac/.test(navigator.platform)) || !PJ.p) return;", function(self.js, "pjPointer"), "a control-click drags nothing")
        pop = function(self.src[self.src.index("<script>"):], "openPopAt")
        self.assertIn("Math.min(innerWidth - pop.offsetWidth - 8, x)", pop, "kept inside the window")
        self.assertIn("Math.min(innerHeight - pop.offsetHeight - 8, y)", pop)
        for k in ("At {time}", "Add a File Here…", "Actions", "Delete Clip"):
            self.assertTrue(self.zh.get(k, "").strip(), k)

    def test_a_transcribed_clip_shows_its_words_on_the_timeline(self):
        css = self.src[:self.src.index("</style>")]
        view = frontend("features/timeline/controller.ts", "features/timeline/Timeline.vue")
        for part in ("captions: key ? captions(", "pjHeard(c)", 'class="pj-cap" aria-hidden="true"', "c.captions"):
            self.assertIn(part, view)
        head = function(self.js, "pjHead")
        self.assertIn('s.classList.toggle("on", at >= +s.dataset.s && at < +s.dataset.e)', head, "the sentence heard is marked")
        self.assertIn(".pj-cap { position: absolute; left: 0; right: 0; bottom: 3px; height: 15px; pointer-events: none; }", css)
        self.assertIn(".pj-cap span.on {", css)

    def test_a_selected_clip_shows_what_can_be_done_with_it(self):
        insp = function(self.js, "pjInspector")
        self.assertIn("setHtml(box.firstElementChild, pjWords(c) + pjTranscript(c))", insp)
        for manual in ('id="pjc-name"', 'id="pjc-start"', 'id="pjc-gain"', 'pjPositionControl(c)', 't("Takes")'):
            self.assertIn(manual, insp)
        self.assertIn("pjTakeLabel(a, j)", insp)
        label = function(self.js, "pjTakeLabel")
        self.assertIn("pjModelName(a?.plugin)", label)
        self.assertIn("esc(info)", label)
        self.assertNotIn("pjImprove(", self.src)
        self.assertNotIn('id="pjfixbtn"', self.src)
        self.assertIn('id="assistant-context"', self.src)
        self.assertIn('$("pj-actions").onclick = () => pjIntentMenu("clip")', self.src)
        assistant = frontend("features/assistant/Assistant.vue", "features/assistant/protocol.ts")
        self.assertIn('to="#assistant-context"', assistant)
        self.assertIn("assistant-trigger", assistant)
        self.assertIn("/suggestions?", assistant)
        self.assertIn("@choose=", assistant)
        # a click on a clip opens the inspector; a drag does not, nor a phone, nor once it was closed by hand
        self.assertIn("if (!moved) return commit && click();", function(self.js, "pjPointer"))
        show = function(self.js, "pjShowInsp")
        self.assertIn('if (INSP_SHUT || narrow() || document.body.classList.contains("insp")) return;', show)
        self.assertIn('setPanes(!document.body.classList.contains("noside"), true);', show)
        self.assertIn("INSP_SHUT = !on;", function(self.src[self.src.index("<script>"):], "toggleInspector"))
        self.assertIn('new Event("studio:selection")', function(self.js, "pjMarkSel"))

    def test_a_plugins_own_tasks_are_named_where_it_is_added_and_listed(self):
        src = self.src[self.src.index("<script>"):]
        adds = function(src, "plugAdds")
        self.assertIn('t("Adds to the menus: {names}", {names: tj(tasks.map(x => loc(x.title).replace(/…$/, "")))})', adds)
        self.assertIn("const facts = [ops, plugAdds(v.tasks), licLine, here]", function(src, "plugAddRender"), "before it is added")
        self.assertIn("plugAdds(p.tasks)", frontend("features/models/catalog.ts"))
        self.assertTrue(self.zh.get("Adds to the menus: {names}", "").strip())
        # a task's id has its plugin's in it ("publisher.name:task"): the page passes ids on as they are
        self.assertIn("pjUrl(`/intents/${encodeURIComponent(it.id)}/plan`)", function(self.js, "pjIntentPlan"))

    def test_installed_plugin_rows_explain_the_space_their_removal_would_free(self):
        src = self.src[self.src.index("<script>"):]
        self.assertIn("renderPlugins();\n  plugDisk();", function(src, "loadPlugins"), "asked after the list is shown: measuring takes a moment")
        line = function(src, "plugDiskLine")
        self.assertIn('if (!e || x.source !== "installed" || e.bytes < 1e7) return "";', line, "for a plugin you added (one you can remove), when it takes real room")
        self.assertIn('t("Its environment takes {size} on disk; removing it frees {own}.", {size: plugSize(e.bytes), own: plugSize(e.own)})', line)
        self.assertIn('t("Its environment takes {size} on disk and is shared with {names}.", {size: plugSize(e.bytes), names: tj(others)})', line,
                      "plugins with the same lock run in one environment")
        self.assertIn('t("Its environment takes {size}.", {size: plugSize(e.bytes)})', line, "a disk that cannot say what is shared: the size alone")

    def test_new_menu_items_and_sheets(self):
        for part in ('id="pj-licence"', ">Licence and Rights…</button>", ">Save Project File…</button>", ">Duplicate</button>",
                     ">Open Project File…</button>", ">Open a Copy in Timeline</button>", 'id="chmore"', 'id="pjaddbtn"'):
            self.assertIn(part, self.src, part)
        more = self.src[self.src.index('<div class="menu" id="pjmoremenu"'):self.src.index('<div class="menu" id="pjaddmenu"')]
        self.assertLess(more.index('id="pj-licence"'), more.index('id="pj-del"'))
        state = function(self.js, "chCopyState")
        self.assertIn("lines().length > 0 || done > 0", state, "a chapter (a book's or your own) opens itself once it has lines")
        self.assertIn("L.some(l => l.res)", state, "your own chapter is copied, once a line has audio")
        opener = function(self.js, "chOpenCopy")
        self.assertIn("r.skipped", opener)
        self.assertIn('if (own) return toast(mine ? t("Opened in the timeline. Its lines are locked there: change them in Your own chapter.")', opener)
        self.assertIn(': t("Opened in the timeline. Its lines are locked there: change them in the book."), 4000);', opener)
        self.assertIn("own: () => [t(\"Open in Timeline\"), ", self.js, "the menu item is named for what it does")
        self.assertIn("b.lastChild.textContent = label; b.title = tip;", function(self.js, "chMenu"))
        for k in ("Open in Timeline", "This chapter as a project on the timeline: its lines are its Narration track, locked, to lay music and effects under them",
                  "Opened in the timeline. Its lines are locked there: change them in the book.", "This chapter has no lines yet: split it first."):
            self.assertTrue(self.zh.get(k, "").strip(), k)

    def test_your_own_chapter_is_kept_by_the_studio_as_a_chapter(self):
        """Saved, laid out, opened and exported through the chapter routes of the built-in book (books.OWN), as a book's
        chapter is; the sample chapter stays in the browser."""
        from kakapo import books

        self.assertIn(f'const OWN_BOOK = "{books.OWN}";', self.src)
        self.assertIn('MODE === "own" && OWNCH ? OWNCH : null', function(self.src, "abBook"))
        self.assertIn('if (OWNCH) { ownSend(); pref("ownsel", `${OWNCH.chapter.n}:${SEL.own}`); } else saveOwnHere();', function(self.src, "saveOwn"))
        self.assertIn('chapterWriter(OWNCH, "own", ownSaved)', self.src)
        for name in ("abFetch", "chOpenCopy", "bookRun", "bookExport", "exportMp3"):
            self.assertIn("await flushChapter(", function(self.src, name), name)
        exp = function(self.src, "exportMp3")
        self.assertIn('pjApi("POST", abUrl(ch, "/export"), {title, mix})', exp)
        self.assertIn("openLicence(", exp)
        self.assertIn("return [abUrl(ch, \"/open\"), {}, lines().length > 0 || done > 0", function(self.src, "chCopyState"))
        self.assertIn("await restoreOwn();", function(self.src, "init"))
        for k in ("Could not save the chapter: {err}", "Your own chapter is now kept by the studio.",
                  "Opened in the timeline. Its lines are locked there: change them in Your own chapter.",
                  "This track is the chapter's lines; change them in Your own chapter."):
            self.assertTrue(self.zh.get(k, "").strip(), k)

    def test_chapters_of_your_own_are_listed_added_named_and_deleted(self):
        """My Chapters in the Projects list, one row per chapter of your own (the one row of a studio that keeps none),
        New Chapter, the toolbar's name field, and a right click's Rename and Delete Chapter…; a chapter whose lines are
        being made in this page stays on screen."""
        js = self.src
        self.assertIn('<input class="pj-name" id="ownname" hidden', js)
        for part in ('id="ownmenu" popover role="menu"', 'id="own-rename"', 'id="own-del" class="destructive"'):
            self.assertIn(part, js)
        group = frontend("features/library/Library.vue")
        self.assertIn("ownrow: item.kind === 'own'", group)
        self.assertIn(':data-n="ch.n"', group)
        self.assertIn("if (OWNOPEN && OWNCH && MODE !== \"own\") ownOpen(OWNCH.chapter.n);", function(js, "toggleOwn"), "unfolded: its chapter on screen")
        self.assertIn('$("tab-own").style.display = OWNS ? "none" : "";', function(js, "renderSide"), "by style: .sitem sets display")
        self.assertIn("renderSide();", function(js, "showTitle"))
        self.assertIn('$("ownname").placeholder = ownTitle(c)', function(js, "showTitle"), "not named: its first words, greyed")
        for name in ("ownOpen", "ownAdd"):
            f = function(js, name)
            self.assertIn("if (ownBusy()) return toast(", f, name)
            # A failed save or a newer selection must stop the switch.
            save = f.index("OWNCH && !(await ownSend())")
            switch = f.index("await ownLoad(")
            self.assertIn("!current()", f[save:switch], name)
            self.assertIn("return;", f[save:switch], name)
        self.assertIn('pjApi("POST", `/api/books/${OWN_BOOK}/chapters`, {})', function(js, "ownAdd"))
        self.assertIn("showCompose(true)", function(js, "ownAdd"), "a new one opens with its paste box")
        self.assertIn('pjApi("PATCH", `/api/books/${OWN_BOOK}/chapters/${n}`, {title: v})', function(js, "ownRename"))
        d = function(js, "ownDelete")
        self.assertIn("await ask(", d)
        self.assertIn("await ownWriter.pending;", d, "no save of it on its way when it is deleted")
        self.assertIn('const suffix = expected ? "?expected=" + encodeURIComponent(expected) : "";', d)
        self.assertIn('pjApi("DELETE", `/api/books/${OWN_BOOK}/chapters/${n}` + suffix)', d)
        self.assertIn('if (c && (c.title !== j.chapter.title || c.named !== j.chapter.named))', function(js, "ownSaved"), "its first words follow its text")
        self.assertIn('$("projlist").oncontextmenu', js)
        for k in ("A new chapter of your own: paste its text", "New chapter", "Name of the chapter", "Chapter of your own", "Delete Chapter…",
                  "Stop generating first: this chapter's lines are being made in this page.", "Could not make a new chapter: {err}",
                  "Could not rename the chapter: {err}", "Delete the chapter “{name}”?",
                  "Its lines and its Music and Sounds are deleted. Exported files are kept.", "Could not delete the chapter: {err}",
                  "Only chapters of your own are added, renamed or deleted one by one.", "Your own chapter is not a book."):
            self.assertTrue(self.zh.get(k, "").strip(), k)
        server_text = js[js.index("const SERVER_TEXT = new Set(["):]
        server_text = server_text[:server_text.index("]);")]
        for k in ("Only chapters of your own are added, renamed or deleted one by one.", "Your own chapter is not a book."):
            self.assertIn(json.dumps(k), server_text, "the server's sentence is shown in Chinese too")

    def test_a_chapter_s_lines_are_shown_locked_in_the_projects_view(self):
        """Its Narration track (store.LOCKED): seen and heard, never moved, trimmed, deleted or added to; the strip never
        shows it."""
        row = frontend("features/timeline/Timeline.vue")
        for part in ('v-if="r.locked" class="pj-lock"', ':readonly="!!r.locked"', ':tabindex="r.locked ? -1 : 0"'):
            self.assertIn(part, row)
        self.assertEqual(row.count('v-if="!r.locked" class="pj-edge'), 2)
        self.assertIn('if (pjLocked(pjTrackOf(c))) return click();', function(self.js, "pjPointer"), "a click selects, a drag does nothing")
        self.assertIn('!row.classList.contains("locked")', function(self.js, "pjPointer"), "no clip is dragged onto it")
        self.assertIn("if (pjLocked(tr)) {", function(self.js, "pjInspector"), "a read-only inspector")
        self.assertIn("if (pjLocked(tr)) toast(ts(tr.locked)); else pjDelClip(PJ.sel);", function(self.js, "pjKey"))
        ctx = function(self.js, "pjContext")
        self.assertIn('menu.innerHTML = `<div class="mhead">${ic("lock")} ${esc(ts(pjTrackOf(c).locked))}</div>`', ctx)
        self.assertIn("const tr = pjLocked(tr0) ? null : tr0;", ctx)
        self.assertIn("abMixReady()", function(self.js, "abPj"))
        self.assertIn("&& !pjAll()", function(self.js, "abMixReady"), "the strip is not handed the project as the Projects view read it")
        for k in ("Locked", "Its line has no audio yet: make it in the book.", "This track is the chapter's lines; change them in the book."):
            self.assertTrue(self.zh.get(k, "").strip(), k)
        server_text = self.src.split("const SERVER_TEXT = new Set([", 1)[1].split("]);", 1)[0]
        self.assertIn(json.dumps("This track is the chapter's lines; change them in the book."), server_text)

    def test_a_speech_clip_opens_the_chapter_s_word_editor_and_its_edits_run_as_a_plan(self):
        imp = function(self.js, "pjTranscript")
        self.assertIn('id="pjeditwords"', imp)
        self.assertIn("pjEditWords(", imp)
        self.assertIn('<dialog id="clipedit"', self.src)
        opener = function(self.src, "pjEditWords")
        self.assertIn('$("clipedit").appendChild', opener, "the same editor as a chapter line, moved into a sheet")
        self.assertIn("Transcribe the clip first", opener)
        apply = function(self.src, "edApplyClip")
        for part in ('op: "edit_speech/1"', "edits:", "text: ED.words", "showPlan([step], pjRunPlan)"):
            self.assertIn(part, apply, part)
        self.assertIn("edApplyClip()", function(self.src, "edApply"), "Apply on a clip shows the plan, not the chapter's own run")
        self.assertIn("pjTake(", function(self.src, "edCur"), "the take in use, numbered as the inspector numbers it")

    def test_the_licence_sheet_is_also_the_hugging_face_step(self):
        sheet = self.src[self.src.index('<dialog id="pluglicsheet"'):]
        sheet = sheet[:sheet.index("</dialog>")]
        for part in ('id="plhf"', 'id="plhfopen"', 'id="plhfagain"', "Open Hugging Face", "Check Again"):
            self.assertIn(part, sheet, part)
        show = function(self.src, "plugLicence")
        for part in ("L.hf", "loc(L.hf)", "L.hf.url", '$("pldownload").disabled = !!L.hf', "L.problem"):
            self.assertIn(part, show, part)
        go = function(self.src, "plugGo")
        self.assertIn("w.gated && !w.present", go, "a gated download opens the sheet first")
        self.assertIn("if (PLUGLIC.then) plugSetup(PLUGLIC.plugin);", function(self.src, "plugLicenceGo"), "then Download")
        self.assertIn('$("plhfagain").onclick', self.src)

    def test_the_studio_asks_for_no_licence_acceptance(self):
        """As in other local model tools (ComfyUI asks for none), a licence is shown, never accepted here; the only
        agreement is a gated repo's own, on Hugging Face."""
        self.assertNotRegex(self.src, r"must_accept|/accept`|plugAccept|placcept|Read and Accept|Accept and Download")
        sheet = self.src[self.src.index('<dialog id="pluglicsheet"'):]
        sheet = sheet[:sheet.index("</dialog>")]
        self.assertIn('id="pldownload"', sheet)
        self.assertNotIn(">Accept<", sheet)
        show = function(self.src, "plugLicence")
        self.assertIn('$("pldownload").hidden = !then;', show, "only a gated download's sheet has a button")
        self.assertIn("#pluglicsheet [hidden] { display: none; }", self.src, ".btn and .banner set display: hidden needs its own rule")
        self.assertIn('$("plsub").textContent = L.weights || "";', show, "no 'setting it up means you accept'")

    def test_a_right_click_on_a_chapter_kept_in_the_browser_offers_the_timeline_copy(self):
        ctx = function(self.src, "pjContext")
        self.assertIn("kept = strip && !abBook()", ctx)
        self.assertIn('data-do="copy"', ctx)
        self.assertIn("chCopyState()", ctx, "disabled with the reason until a line has audio")
        self.assertIn('if (b.dataset.do === "copy") return chOpenCopy();', self.src)
        self.assertIn("start_s: r1(at.at)", function(self.src, "pjAddAt"), "a click's time, to a tenth of a second")

    def test_every_new_string_has_both_languages(self):
        keys = js_keys(self.js)
        self.assertGreater(len(keys), 200)
        self.assertEqual(sorted({k for k in keys if not str(self.zh.get(k, "")).strip()}), [], "keys with no Chinese")
        region = Region(NEW_MARKUP)
        region.feed(self.src[:self.src.index("<script>")])
        self.assertEqual(region.found, set(NEW_MARKUP))
        self.assertEqual([x for x, marked in region.texts if not marked], [], "static text without data-i18n")
        self.assertEqual([x for x in region.attrs if not x[3]], [], "titles, labels or placeholders without their data-i18n flag")

    def test_the_projects_part_names_no_model_and_no_plugin_id(self):
        names, ids = set(), set()
        for f in glob.glob(str(ROOT / "src/kakapo/plugins/*/plugin.toml")) + glob.glob(str(ROOT / "tests/plugins/*/plugin.toml")):
            with open(f, "rb") as fh:
                p = tomllib.load(fh)["plugin"]
            names.add(p["name"])
            ids.add(p["id"])
        names |= {"VoxCPM", "Drama 3", "Breeze", "IndexTTS", "Whisper", "Demucs", "Qwen"}
        found = [n for n in names | ids if re.search(r"(?<![\w.-])" + re.escape(n) + r"(?![\w-])", self.js, re.I)]
        self.assertEqual(found, [], "models or plugin ids named in the Projects part")
        # a plugin id is publisher.name; the direction's mood.* and voice.refs fields are not plugin ids
        plugin_like = [s for s in re.findall(LIT, self.js)
                       if re.fullmatch(r"[a-z][a-z0-9-]*\.[a-z][a-z0-9.-]*", s) and not s.startswith("mood.") and s != "voice.refs"]
        self.assertEqual(plugin_like, [], "string literals shaped like a plugin id")


if __name__ == "__main__":
    unittest.main()
