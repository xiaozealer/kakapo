# Studio UI

The FastAPI server opens the same Vue 3 app at `/` and `/next/` in browsers and the Mac app.
The server returns HTTP 503 with rebuild instructions if the packaged bundle is missing.

## Development

Use Node 24 and the repository's Python development environment with the Studio extras installed.
From this directory run

```sh
npm ci
npm run build
npm test
npx playwright install webkit
npm run e2e
```

Playwright runs installed Chrome and bundled WebKit headlessly with muted playback.
The disposable test server silences live output while preserving playback timing and offline audio samples. Each browser gets a separate
local server, temporary workspace and test speech worker. Tests that share a workspace run one
at a time. Select a single browser with `npm run e2e -- --project=chrome` or serialize both
with `npm run e2e -- --workers=1`.

`npm run e2e:parallel` splits the full suite into four concurrent Playwright shards.
Each shard has its own traces and a pair of ports so it can start either browser.
The command fails if any shard fails. Use the regular command for a single test or debugging.
`KAKAPO_E2E_PORT` sets the first loopback port, starting at 18793 by default.
For example, to leave 18793 through 18800 free for another run, use

```sh
KAKAPO_E2E_PORT=18801 npm run e2e:parallel
```

For daily edits run `npm run watch` alongside the usual Studio server and refresh the page.
Run `npm run build` before committing. Include the generated `src/kakapo/studio/web/` directory
and its dependency licenses so the Python wheel and Mac app can run offline without Node.

## Code boundaries

- `src/App.vue` mounts features in the existing page. `src/main.ts` mounts the app once, then starts the editor.
  Keep keyboard shortcuts and native menu targets working in the browser and Mac app.
- `src/api/` adapts the shared editor to typed snapshots and actions. Pinia combines updates once
  per animation frame. Keep playback time and scheduling outside the store.
- `src/features/` contains the library, cast, chapter controls, exports, model picker, recording
  editor and timeline. The project and chapter strip use the same timeline component.
  `src/surfaces.ts` updates Vue roots synchronously where the editor must measure or focus
  them before the next paint. Each root has one owner until it is unmounted.
- `src/native/bridge.ts` describes the desktop messages. The TypeScript build also checks the
  shared Mac event handlers in `editor/mac.js`. The Swift host is in `scripts/mac/Kakapo.swift`.
- `src/kakapo/studio/index.html` defines the order of the shared fragments in `editor/`.
  The Python module `studio/page.py` assembles them into a single page. The scripts still share
  a global scope. Keep their order until a feature and its dependencies move to Vue.
  Shared code owns text editing, the inspector, playback, gestures and requests.
  Use `flushChapter` before reading the saved chapter for a timeline, export or book job.
- Add labels in both languages. Vue uses `src/locales/messages.ts` and the shared editor uses
  `editor/messages.html`. Tests that inspect the shared page use `read_page()`.
