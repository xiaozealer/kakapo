"""The studio page's second framework pass: a speech clip's text saved with the
clip, models that run somewhere else (docs/LICENSING.md, "What leaves this computer"), the plugins in the Models sheet
(docs/PLUGINS.md, "Installing a plugin") and model names from the plugins list. Checks that the page calls each route
with its method, that nothing runs before Run, and that every string it adds has both languages. Reads index.html only
(no browser)."""

import json
import re
import unittest

from tests.studio_sources import frontend
from tests.test_studio_page_framework import function, js_keys
from tests.test_studio_timeline import TABLE, Region, block, page


def plugins_block(src):
    """The script of the Plugins section of the Models sheet, between its marker comment and the next section."""
    a = src.index("// ---- plugins (docs/PLUGINS.md")
    return src[a:src.index("// ---- playback: one player", a) + len("// ---- ")]  # the next marker ends its last function


NEW_MARKUP = ["pluglicsheet", "plugaddbtn"]


class MorePage(unittest.TestCase):
    def setUp(self):
        self.src = page()
        self.js = block(self.src)
        self.pl = plugins_block(self.src)
        self.script = self.src[self.src.index("<script>"):]  # the whole script
        self.zh = json.loads(TABLE.search(self.src).group(1))["zh"]

    def test_each_route_is_called_with_its_method(self):
        calls = {
            "PATCH …/clips/{cid} payload text": (self.js, r'pjApi\("PATCH", `/api/projects/\$\{encodeURIComponent\(pid\)\}/clips/\$\{encodeURIComponent\(cid\)\}`, \{payload: \{text\}\}\)'),
            "PATCH /api/projects/{id} remote": (self.js, r'pjApi\("PATCH", pjUrl\(\), \{remote: on\}\)'),
            "GET /api/capabilities": (self.js, r'pjApi\("GET", "/api/capabilities"\)'),
            "GET /api/plugins (names)": (self.js, r'pjApi\("GET", "/api/plugins"\)'),
            "GET /api/plugins (the sheet)": (self.pl, r'fetch\("/api/plugins"\)'),
            "GET /api/plugins/{id}/licence": (self.pl, r'plugCall\("GET", `/api/plugins/\$\{encodeURIComponent\(id\)\}/licence`\)'),
            "POST /api/plugins/{id}/setup": (self.pl, r'plugCall\("POST", `/api/plugins/\$\{encodeURIComponent\(id\)\}/setup`\)'),
            "GET /api/plugins/jobs/{job}": (self.pl, r'plugCall\("GET", `/api/plugins/jobs/\$\{encodeURIComponent\(j\.job\)\}`\)'),
            "POST /api/plugins/jobs/{job}/cancel": (self.pl, r'plugCall\("POST", `/api/plugins/jobs/\$\{encodeURIComponent\(j\.job\)\}/cancel`\)'),
            "DELETE /api/plugins/{id}": (self.pl, r'plugCall\("DELETE", `/api/plugins/\$\{encodeURIComponent\(id\)\}`\)'),
        }
        for route, (where, pattern) in calls.items():
            self.assertRegex(where, pattern, route)

    def test_project_toolbar_has_no_duplicate_assistant_prompt(self):
        for removed in ('id="pjask"', 'id="pjsaid"', 'pjasktext', 'pjAsk('):
            self.assertNotIn(removed, self.src)
        self.assertIn('id="pjaddbtn"', self.src)
        self.assertIn('id="pjinspbtn"', self.src)

    def test_plan_sequence_stops_on_failure(self):
        # a sequence: each plan its own job, the next started only when one is done
        nxt = function(self.js, "pjSeqNext")
        self.assertIn('if (job.st.state !== "done" || seq.k + 1 >= seq.items.length) return false;', nxt, "stops at the first that fails")
        self.assertIn("await pjRunPlan(it.plan, it.rows)", nxt)
        self.assertIn("if (job.seq && await pjSeqNext(job)) return;", function(self.js, "pjJobEnded"))
        self.assertIn('class="pj-pg"', function(self.js, "showPlan"))
        self.assertIn('class="pj-pg"', function(self.js, "pjJobHtml"))

    def test_speech_text_is_saved_with_the_clip(self):
        self.assertNotIn("drafts", self.js, "no local draft of a clip's text")
        save = function(self.js, "pjText")
        self.assertIn("setTimeout(pjTextSave, 600)", save, "saved once typing pauses")
        self.assertIn('oninput="pjText(', function(self.js, "pjWords"))
        speak = function(self.js, "pjSpeak")
        self.assertIn("if (PJ.textFor === cid) await pjTextSave();", speak, "what was typed is saved before it is spoken")
        self.assertIn('[{op: "speak/1", clip: cid, args: {}}]', speak, "the text is not sent as args.text")
        self.assertNotIn("args: changed", speak)

    def test_models_that_run_somewhere_else(self):
        lic = function(self.js, "licRender")
        self.assertIn('role="switch" id="pjremote"', lic)
        self.assertIn('t("Allow Models That Run Somewhere Else")', lic)
        self.assertIn("leave this computer for {host}", lic, "the host is named when it is known")
        self.assertIn("PJ.p && PJ.p.remote", lic, "off unless the project says so")
        self.assertIn("s.remote ? ", function(self.js, "pjStepsHtml"), "a step that runs somewhere else is marked")
        origin = function(self.js, "pjOrigin")
        self.assertIn('a.variant === "remote"', origin, "a take made somewhere else is marked")
        self.assertIn("nat.host", origin)
        self.assertIn('class="tag pj-remote"', self.js, "the studio's badge style")
        self.assertIn(".tag.pj-remote {", self.src)

    def test_plugins_in_the_models_sheet(self):
        self.assertIn('id="setuplist"', self.src)
        render = frontend("features/models/catalog.ts", "features/models/ModelRow.vue")
        for part in ("local(st.next)", "local(p.about)", "p.operations", "lic.weights", "api.licence(row.id)",
                     "api.setup(row.id)", "api.remove(row.id)"):
            self.assertIn(part, render)
        self.assertIn("r.status === 404", function(self.pl, "loadPlugins"), "a server without plugins: no section")
        self.assertIn("await ask(", function(self.pl, "plugRemove"), "removing asks first, as the studio does")
        self.assertIn("plugWatch", function(self.pl, "plugSetup"), "a set-up is followed as a job")
        self.assertIn("await loadPlugins();", function(self.src, "openSetup"))

    def test_models_are_named(self):
        self.assertIn("PJ_NAMES[x.id] ??= x.name", function(self.js, "pjCaps"), "names from the plugins list")
        self.assertIn("pjModelName(x.model.id)", function(self.js, "pjPlanRows"))
        self.assertIn("pjModelName(s.plugin.id)", function(self.js, "pjStepsHtml"))
        self.assertIn("pjModelName(m.plugin)", function(self.js, "licRender"))
        self.assertNotRegex(self.js, r"x\.model\.name \|\| x\.model\.id|cp\.name \|\| cp\.plugin|m\.name \|\| m\.plugin\b", "no plugin id shown as a name")

    def test_every_new_string_has_both_languages(self):
        keys = js_keys(self.js) + js_keys(self.pl)
        for k in ("Allow Models That Run Somewhere Else", "Making music", "Read the Licence…", "Task {k} of {n}"):
            self.assertIn(k, keys + [k for k in self.zh], k)
        self.assertEqual(sorted({k for k in keys if not str(self.zh.get(k, "")).strip()}), [], "keys with no Chinese")
        region = Region(NEW_MARKUP)
        region.feed(self.src[:self.src.index("<script>")])
        self.assertEqual(region.found, set(NEW_MARKUP))
        self.assertEqual([x for x, marked in region.texts if not marked], [], "static text without data-i18n")
        self.assertEqual([x for x in region.attrs if not x[3]], [], "titles, labels or placeholders without their data-i18n flag")

    def test_a_model_waiting_for_its_service_is_not_listed(self):
        """A model that runs somewhere else does nothing in the Models sheet (nor the model picker) until work/remote.json
        gives its service."""
        self.assertIn("const plugListed = x => !((x.state || {}).remote && !x.state.remote.set_up);", self.script)
        catalog = frontend("features/models/catalog.ts")
        self.assertIn(".filter(plugListed)", catalog)
        self.assertIn("plugListed(p) && plugGroup(p) === HUB.task", catalog)

    def test_a_sheets_title_and_description_are_not_selected_like_text_in_the_mac_app(self):
        rule = re.search(r"html\.macapp #sidebar, [^{]*\{[^}]*user-select: none", self.src)
        self.assertIsNotNone(rule)
        self.assertIn("html.macapp .sh-head", rule.group(0))

    def test_exports_are_grouped_by_book_and_project_and_fold(self):
        body = frontend("api/exports.ts", "features/exports/Exports.vue")
        for part in ("d.projects ?? []", "'p:' + g.project.id", "'b:' + b.book.id", "key: 'other'", "api.fold(group.key)", "exFolded()"):
            self.assertIn(part, body, part)
        self.assertIn('pref("exfold", JSON.stringify([...f]))', function(self.script, "exFold"), "the folded groups are kept")
        self.assertIn("(EX.data.projects || []).flatMap(g => g.items)", self.script, "a project's mixdown plays and is found like any export")
        for k in ("Open Project",
                  "The file is removed. The project stays, and it can be exported again."):
            self.assertTrue(self.zh.get(k), k)

    def test_one_list_one_row_function_for_every_plugin(self):
        setup = frontend("features/models/catalog.ts")
        self.assertIn("Object.entries(GROUPS())", setup)
        self.assertIn(".filter(plugListed).sort(plugOrder).map(row)", setup)
        self.assertIn("(a.order ?? Infinity) - (b.order ?? Infinity)", self.script)
        for view in ("Models", "ModelSearch"):
            self.assertRegex(frontend(f"features/models/{view}.vue"), r"<ModelRow\s")
        self.assertIn("renderSetup();", function(self.pl, "renderPlugins"))
        from kakapo.runtime import registry as rg
        tasks = re.search(r"const TASKS = \(\) => \(\{(.*?)\}\)", self.src).group(1)
        table = re.search(r"const PLUG_GROUPS = \(\) => \(\{(.*?)\}\)", self.pl).group(1)
        groups = set(re.findall(r"(\w+): t\(", tasks)) | set(re.findall(r"(\w+): t\(", table))
        self.assertLessEqual(set(rg.TASKS.values()) | {"other"}, groups, "every operation's group is one the sheet draws")
        words = self.pl[self.pl.index("const OP_WORDS = "):self.pl.index("const plugGet")]
        self.assertEqual(sorted(set(re.findall(r"(\w+): t\(", words)) - set(rg.TASKS)), [], "an operation the sheet names has its group")
        row = frontend("features/models/ModelRow.vue")
        self.assertIn("tr('added by you')", row)
        self.assertIn("tr('Start here')", row)

    def test_model_row_reports_setup_state_and_requirements(self):
        row = frontend("features/models/catalog.ts", "features/models/ModelRow.vue", "features/models/ModelFiles.vue", "features/models/setupProgress.ts")
        for part in ("{size} download · about {gb} GB memory", "v.memory_gb > card.vram_gb",
                     "{done} of {size}", "progressParts(", "serverText(job.error", "row.fetches ? 'Download' : 'Set Up'",
                     "api.use(row.id)", "Delete the downloaded weights", "Stopped. Download again"):
            self.assertIn(part, row)
        self.assertIn('api("/api/setup/llm", {path: x.chat.folder})', function(self.script, "setupUseLlm"))

    def test_a_download_starts_with_no_licence_to_accept(self):
        go = function(self.pl, "plugGo")
        self.assertIn("if (gated) return plugLicence(id, true);", go, "only Hugging Face's own terms come first")
        self.assertTrue(go.rstrip().endswith("await plugSetup(id);\n}"), go)
        row = frontend("features/models/ModelRow.vue")
        self.assertIn("row.model ? 'Installed' : 'Ready'", row)
        self.assertIn('v-if="row.hasText"', row)
        self.assertNotIn("accept", function(self.script, "needModels"), "a step's models: only the download is asked about")
        for k in ("Read the Licence…", "The Licence of {name}", "Done", "Download"):
            self.assertTrue(self.zh.get(k, "").strip(), k)

    def test_one_set_up_at_a_time_and_steps_queue_their_models(self):
        need = function(self.script, "needModels")
        self.assertIn('plugCall("GET", "/api/plugins")', need)
        self.assertIn("filter(x => ids.includes(x.short))", need, "the steps' short ids")
        self.assertIn("SETUP.queue = miss.slice(1).map(x => x.short);", need)
        self.assertIn("await plugGo(miss[0].id);", need)
        ended = function(self.pl, "plugEnded")
        self.assertIn('if (j.state !== "done") { SETUP.queue = []; SETUP.resume = null; return; }', ended)
        self.assertIn("loadModels();", ended)
        self.assertIn("y.short === q || y.id === q", ended)  # a step's short ids, or a plugin's id (needKinds)
        self.assertIn("SETUP.queue = [];", function(self.pl, "plugStop"))
        self.assertIn('Object.values(PLUG.jobs).some(j => j.state === "running")', self.pl)
        load = function(self.pl, "loadPlugins")
        self.assertIn("ended.forEach(plugEnded);", load)
        self.assertIn("ended.forEach(plugEnded);", function(self.pl, "plugWatch"))
        for k in ("{what} needs {names}, a {size} download (once). The Models sheet shows the progress; try again when it is done.", "Download {names}?"):
            self.assertTrue(self.zh.get(k, "").strip(), k)

    def test_removing_a_model_or_a_plugin(self):
        rm = function(self.pl, "plugRemove")
        self.assertIn('t("Its {size} of weights are deleted from this computer. You can download it again later."', rm, "a bundled model")
        self.assertIn('t("Remove it from Kakapo. The original files stay in their folder.")', rm, "a model used in place")
        self.assertIn('t("Its folder, its environment and its downloaded weights are deleted from this computer.")', rm, "one you added")
        self.assertIn('toast(t("Could not remove: {err}"', rm, "a 409's sentence")

    def test_the_page_calls_no_removed_route(self):
        for gone in ("/api/setup/install", "/api/setup/stop", 'fetch("/api/setup/" +', "setupInstall", "setupStop", "setupRemove", "SETUP.timer", "mb_done"):
            self.assertNotIn(gone, self.src, gone)
        self.assertEqual(sorted(set(re.findall(r'"/api/setup[^"]*"', self.script))), ['"/api/setup"', '"/api/setup/llm"'])

    def test_every_set_up_stage_reads_in_chinese(self):
        server = re.search(r"const SERVER_TEXT = new Set\(\[(.*?)\]\);", self.script, re.S).group(1)
        patterns = re.findall(r'srv\("((?:[^"\\]|\\.)*)", "((?:[^"\\]|\\.)*)"\)', self.script)

        def zh(stage):
            if '"' + stage + '"' in server:
                return self.zh.get(stage)
            for pattern, key in patterns:
                if re.fullmatch(json.loads('"' + pattern + '"'), stage):
                    return self.zh.get(json.loads('"' + key + '"'))
            return None

        for stage in ("starting", "making its environment", "installing its packages", "installing its package", "environment ready",
                      "downloading", "downloading weights", "looking for weights on this computer",
                      "checking weights and downloading what is missing", "weights ready", "starting the worker",
                      "sharing its files with the other environments", "ready"):
            self.assertTrue((zh(stage) or "").strip(), stage)

    def test_add_plugin_is_in_the_foot_of_the_sheet(self):
        foot = self.src[self.src.index('id="setupnote"'):].split("\n")[0]
        self.assertIn('<button class="btn" id="plugaddbtn" hidden onclick="plugAddOpen()" data-i18n><svg class="i"><use href="#i-plus"/></svg>Add Plugin…</button>'
                      '<button class="btn primary" id="setupdone"', foot, "beside Done, there whatever the list holds")
        self.assertIn('$("plugaddbtn").hidden = $("hubbtn").hidden = !d && !PLUG.err;', function(self.pl, "renderPlugins"), "shown when the studio has plugins")
        self.assertIn('$("plugaddbtn").hidden = $("hubbtn").hidden = true', function(self.pl, "loadPlugins"), "a server without plugins: no button")
        self.assertIn("Add Plugin…", self.zh)

    def test_the_add_plugin_sheet(self):
        sheet = self.src[self.src.index('<dialog id="plugaddsheet"'):]
        sheet = sheet[:sheet.index("</dialog>")]
        self.assertIn('<input type="file" class="vh" id="padir" webkitdirectory multiple>', sheet, "a folder")
        self.assertIn('<input type="file" class="vh" id="pazip" accept=".zip,application/zip">', sheet, "or a .zip of one")
        self.assertIn("A plugin's worker is a program. Setting it up and using it runs it on this computer, with your permissions. "
                      "Add only plugins you trust.", sheet)
        self.assertRegex(sheet, r'id="pacancel" data-i18n>Cancel</button><button class="btn primary" id="pago" disabled data-i18n>Add Plugin</button>')
        self.assertIn('style="width:min(560px, calc(100vw - 32px))"', sheet, "the licence sheet's size")
        for wire in ('$("padir").onchange = e => { plugAddFolder(e.target.files); e.target.value = ""; };',
                     '$("pazip").onchange = e => { plugAddZip(e.target.files[0]); e.target.value = ""; };',
                     '$("pago").onclick = () => plugAddGo();', '$("plugaddsheet").addEventListener("close", plugAddForget);'):
            self.assertIn(wire, self.src, wire)

    def test_adding_calls_the_two_steps_and_replaces_only_after_saying_so(self):
        self.assertIn('fetch("/api/plugins/add", {method: "POST", body: fd})', function(self.pl, "plugAddSend"))
        go = function(self.pl, "plugAddGo")
        self.assertIn('fetch(`/api/plugins/add/${encodeURIComponent(tok)}/confirm`, {method: "POST"', go)
        self.assertIn("JSON.stringify({replace: !!v.replaces})", go)
        self.assertIn("loadPlugins();", go, "the row appears with its usual buttons")
        self.assertNotIn("/setup", go, "adding never sets up")
        self.assertIn('fetch(`/api/plugins/add/${encodeURIComponent(tok)}`, {method: "DELETE"})', function(self.pl, "plugAddForget"))
        render = function(self.pl, "plugAddRender")
        self.assertLess(render.index("if (v.replaces)"), render.index('t("{name} {version} is already added: adding this copy replaces it."'))
        self.assertIn('$("pago").disabled = !PLUGADD.token;', render, "a plugin with problems cannot be added")
        self.assertIn("(v.problems || []).map(x => `<div class=\"err\">${esc(ts(x))}</div>`)", render)
        for part in ("loc(v.about)", "v.operations", 't("unverified")', 't("It does not run on this computer.")', 't("Setting it up downloads {size}."'):
            self.assertIn(part, render, part)
        self.assertNotIn("acceptance", render)
        folder = function(self.pl, "plugAddFolder")
        self.assertIn('fd.append("paths", f.webkitRelativePath || f.name)', folder, "each file with its path in the folder")
        self.assertIn("!plugAddSkip(", folder, "what add never copies is not sent")
        skip = self.pl[self.pl.index("const plugAddSkip = "):][:400]
        for name in ('".DS_Store"', '".pyc"', '".git"', '"__pycache__"', '"node_modules"', '".venv"'):
            self.assertIn(name, skip, name)
        self.assertIn("PLUGADD = {v: null, token: null, max_mb: 50, max_files: 2000}", self.pl, "the server's caps")

    def test_add_plugin_strings_have_both_languages(self):
        keys = js_keys(self.pl)
        for k in ("Could not add: {err}", "Setting it up downloads {size}.", "{name} {version} is already added: adding this copy replaces it.",
                  "Added {name}. Set it up in its row to use it."):
            self.assertIn(k, keys, k)
            self.assertTrue(self.zh.get(k, "").strip(), k)
        for k in ("Add Plugin…", "Add a Plugin", "Add Plugin", "Choose Folder…", "Choose .zip…",  # the first is the button in the sheet's foot
                  "A plugin's worker is a program. Setting it up and using it runs it on this computer, with your permissions. Add only plugins you trust.",
                  "There is no plugin.toml in the folder or the .zip, nor in the one folder inside it; choose the plugin's own folder.",
                  "{1} is bundled with the studio; it cannot be installed over.", "The upload names a path that leads out of the plugin folder ({1}); nothing was added."):
            self.assertTrue(self.zh.get(k, "").strip(), k)
        region = Region(["plugaddsheet"])
        region.feed(self.src[:self.src.index("<script>")])
        self.assertEqual(region.found, {"plugaddsheet"})
        self.assertEqual([x for x, marked in region.texts if not marked], [], "static text without data-i18n")

    def test_the_toolbar_keeps_together_when_narrow(self):
        css = self.src[:self.src.index("</style>")]
        self.assertIn("#projview .tgroup { margin-left: auto; }", css)
        self.assertIn("@container (max-width: 640px) { #pjtime { display: none; } }", css)


if __name__ == "__main__":
    unittest.main()
