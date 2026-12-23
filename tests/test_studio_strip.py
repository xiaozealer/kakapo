"""The studio page's timeline strip under a chapter's lines (studio/chapter_strip.py): its header and remembered state, the
narration drawn from the layout route (a line without audio dashed), selection between clips and lines both ways, the
playhead, the chapter's own Music and Sounds tracks drawn and edited with the Projects view's own functions, the export
choosing the mixed route only when there is something to mix, and both languages. Reads index.html (and runs two of its
functions in node when node is installed; no browser)."""

import json
import re
import shutil
import subprocess
import unittest

from tests.studio_sources import frontend
from tests.test_studio_page_framework import function, js_keys
from tests.test_studio_timeline import TABLE, WORDS, Region, page

NEW_MARKUP = ["abstrip", "abaddmenu"]


def strip_block(src):
    a = src.index("// ---- the chapter's timeline strip")
    return src[a:src.index("// ---- end of the chapter's timeline strip", a) + len("// ---- ")]


class StripPage(unittest.TestCase):
    def setUp(self):
        self.src = page()
        self.js = strip_block(self.src)
        self.zh = json.loads(TABLE.search(self.src).group(1))["zh"]
        self.css = self.src[:self.src.index("</style>")]

    def test_it_sits_under_the_lines_and_the_inspector_and_opens_from_its_header(self):
        self.assertLess(self.src.index("</main>"), self.src.index('<section id="abstrip"'))
        self.assertIn("#abstrip { --pj-head: 208px; grid-column: 2 / 4; grid-row: 2;", self.css, "under both the lines and the inspector")
        self.assertIn("body { grid-template-rows: minmax(0, 1fr) auto; } #sidebar { grid-row: 1 / 3; }", self.css)
        self.assertIn("body.exportsmode #abstrip, body.projmode #abstrip, #abstrip.none { display: none; }", self.css)
        head = re.search(r'<button class="disc" id="abbtn"[^>]*>', self.src).group(0)
        for part in ('aria-expanded="false"', 'aria-controls="abbody"', "data-i18n"):
            self.assertIn(part, head)
        self.assertIn('<svg class="i"><use href="#i-chev"/></svg>Timeline</button>', self.src)
        self.assertIn('<div class="pj-tl" id="abbody" aria-label="The chapter in time" hidden', self.src, "closed: only the header row")
        self.assertIn('<div class="tools" id="abtools" hidden>', self.src)
        for b in ("abadd", "abzout", "abzin", "abfit"):
            self.assertIn(f'id="{b}"', self.src)
        self.assertIn('<symbol id="i-fit"', self.src)

    def test_whether_it_is_open_is_remembered(self):
        toggle = function(self.js, "abToggle")
        self.assertIn('pref("strip", open ? "1" : "0")', toggle)
        self.assertIn('AB.open = pref("strip") === "1";', self.src)
        render = function(self.js, "abRender")
        self.assertIn('$("abbtn").setAttribute("aria-expanded", AB.open); box.hidden = !AB.open; $("abtools").hidden = !AB.open;', render)
        self.assertIn('$("abbtn").onclick = () => abToggle();', self.js)
        self.assertIn("if (!AB.open || PJ.drag) return;", render, "closed, nothing more is drawn")

    def test_the_layout_comes_from_the_server_each_time_the_lines_change(self):
        load = function(self.js, "abLoad")
        self.assertIn("const a = abAsk(), sig = a.sig;", load)
        self.assertIn("const r = await abFetch(a);", load)
        fetch = function(self.js, "abFetch")
        self.assertLess(fetch.index("await flushChapter(a.ch)"), fetch.index('pjApi("GET", abUrl(a.ch, "/timeline"))'))
        self.assertIn('pjApi("POST", "/api/own/timeline", {lines: a.sent})', fetch, "Your own chapter: the lines kept in the browser")
        self.assertIn("res: l.res && l.res.path ? {path: l.res.path} : null", function(self.js, "abAsk"))
        self.assertIn("AB.timer = setTimeout(() => AB.open || abBook() ? abLoad(force) : lineLevels(), force ? 30 : 700);", function(self.js, "abChanged"),
                      "the chapter's backing must remain in sync when the panel is collapsed")
        self.assertIn("abMixReady()", function(self.js, "abHasAudio"))
        self.assertNotIn("AB.open", function(self.js, "abMixReady"))
        levels = function(self.src, "lineLevels")
        self.assertIn("if (AB.lay && AB.sig === a.sig) return Promise.resolve(LV.last = AB.lay);", levels, "the strip's layout when it has these lines")
        self.assertIn("then(r => r || LV.last)", levels, "late: the last layout's levels")
        self.assertIn("const abUrl = (ch, rest = \"\") => `/api/books/${encodeURIComponent(ch.book.id)}/chapters/${ch.chapter.n}${rest}`;", self.js)
        for name in ("render", "editText"):
            self.assertIn("linesChanged();", function(self.src, name))
        self.assertIn("abChanged();", function(self.src, "linesChanged"))
        self.assertIn("abChanged(true);", function(self.src, "bookSaved"), "and once the chapter is saved")
        self.assertIn("if (key !== AB.key) {", function(self.js, "abChanged"), "another chapter: drawn afresh at once")

    def test_one_renderer_the_projects_rows_and_ruler(self):
        render = function(self.js, "abRender")
        self.assertIn("studioUI.views.timeline(box, true)", render)
        self.assertIn("studioUI.views.timeline(box, false)", function(self.src, "pjTimeline"))
        controller = frontend("features/timeline/controller.ts")
        self.assertIn("pjScale(box, base, chapter ? AB.zoom : PJ.zoom)", controller)
        self.assertIn("ruler(", controller)
        for name in ("pjZoomOf", "pjDropZone", "pjOnResize", "pjHeadAt"):  # the rest of a timeline, shared by both
            self.assertEqual(self.src.count(f"{name}($("), 2, name)
        self.assertIn("clipView(c, !!t.locked, pps, clipNumbers.get(c.id))", controller)
        self.assertIn("if (!pjShown()) return abPj() ? abRender() : undefined;", function(self.src, "pjRender"),
                      "every change to the chapter's Music and Sounds redraws the strip")
        self.assertIn('return pjPointer(e);', function(self.js, "abPointer"), "clips moved and trimmed as on the Projects timeline")
        self.assertIn("if (row && row.dataset.tid && row.dataset.tid !== st.track && !row.classList.contains(\"locked\"))", function(self.src, "pjPointer"),
                      "a clip is never dragged onto the narration")
        self.assertIn('pjDelClip(PJ.sel)', function(self.js, "abKey"))
        self.assertIn("if (abClipSel()) return pjInspector();", function(self.src, "renderInspector"), "the clip's inspector: level, takes, rights")
        self.assertIn("const at = await pjSchedule(from, gen);", function(self.src, "pjPlay"))
        sync = function(self.js, "abMusicSync")
        self.assertIn("pjSchedule(t, gen, abNow)", sync, "the music heard under the narration as the Projects view plays it, from where the narration is when it starts")
        self.assertIn("Object.assign(AB.mus, {t0: abNow(at), at})", sync)
        self.assertIn("Math.abs(m.t0 + ctx.currentTime - m.at - t) < 0.05)) return;", sync, "one clock: started again only after a wait")
        self.assertIn("if (clock) from = clock(at);", function(self.src, "pjSchedule"))

    def test_a_line_without_audio_is_a_dashed_clip(self):
        view = frontend("features/timeline/Timeline.vue", "features/timeline/controller.ts")
        for part in ("est: line.estimated", "color(lines()[i]?.voice || x.voice)", "left: x.start_s * pps",
                     "width: Math.max(4, x.dur_s * pps)", "{{ line.words }}"):
            self.assertIn(part, view)
        self.assertRegex(self.css, r"\.pj-clip\.ab-ln\.est \{[^}]*dashed")
        self.assertIn('${AB.lay && AB.lay.estimated ? "≈" : ""}', function(self.js, "abTime"))

    def test_selection_goes_both_ways(self):
        self.assertIn("abLineSelected(); markSelected(); renderInspector();", function(self.src, "select"))
        sel = function(self.js, "abLineSelected")
        self.assertIn('el.classList.toggle("on", on); el.setAttribute("aria-pressed", on); el.tabIndex = on ? 0 : -1;', sel)
        self.assertIn("box.scrollLeft = Math.max(0, x - 40)", sel, "the strip scrolls to the selected line's clip")
        ptr = function(self.js, "abPointer")
        self.assertIn("select(+ln.dataset.line, true)", ptr, "a clip selects its line and scrolls it into view")
        key = function(self.js, "abKey")
        self.assertIn('e.key === "ArrowLeft" || e.key === "ArrowRight"', key)
        self.assertIn('if (t.closest?.("#abstrip") && abKey(e)) return;', self.src)

    def test_the_playhead_follows_playback_and_the_ruler_plays_from_where_it_is_put(self):
        self.assertIn("markSources(); abPlayState();", function(self.src, "markPlaying"))
        now = function(self.js, "abNow")
        self.assertIn("pos = at == null ? PLAYER.position : PLAYER.positionAt(at);", now, "the line player's time on the audio clock")
        self.assertIn("return Math.max(0, Math.min(x.start_s + pos, nx ? nx.start_s : x.start_s + x.dur_s));", now)
        self.assertNotIn("endAt", self.js, "no time of its own kept between lines")
        self.assertIn("AB.t = abNow(); abHead(true);", function(self.js, "abTick"))
        self.assertIn('pjHeadAt($("abbody"), "abhead", "abknob", AB.t * AB.pps, follow && AB.open)', function(self.js, "abHead"), "as the Projects view's")
        head = function(self.src[self.src.index("<script>"):], "pjHeadAt")
        self.assertIn('h.style.left = PJ_HEAD + x + "px"', head)
        self.assertIn("box.scrollLeft = Math.max(0, x - 24)", head)
        ptr = function(self.js, "abPointer")  # the ruler or an empty lane: the playhead follows the pointer while it is held
        self.assertIn("const was = abLive(); if (was) { if (PLAYALL) stopPlayAll(); else PLAYER.pause(); }", ptr)
        self.assertIn("pjScrub(e, inner,", ptr)
        scrub = function(self.src, "pjScrub")
        self.assertIn("inner.setPointerCapture(e.pointerId)", scrub)
        self.assertIn('inner.addEventListener("pointermove", mv)', scrub)
        self.assertIn('inner.addEventListener("pointercancel", up)', scrub)
        self.assertIn("if (released && was) return abPlayAt(AB.t);", ptr, "playing goes on from where it was let go")
        self.assertIn("const {i, at} = abLineAt(AB.t);", ptr)
        self.assertIn("AB.cue = {i, at};", ptr, "otherwise Play All starts there")
        self.assertIn('select(i, true, ln && released && !dragged ? "selection" : "playhead")', ptr)
        self.assertIn("AB.t = Math.min(abTotal(), time); abHead();", ptr, "a click seeks within the waveform")
        line_at = function(self.js, "abLineAt")
        self.assertIn("if (x.estimated || at <= 0.05) return {i, at: 0};", line_at, "a line not made yet starts at its start")
        self.assertIn("if (at >= x.dur_s - 0.05) return i + 1 < n ? {i: i + 1, at: 0} : {i, at: 0};", line_at, "the pause after a line: the next")
        at = function(self.js, "abPlayAt")
        self.assertIn("if (i === lines().length - 1) play(i, at); else { AB.cue = {i, at}; playAll(); }", at)
        self.assertIn("if (at != null) p.currentTime = at;", function(self.src, "playUrl"))
        self.assertIn("const cue = abCueOf(from);", self.src)
        self.assertIn("await playUrl(r.url, i, i === from ? cue : undefined, {when: due, db, pan});", self.src, "only the first line starts part-way")
        self.assertIn("for (let k = 0; PLAYALL_LOOP && k < 100; k++)", at, "a running Play All ends before it starts again")
        play_all = self.src[self.src.index("async function playAll()"):self.src.index("async function exportMp3()")]
        self.assertIn("PLAYALL_LOOP++;", play_all)
        self.assertIn("PLAYALL_LOOP--; markPlaying(); }", play_all)

    def test_music_and_sounds_are_added_to_the_chapters_own_project(self):
        ensure = function(self.js, "abEnsure")
        self.assertIn('pjApi("POST", abUrl(ch, "/extras"), {music: abKindName("music"), sounds: abKindName("effects")})', ensure)
        self.assertIn('pjApi("POST", pjUrl("/tracks"), {name: abKindName(kind), kind, layout: "anchored"})', ensure)
        self.assertIn("await pjImport(files, tid, start ?? (x ? x.start_s : 0));", function(self.js, "abImport"), "placed at the selected line")
        menu = function(self.js, "abAddMenu")
        self.assertIn("const mine = await abAdds();", menu)
        adds = function(self.js, "abAdds")
        self.assertIn('const mine = list.filter(x => x.group === "add" && (AB_ADD.includes(x.id) || (x.plugin && AB_MAKES[(x.ops || []).at(-1)])));', adds,
                      "the studio's music and sound tasks, and a plugin's Add task that makes music or a sound")
        self.assertIn("mine.forEach(x => { if (x.plugin) AB_KIND[x.id] = AB_MAKES[x.ops.at(-1)]; });", adds, "on the Music or the Sounds track, as the studio's own")
        self.assertIn('const AB_MAKES = {"music/1": "music", "sfx/1": "effects"};', self.js, "never speech: the narration is the chapter's own lines")
        self.assertIn("pjIntentItems(mine, null)", menu, "a task with no model is shown disabled, with its sentence")
        self.assertIn('const AB_ADD = ["add-music", "add-effect"];', self.js)
        add = function(self.js, "abIntent")
        self.assertIn("const track = (at && at.track) || await abEnsure(AB_KIND[id]); if (!track) return;", add,
                      "on the chapter's own track, not a new one")
        guard = add.index("if (ch !== abBook() || !abPj()) return;")
        self.assertLess(add.index("await pjIntents();"), guard)
        self.assertLess(guard, add.index("pjIntent(id, {track, values: {start_s: at ? at.at : x ? r3(x.start_s) : 0}});"),
                        "open the intent at the selected line only if its chapter is still visible")
        self.assertIn('const AB_KIND = {"add-music": "music", "add-effect": "effects"};', self.js)
        self.assertEqual(self.js.count("AB_KIND[x.id] ="), 1, "only abAdds adds to it")
        self.assertIn("...(track ? {track} : {}), ...(INTENT.provider ? {model: INTENT.provider} : {}), params}", function(self.src, "pjIntentPlan"))
        self.assertIn('$("abadd").hidden = !abBook() || PJ.list == null;', function(self.js, "abRender"), "not for Your own chapter")

    def test_a_chapter_explicitly_selects_its_mix_on_one_export_route(self):
        ex = function(self.src, "bookExport")
        self.assertIn('const r = await pjApi("POST", `/api/books/${ch.book.id}/chapters/${ch.chapter.n}/export`, {mix});', ex)
        self.assertRegex(ex, r'if \(mix === "current"\) \{\s*ch\.export_url = r\.url;\s*ch\.progress = [^;]*export_revision: r\.mix_revision')
        self.assertIn("await chapterMixChoice(ch)", ex)
        self.assertNotIn("AB.monitor", function(self.src, "chapterMixChoice"), "playback never sets the export mode")
        self.assertNotIn("/timeline/export", self.src)
        self.assertIn("else if (e.status === 409 && e.body && e.body.report && abPj()) openLicence({detail: e.body.detail, report: e.body.report});", ex,
                      "a track that may not be used: the licence sheet, as a project's export")
        self.assertIn("api(`/api/books/${e.book}/chapters/${e.chapter}/export`, {})", function(self.src, "exAgain"), "Export Again: the same route")

    def test_music_and_sounds_stay_with_the_lines_they_were_placed_under(self):
        follow = function(self.js, "abFollow")
        self.assertIn('pjApi("POST", abUrl(ch, "/extras/follow"), {starts})', follow)
        self.assertIn("const starts = Object.fromEntries(Object.values(pjClips()).map(c => [c.id, pjStart(c)]));", follow,
                      "the page says where it has each clip; the server how many are somewhere else")
        self.assertIn("abLines().map(x => [x.start_s, x.text]), Object.values(pjClips()).map(c => [c.id, pjStart(c)])", follow,
                      "asked again when a line or a clip is somewhere else")
        self.assertIn("if (sig === AB.fsig) return;", follow, "and only then")
        self.assertIn("await pjLoad();", follow, "the clips are read again where they are now")
        self.assertIn('tn(r.moved, "1 clip moved with its line", "{n} clips moved with their lines")', follow)
        render = function(self.js, "abRender")
        self.assertLess(render.index("if (!AB.open || PJ.drag) return;"), render.index("abFollow();"), "not while a clip is being dragged")
        for k in ("1 clip moved with its line", "{n} clips moved with their lines"):
            self.assertIn(k, self.zh)

    def test_a_books_chapter_adds_tracks_as_the_projects_view_does(self):
        control = frontend("features/timeline/controller.ts")
        self.assertIn("tracks = !chapter || (!!abBook() && PJ.list != null)", control)
        self.assertIn("openPop(document.getElementById('pjaddmenu')", control)
        self.assertNotIn('id="abtrackmenu"', self.src, "no second menu that could drift from it")
        menu = self.src[self.src.index('<div class="menu" id="pjaddmenu"'):]
        menu = menu[:menu.index("</div>")]
        self.assertEqual(re.findall(r'data-kind="(\w+)"', menu), ["dialogue", "music", "effects"], "Speech, Music, Effects")
        self.assertIn("(pjShown() ? pjAddTrack : abAddTrack)(b.dataset.kind)", self.src, "on the strip, the chapter's project")
        add = function(self.js, "abAddTrack")
        self.assertIn("pid = await abEnsure(null);", add)
        self.assertIn("if (pid && pid === PJ.id && ch === abBook() && abChapterShown()) await pjAddTrack(kind, abKindName(kind));", add,
                      "the Projects view's own, once the chapter's project is made; named as the strip's tracks")
        self.assertIn('const abKindName = k => k === "effects" ? t("Sounds") : pjKind(k);', self.js)
        self.assertIn('await pjSend("POST", "/tracks", {name: n ? `${name} ${n + 1}` : name, kind, layout: "anchored"});',
                      function(self.src[self.src.index("<script>"):], "pjAddTrack"), "Music 2, Sounds 2, …")
        ctx = function(self.src[self.src.index("<script>"):], "pjContext")
        self.assertIn('speech ? [["dialogue", t("Add a File Here…")]]', ctx, "a right click on a Speech track puts a file on it")
        for k in ("Add Track", "Add a Speech Track", "Add a Music Track", "Add an Effects Track", "Add a track", "Add a File Here…", "Speech"):
            self.assertTrue(self.zh.get(k, "").strip(), k)

    def test_tracks_are_moved_up_or_down_by_their_grip_on_both_timelines(self):
        src = self.src[self.src.index("<script>"):]
        self.assertIn("movable = list.filter((t) => !t.locked).length > 1", frontend("features/timeline/controller.ts"))
        self.assertIn('v-else-if="view.movable"', frontend("features/timeline/Timeline.vue"))
        self.assertIn('["pjtl", "abbody"].forEach(id => {', src)
        self.assertIn('box.addEventListener("pointerdown", pjGrip)', src)
        self.assertIn('box.addEventListener("keydown", pjGripKey)', src)
        grip = function(src, "pjGrip")
        self.assertIn('to = mids.filter((m, k) => k !== from && m < y).length;', grip, "its place among the other tracks")
        self.assertIn("PJ.drag = true;", grip, "the timeline is not drawn again under the pointer")
        self.assertIn("if (to !== from) pjMoveTrack(row.dataset.tid, to);", grip)
        self.assertIn('pjMoveTrack(tid, i + (e.key === "ArrowUp" ? -1 : 1));', function(src, "pjGripKey"))
        self.assertIn("await pjTrack(tid, {index});", function(src, "pjMoveTrack"), "PATCH …/tracks/{tid} {index}")
        self.assertIn('querySelectorAll(".pj-row[data-tid]")', grip, "only the project's tracks: the narration stays on top")
        for k in ("Drag to move the track up or down (or ↑ ↓)", "Move the track “{name}”"):
            self.assertTrue(self.zh.get(k, "").strip(), k)

    def test_a_right_click_on_the_strip_adds_music_or_a_sound_where_it_was(self):
        self.assertIn('$("abbody").addEventListener("contextmenu", pjContext);', self.js)
        ctx = function(self.src[self.src.index("<script>"):], "pjContext")
        self.assertIn('const strip = e.currentTarget.id === "abbody", kept = strip && !abBook();', ctx)
        self.assertIn("if (!kept && (strip ? PJ.list == null : !PJ.p)) return;", ctx, "Your own chapter: a menu pointing to its copy in the timeline")
        self.assertIn("if (el && (!strip || abPj())) {", ctx, "a clip of the chapter's own tracks: its tasks and Delete Clip")
        self.assertIn("if (ln) select(+ln.dataset.line);", ctx, "a line clicked is selected, as with the left button")
        self.assertIn("(await abAdds()).filter(it => !own || AB_KIND[it.id] === kind)", ctx, "on Music: music; on Sounds: a sound; on the narration: both")
        self.assertIn('[["music", t("Music from a File…")], ["effects", t("Sound from a File…")]].filter(([k]) => !own || k === kind)', ctx)
        at = function(self.src[self.src.index("<script>"):], "pjAddAt")
        self.assertIn("if (at.strip) return abIntent(id, {at: r1(at.at), track: at.track && AB_KIND[id] === at.kind ? at.track : null});", at)
        intent = function(self.js, "abIntent")
        self.assertIn("const track = (at && at.track) || await abEnsure(AB_KIND[id]); if (!track) return;", intent,
                      "the tracks are made the first time, as from Add Audio")
        self.assertIn("pjIntent(id, {track, values: {start_s: at ? at.at : x ? r3(x.start_s) : 0}});", intent,
                      "where the click was; from the Add Audio menu, at the selected line")
        projects = self.src[self.src.index("// ---- Projects:"):self.src.index("// ---- the chapter's timeline strip")]
        self.assertIn('if (d.strip) abImport(d.kind || "music", files, d.tid || null, at); else pjImport(files, d.tid || undefined, at);',
                      projects, "one file input for both timelines")
        self.assertIn("files = [...e.target.files];", projects, "copied first: the strip's import waits for its track, and clearing the input empties its list")
        self.assertNotIn('id="abfile"', self.src)
        self.assertIn('pjFileAt({strip: true}, kind);', function(self.js, "abPick"), "Add Audio's own files still go to the selected line")
        self.assertIn('at: at.at != null ? String(at.at) : ""', function(self.src[self.src.index("<script>"):], "pjFileAt"), "no time: the selected line")

    def test_every_new_string_has_both_languages(self):
        keys = js_keys(self.js)
        for k in ("Narration", "Music", "Sounds", "Timeline", "Add Audio…"):
            self.assertIn(k, keys + list(self.zh))
            self.assertTrue(str(self.zh.get(k, "")).strip(), k)
        self.assertEqual(sorted({k for k in keys if not str(self.zh.get(k, "")).strip()}), [], "keys with no Chinese")
        bare = []
        for tpl in re.findall(r"`((?:[^`\\]|\\.)*)`", self.js, re.S):
            flat = re.sub(r"\$\{(?:[^{}]|\{(?:[^{}]|\{[^{}]*\})*\})*\}", "", tpl)
            bare += [s.strip() for s in re.findall(r">([^<>]*)<", flat) if WORDS.search(s)]
        self.assertEqual(bare, [], "words in the strip's markup that do not go through t()")
        region = Region(NEW_MARKUP)
        region.feed(self.src[:self.src.index("<script>")])
        self.assertEqual(region.found, set(NEW_MARKUP))
        self.assertEqual([x for x, marked in region.texts if not marked], [], "static text without data-i18n")
        self.assertEqual([x for x in region.attrs if not x[3]], [], "titles, labels or placeholders without their data-i18n flag")


NODE = shutil.which("node")


@unittest.skipUnless(NODE, "needs node")
class StripInNode(unittest.TestCase):
    """abLineHtml and abNow run as they are written, with the few page functions they call stubbed."""

    def run_js(self, body):
        js = strip_block(page())
        prelude = """
const AB = {lay: null, t: 0, endAt: null};
let SEL = {book: 1}, MODE = "book", PLAY_I = null, LANG = "en";
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const t = (k, p = {}) => k.replace(/\\{(\\w+)\\}/g, (_, n) => p[n]);
const secs = v => v.toFixed(1) + " s";
const color = v => ({Ann: "#0a7aff", Bob: "#f27c00"})[v] || "#8e8e93";
let CLOCK = 0;  // the audio clock
const PLAYER = {t0: 0, positionAt: at => at - PLAYER.t0, get position() { return this.positionAt(CLOCK); }};
const $ = () => ({});
let LINES = [{voice: "Ann"}, {voice: "Bob"}, {voice: "Ann"}];
const lines = () => LINES;
"""
        fns = "\n".join(function(js, n) for n in ("abLines", "abNow"))
        out = subprocess.run([NODE, "-e", prelude + fns + body], capture_output=True, text=True, timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr)
        return json.loads(out.stdout)

    def test_idle_suspension_keeps_the_timeline_clock_and_wakes_for_a_late_buffer(self):
        js = function(page(), "idleSuspend") + """
const assert = require("node:assert/strict");
const PJ = {playing: true};
let timer;
const setTimeout = f => timer = f, clearTimeout = () => timer = null;
const ctx = idleSuspend(Object.assign(new EventTarget(), {
  state: "running",
  suspend() { this.state = "suspended"; },
  resume() { this.state = "running"; },
  createBufferSource() { return Object.assign(new EventTarget(), {start() {}}); }
}));
ctx.dispatchEvent(new Event("statechange"));
timer();  // a muted timeline still advances on currentTime
assert.equal(ctx.state, "running");
PJ.playing = false;
timer();
assert.equal(ctx.state, "suspended");
const src = ctx.createBufferSource();
src.start();  // the idle timer fired while the line was being decoded
assert.equal(ctx.state, "running");
src.dispatchEvent(new Event("ended"));
timer();
assert.equal(ctx.state, "suspended");
"""
        result = subprocess.run([NODE, "-e", js], capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_playhead_in_the_pause(self):
        got = self.run_js("""
AB.lay = {lines: [{start_s: 0, dur_s: 2, text: "Once upon a time", voice: "Ann", estimated: false},
                  {start_s: 2.7, dur_s: 1.5, text: "This is my garden!", voice: "Bob", estimated: true},
                  {start_s: 4.65, dur_s: 1, text: "He built a wall.", voice: "Ann", estimated: false}]};
PLAY_I = 0; PLAYER.t0 = 100; CLOCK = 101.25; const during = abNow();
CLOCK = 102.3; const pause = abNow();
CLOCK = 190; const capped = abNow();
PLAY_I = 1; PLAYER.t0 = 102.7; CLOCK = 102.5; const before = abNow();  // Play All: line 2 waits for the clock
const at = abNow(102.9);
console.log(JSON.stringify({during, pause, capped, before, at}));
""")
        self.assertAlmostEqual(got["during"], 1.25)
        self.assertAlmostEqual(got["pause"], 2.3)
        self.assertAlmostEqual(got["capped"], 2.7, msg="the pause ends where the next line starts")
        self.assertAlmostEqual(got["before"], 2.5, msg="before a start it waits for: in the pause before it")
        self.assertAlmostEqual(got["at"], 2.9, msg="at another time of the audio clock")

    def run_restore(self, server, local, moved=False, chapters=None, ownch=None):
        """restoreOwn as written: server is what GET /api/books/OWN/chapters/<n> answers (None: a studio without it), for
        the chapters GET /api/books/OWN lists (one, by default); ownch: the chapter this browser was last on."""
        js = page()
        js = js[js.index("<script>") + 8:]
        prelude = """
const OWN_BOOK = "000000000000"; let ownRequest = 0, ownWriter = null, OWNCH = null, OSAVED = "", SENT = 0, OWNS = null, ASKED = [];
const E = {src: {value: ""}}, $ = id => E[id];
const INFO = {voices: [{name: "Ann"}], narrator: "Ann"};
const LINES = {own: []}, SEL = {own: 0}, PREFS = {}, TOASTS = [];
const t = k => k, toast = m => TOASTS.push(m);
const pref = (k, v) => v === undefined ? PREFS["studio." + k] ?? null : (PREFS["studio." + k] = String(v));
const ownBody = () => JSON.stringify({lines: LINES.own, text: E.src.value});
const chapterWriter = () => { OSAVED = ownBody(); return {}; }, ownSaved = () => {};
const ownSend = async () => { SENT++; OSAVED = ownBody(); return true; };
const ownTitle = c => (c && c.title) || "New chapter", box_reset = () => {};
"""
        prelude += f"const SERVER = {json.dumps(server)}, LOCAL = {json.dumps(json.dumps(local) if local is not None else None)};\n"
        prelude += f"const CHAPTERS = {json.dumps(chapters or [{'n': 1, 'title': ''}])};\n"
        if ownch is not None:
            prelude += f"PREFS['studio.ownch'] = '{ownch}';\n"
        prelude += "const localStorage = {getItem: k => k === 'studio.own' ? LOCAL : null};\n"
        prelude += ("const api = async url => { if (SERVER === null) throw new Error('Not Found'); ASKED.push(url);"
                    " return url.endsWith(OWN_BOOK) ? {chapters: CHAPTERS} : SERVER; };\n")
        if moved:
            prelude += "PREFS['studio.ownmoved'] = '1';\n"
        fns = "\n".join(function(js, n) for n in ("resetLineClips", "ownLocal", "ownLines", "ownLoad", "restoreOwn"))
        body = """
restoreOwn().then(() => console.log(JSON.stringify({own: !!OWNCH, text: E.src.value, lines: LINES.own.map(l => [l.text, l.voice]),
  refs: LINES.own.map(l => [l.ref_id, l.support_ref_id]),
  sent: SENT, moved: PREFS["studio.ownmoved"] || null, toasts: TOASTS, saved: OSAVED === ownBody(), asked: ASKED, n: OWNCH && OWNCH.chapter.n})));
"""
        out = subprocess.run([NODE, "-e", prelude + fns + body], capture_output=True, text=True, timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr[-1500:])
        return json.loads(out.stdout)

    def test_your_own_chapter_moves_to_the_studio_once(self):
        local = {"text": "Hello there.", "lines": [{"text": "Hello", "voice": "Ann"},
                 {"text": "there", "voice": "Gone", "ref_id": "gone1", "support_ref_id": "gone2"}], "sel": 1}
        kept = {"text": "Kept text", "lines": [{"text": "Kept", "voice": "Ann", "res": {"path": "studio/cache/a.wav"}}]}
        old = self.run_restore(None, local)
        self.assertEqual((old["own"], old["text"], old["sent"]), (False, "Hello there.", 0), "a studio without it: this browser keeps it")
        self.assertEqual(old["lines"], [["Hello", "Ann"], ["there", "Ann"]], "a voice gone from the bank: the narrator's")
        self.assertEqual(old["refs"][1], [None, None])
        first = self.run_restore({"lines": [], "text": ""}, local)
        self.assertEqual((first["own"], first["text"], first["sent"], first["moved"]), (True, "Hello there.", 1, "1"))
        self.assertEqual(first["toasts"], ["Your own chapter is now kept by the studio."])
        later = self.run_restore(kept, local)
        self.assertEqual((later["text"], later["lines"], later["sent"], later["moved"]), ("Kept text", [["Kept", "Ann"]], 0, "1"),
                         "the studio's is the chapter from then on")
        self.assertTrue(later["saved"], "and what was read is not sent back")
        cleared = self.run_restore({"lines": [], "text": ""}, local, moved=True)
        self.assertEqual((cleared["text"], cleared["lines"], cleared["sent"]), ("", [], 0), "moved once: an emptied chapter stays empty")
        two = [{"n": 1, "title": "One"}, {"n": 3, "title": ""}]
        back = self.run_restore({"lines": [], "text": ""}, local, chapters=two, ownch=3)
        self.assertEqual((back["n"], back["asked"][-1], back["sent"]), (3, "/api/books/000000000000/chapters/3", 0),
                         "the chapter this browser was on; with several, nothing is moved into an empty one")
        gone = self.run_restore(kept, None, chapters=two, ownch=2)
        self.assertEqual(gone["n"], 1, "that chapter deleted: the first")

    def test_the_page_s_script_parses(self):
        """The whole script, as the browser reads it: a slip anywhere (a comment that swallows the rest of a line) stops
        every part of the page, and the tests that read its text would not see it."""
        js = "\n".join(re.findall(r"<script>(.*?)</script>", page(), re.S))
        out = subprocess.run([NODE, "--check", "-"], input=js, capture_output=True, text=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr[-800:])


if __name__ == "__main__":
    unittest.main()
