"""Native Studio menu bridge. No app packaging, local server or project files needed."""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SWIFT = (ROOT / "scripts/mac/Kakapo.swift").read_text()
BRIDGE = SWIFT.split("struct StudioMenuCommand {", 1)[1].split('static let script = """', 1)[1].split('"""', 1)[0]
MENU = SWIFT.split("func makeMenu()", 1)[1].split("return main", 1)[0]


def test_mac_actions_are_declared_by_studio():
    assert 'page("Studio Actions…", "", "k")' in MENU
    assert '"Studio Actions…": "工作室操作…"' in SWIFT
    assert 'page("Show or Hide AI Kakapo", "toggle_assistant", "j")' in MENU
    commands = set(re.findall(r'page\("[^"]+", "([a-z_]+)"', MENU))
    sources = [ROOT / "frontend/src/api/commands.ts", *(ROOT / "frontend/src/actions").glob("*.ts"),
               *(ROOT / "src/kakapo/studio/editor").glob("*.html")]
    bindings = "\n".join(path.read_text() for path in sources if not path.name.endswith(".test.ts"))
    for name in commands - {"toggle_assistant"}:
        assert f"'{name}'" in bindings or f'"{name}"' in bindings, name
    route = SWIFT.split("@objc func pageCommand", 1)[1].split("// MARK:", 1)[0]
    assert "evaluateJavaScript" not in route and "callAsyncJavaScript(StudioMenuCommand.script" in route
    assert 'webView.url?.host == "127.0.0.1"' in route and 'webView.url?.port == config.port' in route
    assert "if command.name.isEmpty { pendingPalette = true }" in route


@pytest.mark.skipif(not shutil.which("node"), reason="requires Node to execute the page bridge")
def test_mac_event_is_consumed_once_and_older_pages_still_work():
    # Execute the literal script passed to WebKit, supplying its two bound argument values.
    harness = """
    const vm = require('node:vm'), assert = require('node:assert/strict')
    const body = JSON.parse(require('node:fs').readFileSync(0, 'utf8'))
    const page = new vm.Script('(function () {' + body + '})()')
    function run(name, button = '', options = {}) {
      const log = []
      class Event { constructor(type, args = {}) { this.type = type; Object.assign(this, args) } }
      class HTMLButtonElement {
        constructor(id) { this.id = id; this.disabled = options.disabled }
        click() { log.push('click ' + this.id) }
      }
      page.runInNewContext({
        name, button, HTMLButtonElement, Event, CustomEvent: Event,
        document: {
          activeElement: { id: options.focus },
          getElementById: id => new HTMLButtonElement(id),
          querySelector: key => key === 'dialog[open]' ? options.modal : new HTMLButtonElement('palette'),
        },
        window: { dispatchEvent(event) {
          if (event.type !== 'studio:actions') { log.push(event.type); return true }
          assert.equal(event.cancelable, true)
          log.push(event.detail.command || 'palette')
          return !options.consumed
        } },
        split: () => log.push('split'),
        stopAll: () => log.push('stop'),
      })
      return log
    }
    assert.deepEqual(run('', '', {consumed:true}), ['palette'])
    assert.deepEqual(run(''), ['palette', 'click palette'])
    assert.deepEqual(run('import_book', 'new-book', {consumed:true}), ['import_book'])
    assert.deepEqual(run('import_book', 'new-book'), ['import_book', 'click new-book'])
    assert.deepEqual(run('import_book', 'new-book', {disabled:true}), ['import_book'])
    assert.deepEqual(run('toggle_assistant'), ['toggle_assistant', 'studio:assistant'])
    assert.deepEqual(run('stop_all'), ['stop_all', 'stop'])
    assert.deepEqual(run('stop_all', '', {consumed:true}), ['stop_all'])
    assert.deepEqual(run('generate_missing_lines', 'genall', {focus:'src'}), ['split_text_into_lines','split'])
    assert.deepEqual(run('generate_missing_lines', 'genall', {focus:'src',consumed:true}), ['split_text_into_lines'])
    assert.deepEqual(run('generate_missing_lines', 'genall', {modal:true}), [])
    assert.deepEqual(run('stopAll()'), ['stopAll()'])
    """
    subprocess.run(["node", "-e", harness], input=json.dumps(BRIDGE), text=True, timeout=10, check=True)
