"""Audit is independent of a running editor, GPU, local account and installed plugins."""

import pytest

from scripts import audit_editor_actions as inventory


def test_every_detected_binding_has_one_reviewed_route_or_explanation():
    report = inventory.inventory(inventory.ROOT)
    assert not report["issues"], "\n".join(report["issues"])
    assert set().union(*(item.keys() for item in report["occurrences"].values())) == {"vue", "legacy", "native", "finder_api"}
    assert report["families"] > report["eligible"] == sum(report["counts"][k] for k in ("direct", "guided", "opens", "missing"))
    assert report["events"] > report["bindings"] > report["families"]


def test_vue_conditional_arguments_aliases_and_new_handler():
    keys = list(inventory.vue("Row", """
        <!-- <button @click="fake" /> -->
        <button @click.stop="busy ? stop() : render(row.i)"/>
        <button v-on:click="render(other.i)"/>
        <button @click="act('splice')"/>
        <select @change="api.update(p, r.id, { name: newName })"/>
        <form @submit.prevent='act("commit")'/>
    """))
    assert keys == ["Row.stop", "Row.render", "Row.render", "Row.act.splice", "Row.api.update.name", "Row.act.commit"]


def test_dom_templates_toolbar_and_finder_handlers():
    html = """
    $("save").onclick = exportFile
    $("rate").addEventListener("change", update)
    <button data-do="split"></button>
    <button onclick="setLevel(1)"></button>
    <button onchange="pjClipSet(cid, {pan: value})"></button>
    """
    assert set(inventory.legacy("test", html)) == {"#save", "#rate", "menu.split", "setLevel", "pjClipSet.pan"}
    swift = """
    [page("Mix", press("mix")), item("Trim", #selector(trim))]
    Button(fileText("Preview","试听")) {
       editor.preview()
    }
    @objc(editWithKakapo:userData:error:)
    """
    assert set(inventory.native(swift)) == {"mac.mix", "mac.trim", "finder.preview", "finder.editWithKakapo"}
    assert list(inventory.finder_api('@api.post("/{key}/mix")\nasync def mix(key): pass')) == ["files.mix"]


def test_new_controls_and_deleted_registration_fail_closed():
    rows = list(inventory.manifest("""```actions
[Editing]
direct tool.split | Split clip | Row.split #split
manual | Save destination stays in native picker | finder.saveAs
```
"""))
    observations = {"Row.split": {"vue": 2}, "#split": {"legacy": 1}, "finder.saveAs": {"native": 1}}
    assert not inventory.audit(observations, rows, {"tool.split"})
    assert "unknown route" in inventory.audit(observations, rows, set())[0]
    assert "Repeated binding" in inventory.audit(observations, rows * 2, {"tool.split"})[0]
    del observations["#split"]
    observations["#new"] = {"legacy": 1}
    issues = inventory.audit(observations, rows, {"tool.split"})
    assert "Retired or renamed binding #split" in issues[0]
    assert "Unclassified binding #new" in issues[1]
    with pytest.raises(ValueError):
        list(inventory.manifest("```actions\n[Editing]\nmanual | | #new\n```"))


def test_inspect_declarations_without_importing_worker_modules():
    declarations = '''
@registry.action("clean", group="recording")
def cleanup():
    return {"wrong": "Operation"}
actions = {"mix": Operation("Mix", Options, apply)}
actions["use_take"] = Operation("Switch", Options, switch)
'''
    assert set(inventory.backend(declarations)) == {"mix", "clean", "use_take"}


def test_source_declared_commands_require_a_live_provider_or_button(tmp_path):
    actions = tmp_path / inventory.WEB / "actions"
    actions.mkdir(parents=True)
    provider = actions / "picker.ts"
    provider.write_text("function picker() {menu.set('pick_take', {})}")
    host = actions / "host.ts"
    imported = "import { picker } from './picker'\n"
    host.write_text(imported)
    assert not inventory.routes(tmp_path)
    host.write_text(imported + "picker()\nconst id = el.dataset.studioCommand\n")
    (actions / "Panel.vue").write_text("""
        <!-- <button data-studio-command="old"></button> -->
        <a data-studio-command="wrong"></a>
        <button data-studio-command="go"></button>
    """)
    assert inventory.routes(tmp_path) == {"ui.pick_take", "ui.go"}


def test_unwired_catalog_does_not_satisfy_a_backend_registration(tmp_path):
    catalog = tmp_path / "example.py"
    catalog.write_text('def catalog(chat): return {"check": Operation("Check", Args, check), **nested.catalog(chat)}')
    (tmp_path / "nested.py").write_text('def catalog(chat): return {"mix": Operation("Mix", Args, mix)}')
    root = tmp_path / "workflows.py"
    root.write_text("from . import example\n")
    assert not set(inventory.declarations(tmp_path))
    root.write_text('from . import example\nregistry.provider("studio")(example.catalog)')
    assert set(inventory.declarations(tmp_path)) == {"check", "mix"}


def test_guided_steps_and_companion_bindings_are_all_checked():
    rows = list(inventory.manifest("""```actions
[Files]
guided tool.prepare ui.choose | Import recording with a local file grant | Row.import
```"""))
    bindings = {"Row.import": {"vue": 1}}
    assert not inventory.audit(bindings, rows, {"ui.choose", "tool.prepare"})
    assert inventory.audit(bindings, rows, {"tool.prepare"}) == ["Import recording with a local file grant: unknown route ui.choose"]
    with pytest.raises(ValueError):
        list(inventory.manifest("```actions\n[Editing]\nguided | No adapter | #new\n```"))


def test_named_provider_and_only_wired_single_step_recipes_are_discovered(tmp_path):
    folder = tmp_path / "studio/conversation"
    folder.mkdir(parents=True)
    recipes = tmp_path / "recipes"
    recipes.mkdir()
    (recipes / "new.toml").write_text("""
[[intent]]
step = [{op="one/1"}]
[[intent]]
step = [{op="two/1"}, {op="three/1"}]
""")
    (folder / "pipeline.py").write_text('def catalog(): return [Operation() for step in recipes.load()]')
    (folder / "effects.py").write_text('def scenes(chat): return {"save_scene": Operation("Save", Args, stage)}')
    root = folder / "workflows.py"
    root.write_text('registry.provider("stage")(effects.scenes)')
    assert set(inventory.declarations(folder)) == {"save_scene"}
    root.write_text(root.read_text() + '\npipeline.catalog()')
    assert set(inventory.declarations(folder)) == {"save_scene", "one/1"}
    (folder / "pipeline.py").write_text('def catalog(): return [Operation() for step in tasks.templates().values()]')
    assert set(inventory.declarations(folder)) == {"save_scene", "one/1"}
    (folder / "pipeline.py").write_text('def catalog(): return []  # tasks.templates() Operation()')
    assert set(inventory.declarations(folder)) == {"save_scene"}
