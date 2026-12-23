# AI Kakapo and external tools

## The assistant in the studio

Open **AI Kakapo** with **⌘J** on a Mac or **Ctrl+J** elsewhere. Try “What would make
this scene more unsettling without music?” You can discuss the story, write copy, ask about
the current recording or describe a change. The local model can consult saved excerpts,
assigned voices and local tool information. A reply about the script can be based entirely
on text. Ask for a review of the saved takes when you need audio checks.

**Chat only** means that no edit was prepared. If you wanted an edit, **Try as an edit** sends
your original words and selection to the planner when available. It cannot approve a change.
If the request is outside Studio’s capabilities, the assistant can explain the limit and suggest
an alternative. Answers depend on the selected local model. Check the target and audition
before applying. The assistant needs a local chat model to read requests; without one, the
panel links to **Models** and to Studio Actions, whose forms work without a model. A renderer may need a
separate plugin. [Project licence settings](LICENSING.md) apply throughout.

If an edit cannot be previewed, the assistant can inspect the current state, ask a question
or suggest another action in the same turn. For example, a chapter may still need recordings.
Check the proposed action and its scope before continuing. Approving one stage gives no
permission to run a replacement or a later stage. When the assistant needs a decision from
you, it can offer short answers as buttons under its question. Click one or type your own.

When a tool needs a local model, automatic selection prefers a ready provider that fits the
operation, language, requested controls, memory budget and project licence. A named model
or plugin-specific preset stays pinned. If a compatible provider needs setup, **Set up**
opens its row in the library so you can review the download and terms. Once setup finishes, Studio automatically
prepares the same proposal again in the current session. You can close the library during the
download. The assistant rechecks the saved selection, tool arguments and model readiness.
A new request, changed selection or expired conversation can interrupt resumption. Setup never
approves rendering, applying an edit or downloading another model.

The composer shows the current phase and elapsed time. During planning and cancellable
previews, use the square **Stop** button in place of Send. This ends the request. It does
not pause a model for resumption. A worker already loading or computing may finish its
current step before stopping. Apply and Undo must finish once started.

### Model proposals and scope

Studio lets a model propose original text, titles, per-run settings and edits using the current selection and saved records.
A name, caption or melody brief can be drafted for review without copying the wording from the request.
For a manuscript change, applying a whole-line edit saves the new text and keeps the old recordings.
For a phrase in a recording, the assistant can propose words to audition. The original phrase must occur exactly once in the selected take.
Quote the replacement to specify exact wording. Review the proposed words before rendering.
In Script, the proposal opens Edit Recording. In a project, compare the takes before applying.
Permanent project names, existing asset identifiers, protected material, model eligibility and approval still have separate checks.
Previewing an edit does not grant permission to apply it. The approval card shows the values the
assistant chose, so check numbers such as levels and durations against what you asked for.

Finder offers the selected general assistant one whole-file batch tool for cleanup, gain or loudness,
audio conversion and extraction. Only the brief, file count and previous settings are passed to the planner.
Review the preview before saving copies. Without a separate assistant, Finder uses its offline controls.

### Attach references

Open the assistant with ⌘J. Drop files into the composer or use **+** to choose
files, pin a selected timeline clip or range, attach a recorded book line, or
choose a saved voice. The target chip identifies the item being edited.
Numbered references supply context and stay pinned across follow-ups. Remove
one with its × or start a new chat to clear them. Changing the set retires
old proposals so a reference number can never silently point at another file.

Try “Compare the volumes of the two recordings and read the brief. Which
take does it call for?” In a timeline project, follow up with “把符合要求的那段
录音作为音效放到第 3 秒，保留原音频。” Listen to the preview before applying.
The placement tool can add several editable clips in one undoable change.
Attaching files on its own leaves the project and original files untouched.

- Attach up to 64 items within the shared 2 GiB limit. Media uploads accept up to 256 MiB per file and
  decoded mono or stereo audio up to 512 MiB. Video uses its first audio stream.
  UTF-8 TXT, MD, SRT and VTT files can be up to 2 MiB each.
- The assistant can read text in pages and measure RMS and peaks in windows
  of up to 30 seconds. With compatible local models it can also transcribe or
  ask the Reviewer to listen to up to four excerpts per call. Listening
  judgments are advisory. A level measurement alone says nothing about acting.
- A text reference can supply up to 2,000 characters of exact speech or lyrics
  for a compatible operation. Saved voices still require recorded permission
  and a supported voice input. Attaching a recording grants no cloning rights.
- Studio keeps temporary local copies, expiring them after two idle hours.
  Only reference labels, metadata and requested evidence go into model context.
  The model never receives an upload handle or local file access.

### Choose a voice reference

For a single conversion, right-click the source vocal and choose **Change Voice →
Reference Voice**. In the assistant, use **+ → Voice reference** or type “Make
this song use my voice” to open the same picker. Use a recording you have
permission to use. An ordinary attachment stays a reference for context.

1. Pick a saved voice, upload a recording or select another project clip.
   An upload stays in local audio storage and creates no timeline clip.
2. **Auto** respects a pinned bank recording, otherwise it ranks available
   recordings. It looks for a continuous section with consistent activity and
   checks for pauses, clipping and low levels. For singing it can also consider
   pitch range. Listen before accepting, especially when other people or music
   are audible. These checks cannot identify the speaker.
3. Choose **Full recording** to send the entire reference or **Custom** to
   drag the waveform handles or enter exact times. Follow any limits shown.
   If a model publishes no maximum, it may still trim a long reference internally.
   Supply the words in the selected range when the model needs a transcript.
4. For local conversion, set **Vocal start** relative to the source clip and
   preview up to ten seconds. Compare the original and converted vocal, or
   listen with a matching music stem when one is present. **Use reference**
   returns to the plan without adding a take. Review the reference again after
   changing model or language.

To keep a recording, expand **Save a copy to voice bank** and confirm permission.
For an existing voice, open **Voice bank → Manage References** to add a clip or
explicitly **Set as default**. Using a reference leaves the bank default alone.

### Model settings

Open **Models → Model settings**, choose a model and operation, and save the controls you
want to change. **My defaults** applies to future runs. **Project timeline** overrides those
defaults for the current project. Save a named preset to reuse a combination. Loading a preset
fills the form. Save the settings to activate it. Reset overrides to inherit the previous level.

A model can expose different controls for each task. In an assistant edit, ask for a specific
value such as “Use 8 steps for this take.” Check the proposed values before rendering.
One-run settings take precedence over project and model defaults. They never change a saved
preference. Load settings apply at worker startup. Local MLX chat sampling settings belong to
the selected model folder. These two groups are managed from Models.

Local plugin authors declare public scalar controls in `[op.options]` in their manifest.
Declare the accepted type or choices, bounds, optional display metadata and any variant
restrictions. Use `scope = "load"` for startup parameters. The worker must implement each
control. The model picker, tool fields and validation derive from these declarations.
Downloads without a supported settings schema continue with the runtime defaults.
Credentials, paths, reference audio and private configuration stay outside this interface.

### Work with editor controls

Open **Actions** in AI Kakapo or press **⌘K** on a Mac (**Ctrl+K** elsewhere).
The palette shows the current selection. Search an action by name, or use the sliders
button to focus on actions. Selecting an editing tool shows its fields and any compatible
next steps. You can use these forms without a chat model. Audio rendering still requires
an available worker for the selected operation.

For example, select a recorded clip, search for **Edit clip**, and set **Change (dB)** to
`-3`. Choose **Add step** → **Track settings** and turn **Solo** on. With **Preview in Studio**,
check the clip adjustment and the track-wide solo, listen to both versions, and choose
**Apply to timeline**. A single **Undo** restores both settings. **Level (dB)** sets an
absolute level. **Change (dB)** adjusts the existing level.

The assistant can also offer the same buttons as the editor. Try “Show keyboard shortcuts”,
“放大时间线” or “Switch to Review”. Click the proposed button to continue. Studio checks
that your selection still matches and the command is available. Import, save and plugin
dialogs still leave the final choice to you. File paths and permissions stay in the editor.

| Workspace | Try asking | What to check |
| --- | --- | --- |
| Projects | “Start an audio drama from a template” or “Duplicate this project as June” | Confirm the destination. A template or copy creates independent work that remains in your library. |
| Timeline | “Split this clip at 2 seconds” or “Mute the selected track” | Splits start from the visible clip edge. Track settings affect the entire track. Use an anchored clip for split and duplicate. |
| Script | “Change this line to ‘The last train has gone.’” or “Compare the takes on this line” | Changing text or voice keeps earlier takes in history. Generate the updated line separately. A saved alternative must match the line. |
| Chapter mix | “List the backing tracks” or “把本章的音乐静音” | Check the named layer. Tracks containing multiple types of audio need manual editing. |
| Voices | Select a voice in the assistant, then ask “Show the reference clips” or “Make reference 2 the default” | Check the active bank. Undoing a bank creation switches back and keeps the new bank. |
| Recording | “Regenerate the selected speech clip” | Compare the candidate with the original before switching. Earlier takes stay available. |
| Review | “Flag narration slower than 150 words per minute” | Run a chapter check first. Changing this threshold affects the current report only. |
| Files | “Place a local recording at 12 seconds” | Check the start time, choose the file yourself and confirm the destination. |
| Exports | “Rename export 2 to Morning session” | Check the numbered export in the current list. Reopen the list if it has changed. |

Compatible timeline edits share a private preview and one approval. Removal, export,
and other independent actions use separate confirmations. Studio refuses an edit that
would move unrelated clips on a flow track. A selection-specific request stays with that
clip, range or line. Reopen Actions after saving, changing selection or installing a model.

In an imported book, **Chapter queue status** shows narration progress. **Plan chapter
queue** lets you enter untouched chapter numbers in reading order, one per line, or choose
the remaining chapters. The assistant checks saved work before opening a preselected
list. Starting generation still requires your **Generate** click. Open the normal chapter
chooser to resume partially recorded work.

Use **Search local model catalogue** and **Inspect model and licence** to check local
readiness and declared permissions. The Models sheet handles installation, online
search and licence decisions. See the [editor inventory](ACTION_INVENTORY.md) for
the distinction between a direct action, a guided task and a manual control.

If chat answers a question when you wanted a specific tool, **⌘K** shows the
available actions for that same selection. Select the tool and review its fields.
When a file, task, selection or report changes while a proposal is open, Studio
may ask you to reopen the action. A local file prompt, recording permission or
deletion confirmation always remains yours to decide.

### Combine operations

Select a recording and try “Clean up the interview, transcribe it and check it for podcast quality.”
The assistant can combine compatible tools in one proposal. Check the steps and choose **Render preview**
to audition a private copy. The saved project stays unchanged until you apply the draft.
Review findings can include missed or uncertain checks. If a worker fails while rendering, the card
names the failed step and nothing is applied. Ask again to try a different approach.

For a single standalone song, sound effect or speech recording, **Full take** plays the entire
new recording in isolation. **Apply to timeline** adds that same recording at the proposed time.
Existing tracks stay in place and can play at the same time. Use **Solo** on the new track to
hear it by itself on the timeline. For background layers and mix changes, **Before** and
**Preview mix** compare excerpts of the timeline with and without the proposed change.

While a timeline preview is waiting for your approval, you can keep asking for timeline edits on
the same selection, such as “Also mute the Theme track.” The assistant adds them to the same
preview: the card lists every edit, and one **Apply** saves them all. **Undo** restores the
timeline as it was before the first one. The earlier card can no longer be applied.

You can ask the assistant to check saved records before proposing an edit. For example, try
“Check this project's usage restrictions, then set this clip to −4 dB.” Expand **Checked locally**
to see the sources. A written answer alone never changes your work. If the model already proposed
an edit alongside its lookup, **Preview next step** opens that proposal for inspection.

For a longer request the assistant can keep a stage list under its latest reply, marking
each stage as pending, in progress or done. It can also check on, and stop, a preview it
started for you. Stopping never applies or undoes anything.

When the editor needs separate approvals, **Next steps** lists the rest of the request. After
applying a reversible edit, choose **Preview next step** to prepare the following change on the
same saved selection. For an assistant's proposal, the model is asked again: it sees what was
applied and may keep, revise or drop its remaining steps, or answer in words instead. Its new
proposal needs a fresh approval. An **Actions** form or an outside agent's proposal replays the
steps you reviewed. You can stop there or undo earlier changes in reverse order. A different
selection, changed source, or new assistant model may require a new request. Switching workspaces
or finishing a manual task can also end the sequence.
The model can discuss work that the editor cannot perform.

### Work in stages

In a recorded chapter or project timeline, try “Arrange a score in several sections with a shared
musical style. Leave pauses between sections. Put ambience and synchronized effects in a second
approval stage.” The model chooses the events and groups. Read the list and check the model names,
times, gain and any licence notice before choosing **Render preview**. This can take several minutes.

When **Next steps** appears, only the current proposal is active. Give feedback in chat before approving
it, for example “Keep the timings and lower this stage by 2 dB.” Check the replacement proposal and
the remaining steps. A model may also propose a different plan. An earlier confirmation cannot approve
the revision. **Apply to timeline** commits the current audition only. Use **Preview next step** to
continue. Changing the project, selection, model or session may require a fresh proposal.

On a selected recording or waveform range, try “Preview a gentle tremolo.” The assistant can write a
sample expression. Studio shows the formula, then processes the selection into an alternate take on
approval. Check the audition before applying it. The expression runs locally and has no access to files,
commands, Python objects or the network.

### Choose how much the assistant does on its own

The mode menu under the message box decides which steps ask you first. Reading always runs, and
applying, exporting or deleting always asks, in every mode. Only the private previews in between
change:

| Mode | Reading | Previews (private, change nothing saved) | Apply, export, delete |
| --- | --- | --- | --- |
| **Plan** | runs | not drafted | not proposed |
| **Interactive** (default) | runs | each asks before it renders | asks |
| **Autonomous** | runs | render without a click, within limits | asks |

* Use **Plan** for a large or unfamiliar job. The assistant reads what it needs and shows a plan with
  named stages. Choose **Approve plan** to start: the chat switches to Interactive and the stages become
  its stage list. Approving the plan applies nothing; each preview and each edit still asks. Choose
  **Revise** and write what to change, or **Cancel**.
* Use **Interactive** when you want to hear each preview before it is made.
* Use **Autonomous** when you want the assistant to listen to its own draft, measure it and revise it
  before showing you the result. One preview renders per message without a click; your hooks still
  run before it and can stop it. You still choose **Apply to timeline**.

The mode belongs to one chat and is saved with it. **Settings › AI › Draft renders without a click**
makes new chats start in Autonomous; it is off by default. The menu only affects the assistant's own
turns: Studio Actions forms and outside agents (MCP) work as before.

### Give the assistant a goal

Ask for work that should keep going until something is true, for example “Keep tidying the interview
until every line sits at the same level.” The assistant records it as the chat's **goal** and shows it
above the stage list, with **Pause**, **Resume** and **Stop**. The stage list is its plan for the goal.

* In **Autonomous**, the assistant keeps working round after round on its own, on private drafts only.
  Each round appears in the chat. Whenever it needs you (a preview to apply, a question) the goal pauses
  until you answer: apply or dismiss the card, or reply. Then it carries on.
* In **Interactive** and **Plan**, the goal stays with the chat but nothing continues by itself: each
  turn the assistant does or proposes the next step toward it.

A goal stops when the assistant reports it done, when you choose **Stop**, when one of the chat's
limits in **Settings › AI › Assistant limits** runs out, or when three rounds in a
row bring no new finished stage and no new draft. The panel also stops sending rounds after 24 in a row
without a message from you. The goal is saved with the chat; after Studio restarts it comes back
paused, and **Resume** continues it. Goals are not kept in private chats, such as whole-book ones.

### Let the assistant hand work to helpers

For a large job the assistant can hand a self-contained task to a **helper** (a subagent) and get one
answer back. A helper starts fresh: it sees only its task and its own selection, never the chat, and
it can never apply, export or approve anything. Its work counts toward the chat's limits.

* **Reviewer.** “Have a reviewer check this chapter's levels before we change anything.” A reviewer
  only reads, listens and measures, then reports its findings. It changes nothing, in any mode.
* **Chapter helpers.** For whole-book work, such as “Add a light sea ambience under every chapter,”
  the assistant can start one helper per chapter (up to 12 at a time). Each prepares its chapter's draft.
  The reply lists one draft per chapter, labelled with the chapters Studio found it would change. Choose a
  chapter's button to run its step, or **Approve all** to approve each chapter's current step one after
  another, exactly as if you clicked each one. Every row keeps its own result: the preview to listen to,
  measurements and warnings, whether it was applied (or why not, or that the result is unknown), what
  changed, and its own **Undo**, which changes back only that chapter. A preview still asks before it is
  applied, chapter by chapter, and one chapter that fails does not stop the others. Chapter helpers are not
  used in **Plan** mode.
* **Kept to their chapter.** A chapter helper can only propose changes inside its chapter. A proposal that
  reaches another chapter, the whole book or a new project is refused before you see it, and the helper may
  try again within its chapter; anything that still changes more than its card names is undone.

Helpers usually run one after another. They run two at a time only when the local model runtime says it
can serve several conversations at once and the chat's limits allow it.

### Adjust a clip and undo the edit

1. In a timeline project, right-click a clip and choose **Edit with AI**. On a Mac you can also
   Control-click. The prompt names the clicked clip even if another clip was selected earlier.
2. To edit part of it, Shift-drag across its waveform and right-click the range, or choose
   **Time range** in the prompt. The two times are seconds from the visible clip's left edge.
3. Ask “Lower this part by 3 dB” or “仅在此范围淡出”. Check the clip and time range in the proposal.
   Use **Render preview** when offered. Compare the audio before applying the edit.
4. Choose the apply action to keep the change or **Dismiss** to leave the draft unapplied.
   When **Undo** appears, use it to restore the previous version.

A timeline draft in a saved chat is kept until you apply or dismiss it, even if Studio restarts.
When you reopen the chat, the assistant rebuilds the draft on the saved project and tells you
whether it still applies as it was, was moved onto later saved changes, or lost edits that no
longer fit. A restored draft is never applied by itself: ask the assistant to offer it again and
approve the new preview. Private chats and chats with history turned off keep drafts in memory only.

To compare versions, ask for an alternative (“try a quieter version too”). The preview card then
shows an **Alternative** selector; pick one to preview it. Only the selected alternative can be
applied.

A selected range supports level changes, muting, fades and cleanup. If the request needs the
whole clip, switch to **Whole clip** explicitly.

Three edits also work without drawing a range, when a chat model is installed:

- **A time span in words.** “Mute from 1:05 to 1:12” on a selected clip. The model passes the
  times as seconds from the clip's start; the proposal shows the span. Times outside the take are
  refused.
- **One speaker's level.** “Turn the guest down 4 dB” on a recording with saved speaker labels.
  Only that speaker's solo turns change; overlapping speech and other voices stay as they are.
  Transcribe or label speakers first if the recording has no labels.
- **Loop a layer.** “Loop the theme for 2 minutes” on a music, ambience or effects clip on an
  anchored track. A new take repeats the trimmed clip with short crossfades; the original take
  stays available.

Each is a preview with one approval and an Undo. Locked or hidden layers are not offered these
edits.

For a new background layer, open the assistant on the project and ask “Add some people talking
in the background.” Check the proposed duration and voice levels. After applying, ask “Make it
quieter” in the same conversation. Check that the reply names the new layer. The clip inspector
also offers suggestions for the selected material alongside the manual controls. A suggestion is
offered only when a tool bound to that selection can do it (for example **Loop to end** needs the loop
tool on an anchored track); Studio derives this from its tool registry, so a suggestion never asks for
something no tool performs.

### Direct a book from Script

Generate the reading as usual. In a saved chapter, **Enhance with AI** beside **Script** and
**Review** starts a cinematic proposal for music, ambience and synchronized effects. Choose
**Render preview**, then compare **Before**, **Preview mix** and **Backing alone**. Use
**Apply to timeline** to keep it or dismiss the proposal to keep the reading as it is.

For a long chapter, the first audio can be a sample of up to 45 seconds. Choose
**Full chapter** to start at the beginning, or click any timestamped change to jump
straight to it. All comparison players move together, starting just before the cue.
For a long list, use **Next** and **Previous** to page through the changes. The arrows
and **Jump to cue** menu reach individual strikes inside one effect and show the page
containing that change.
A book proposal lets you switch chapters in the same card. The dialogue balance
measurement states the chapter and time interval it checked.

For a pace change, choose **Preview line** or use the arrows to compare each eligible
recorded line. A line awaiting recording can have a new speed setting without playable
audio. **Apply** includes the entire proposal, even if you listened to only one change.
To narrow the edit, request a new preview before applying it. Long review reports have
page controls and a recording picker so you can hear the last flagged take as easily as
the first one.

The same **Pace** action accepts a direction, a percentage and a speaker from chat
or the Actions form. Choose **Faster** or **Slower** and a value from 1 to 20. You
can audition a proposed amount before approving. If the assistant asks who should
change or how much, a short reply can complete the previous request on the same
saved selection. A speaker reply can narrow the original targets. It cannot add
another character, change chapters or authorize an edit.

| Goal | What to do |
| --- | --- |
| Change narration pace | In the book, ask “Make the narrator 15% faster throughout this book, but leave character dialogue alone.” Check the lines and any skips before applying. |
| Change one performance | Right-click the script line and choose **Edit with AI**. Describe the intended delivery and compare the proposed take with the original. |
| Add sound to a passage | Click a line, open **AI Kakapo** and ask “Add some breeze sound.” Check the line numbers and compare the original, mix and isolated layer. Try “Make it quieter” or “Actually, lines 3 to 5.” |
| Add the sounds in the story | Ask “Add sound effects for the lines in this chapter.” The assistant reads the chapter and proposes one described sound per line it chooses. Check the list, then render one audition. Results depend on the selected chat model. |
| Score a chapter | Try “Only add environmental sounds, no music, throughout this chapter.” Use **Line range…**, **Whole chapter** or **Entire book** if you want to set the scope yourself. |
| Refine the mix | Check the proposed music changes, cue positions and skipped layers. Try “只把环境音调低 3 分贝”. Listen before applying. |
| Check an issue | Open a flag on the line or use **Review** → **Check chapter**. Play the passage and compare a suggested repair where available. Select the fixes to keep, then check the updated audio. |

In **Auto**, a click on a line or clip attaches it to the composer. Remove the chip to return
to the whole chapter or project. Playback alone never selects a line for sound design. You
can still ask for “this scene” or specify line numbers. Unrecorded lines remain silent in
cinematic previews. Finish recording to include those lines in a later pass.
A named background sound can span up to ten minutes in one recorded chapter. A continuous
texture can loop with crossfades. Short events stay separate. Review any licence warning.

You can ask about the mix during an audition and choose **Back to preview** to hear the same
audio. **Checked locally** shows the sources consulted and, where available, the measured
balance between speech and the backing in the preview. A gain control shows an adjustment
to one layer. Listen to the actual words to judge clarity. Making a new preview replaces
the pending one.

Cue times can be estimates. Listen to the words around a cue before accepting its position.
A partial preview can cover less than the requested scope. Check the list of affected chapters
and layers. Locked or already edited material may prevent part of a change.

**Solo narration** temporarily hides the backing during playback. The MP3 export dialog lets
you choose **Current mix** with saved track settings or **Narration only** with centered voices
and no backing. Both include character dialogue.

See [chapter review](USAGE.md#review-a-chapter) and [projects and the timeline](USAGE.md#projects-and-the-timeline)
for the manual controls.

### Other requests to try

| Start from | Example | Check before continuing |
| --- | --- | --- |
| A voice | “Show available voices” | Select the voice you have permission to use and audition it. |
| An interview clip | “Transcribe this recording”, then “Suggest filler cuts” | Review the timed transcript and listen on both sides of each proposed cut. |
| A spoken clip | “把这段配音成中文” | Compare the translation, the voice and the fit against the original time window. |
| A project | “Add dialogue lines ‘Come in.’ and ‘Over here!’” | Check the proposed lines, voices and placement. |
| A mixed timeline | “Review the full mix” | Listen at each flagged time. A missing check leaves that question open. |
| Exports | “Show recent exports” | Check the project name and output file. |

On macOS you can also select audio or video files in Finder and choose **Services → Edit with
Kakapo…**. Try “Clean up all these recordings, match their loudness and export them as
MP3s.” Check each preview and destination before saving. If the command is missing, use
**File → Set Up Finder Service…** in the app or open files directly with **⇧⌘O**.

### If a proposal changes or expires

- Ask a side question about an audition, then use **Back to preview** to hear it again.
  **Review last edit** brings back the previous result if Undo is still available.
  A new proposal replaces the previous one. Rendering a sample and applying it require
  separate approvals when both are offered.
- Switching to another selection can make a proposal stale. If an edit, replacement take or
  lock has changed the material, ask again against its current state.
- Use **Check status** if a running job loses its connection. **Cancel job** is available for
  interruptible work. Closing the panel does not cancel an approved action.
- **Dismiss** retires the proposal's approval, and the assistant learns that you declined it.
- Studio checks what an approved action actually saved. If it fails before saving anything,
  the chat says nothing changed. If it stops after saving some changes, the chat lists those
  records as unknown: check them before asking again. An approved action runs once.
- An action may change only what its card lists, inside the project or book this chat was
  opened from. A proposal that reaches further is refused before you see a card. If an
  approved action changes anything else, Studio undoes it and tells you. A card that cannot
  list exact records says **Anything in** the project, book or chapter it may change.
- If Studio stops while an action is running, reopening the chat checks the saved records:
  nothing applied, or the records that changed, marked unknown.
- Exports, voice-library changes and settings are outside these checks. Their cards keep their
  own approvals.
- Live approvals, listening samples and undo links are temporary. Use a saved take for a
  version you want to revisit. Saving or exporting a file can write it immediately on approval.

## Local conversation API

Use the same local server as Studio. The request below assumes a timeline project with an
existing clip. Substitute its IDs. The range uses seconds within the visible clip.

```http
POST /api/assistant HTTP/1.1
Content-Type: application/json

{
  "message": "Lower this selection by 3 dB",
  "context": {
    "workspace": "timeline",
    "lang": "en",
    "project": "p-123456",
    "clip": "c1",
    "direct": true,
    "rangeStart": 1.25,
    "rangeEnd": 3.5
  }
}
```

| Request | Behavior |
| --- | --- |
| `GET /api/assistant?lang=en` | List the selected model and examples. A capability can require an additional local plugin. |
| `POST /api/assistant` | Send `message` and `context`. For a follow-up include the last response's `turn` as `previous` with matching context. Optional `mode` (`plan`, `interactive`, `autonomous`) sets the chat's mode; in `autonomous` the response can be a running `job` to poll, the private render the model proposed. With a `requestId` the request is also a live activity run of that name, and the response adds `activity`: what the turn did (labels, outcomes, counts, durations), also saved with the exchange. |
| `POST /api/assistant/advance` | If `canAdvance` is true, send the current `turn` and matching `context` to stage the next step. An assistant's plan asks its model for the next proposal; a form or external proposal replays its stored steps. |
| `POST /api/assistant/dismiss` | For a reply with a `token`, send its `turn` and matching `context` when the user dismisses it. The token stops working and the next turn records the proposal as declined. Returns `{"dismissed": true}`. |
| `POST /api/assistant/plan/cancel` | For a reply with `planReview`, send its `turn` and matching `context` when the user cancels the plan. Nothing ran; the next turn records the plan as declined. Returns `{"cancelled": true}`. To approve, send the next message with `planDecision: "approve"` and `previous` set to that turn. |
| `POST /api/assistant/audition` | For an active `auditions` menu, send the current `turn`, matching `context` and a zero-based item `index`. The response carries only `audio` for that chapter mix or line. Keep the existing approval and scope. |
| `POST /api/assistant/resume` | A reply with `resume` allows you to send its `turn` and the same `context` to reopen the audition or receipt. This never applies or undoes an edit. |
| `POST /api/assistant/confirm` | After approval, send `{"token":"…"}` using the latest `token`. If a preview returns a new confirmation, ask for approval again. |
| `GET /api/assistant/jobs/{key}` | Poll while the reply has a `job`. Use its value as the key. Read the final reply before acting. |
| `POST /api/assistant/jobs/{key}/cancel` | Request cancellation if `cancelable` is true. Poll for the final state. |
| `GET /api/assistant/runs/{key}/events` | Follow a turn (its `requestId`) or a job (its key) as Server-Sent Events: steps, measured progress, streamed text and the final card. Resume with `Last-Event-ID` or `?after=`. 204 when no such run starts within 10 s. Reading never runs anything. See [live activity](design/LIVE_ACTIVITY.md). |
| `POST /api/assistant/runs/{key}/steer` | Send `{"message":"…"}` to a running turn; the model reads it at its next decision. Returns `{"input":"…"}`; 409 when the turn is not running. An unread message comes back in the run's events. |
| `GET /api/assistant/runs?session=…` | Runs still working for a saved chat: `[{run, kind, title}]`. |
| `POST /api/assistant/undo` | After approval send `{"token":"…"}` using the response's `undo` value. |

For a book use `workspace: "script"`, the book ID, a one-based chapter and `enhance: "auto"`.
Send `playheadLine` for the playback position and reserve `line` for a deliberate selection.
With no deliberate selection or written address, sound design defaults to the current chapter.
The Script button uses `intent: "score"` to stage the registered score tool with its preset.
It requires the same render and apply approvals as a typed request.
An explicit `scene` takes `startLine` and `endLine`. Use `chapter` or `book` for broader work.
A direct edit takes `line` and `direct: true` without an `enhance` value. It cannot expand to other lines.

An audition menu's `selected` field is the initial item index. In a mix menu, a chapter
item carries `changes`, `duration` and `cues`. Times are seconds from the start of
that chapter, including any silent gaps. A `sample` interval describes the initial audio.
The first cue of each change has a `change` label. Multiple strikes share a chapter-local
`group` number, so selecting a later strike can highlight the original change.
The full mix URLs support single HTTP byte ranges. Reuse the same three players when
moving between cue points. A chapter without an audible backing can have just two players.
In a line menu, items carry the original one-based chapter and line numbers plus a label.
A stale menu cannot be used to approve a different proposal.

When a reply includes `canPlan`, the client can resubmit the user's message with
`intent: "preview"`, its original context and the latest `previous` turn. Never send the
assistant's prose as an instruction. Preview mode grants no execution authority.

Treat tokens and preview URLs as private. Confirmations and undo tokens are single-use.
The server keeps a bounded in-memory session for up to 30 minutes. A restart or eviction can
expire it sooner. On HTTP 409, read the reason and refresh the state before trying again.

### Connecting a new local model

The [assistant/1 contract](ASSISTANT_MODELS.md) describes local model selection, tool discovery,
read-only observations and the handoff to the editor. Existing schema-capable chat providers
continue to work through the standard adapter.

## Connecting an outside agent (MCP)

The Model Context Protocol server provides project tools over standard input and output.
It talks to Studio's local HTTP API. Start Studio first and leave it running.

```sh
kakapo studio
```

### Limit an agent to proposals for a selection

For editing, pass a fixed selection in `--context`. Replace the example project and clip IDs
with the saved IDs from your Studio. This mode needs a loopback Studio URL.

```sh
kakapo mcp --url http://127.0.0.1:8770 \
  --context '{"workspace":"timeline","project":"p-123456","clip":"c1"}'
```

The client's `tools/list` shows the current `studio_*` proposal tools for that selection.
Use `studio_preview_actions` for compatible steps. Each call needs the original user
request in `message`. The client receives a pending ID and expiry. Open **⌘K** or **Ctrl+K**
on the same selection within ten minutes, choose **External proposal**, inspect the exact
fields and either dismiss it or choose **Preview in Studio**. The app checks for stale
material and asks you to approve any resulting edit. An external proposal cannot approve
itself, install a tool or read private audio. A changed selection can hide a pending proposal.

The launcher fixes the widest editable selection. A request for one chapter may narrow
to a line in it. To address another chapter, select it and start the launcher with the
new context. Use `"enhance":"book"` for the included chapters of a book. A selected
clip allows edits to the clip and mix controls on its own track. Leave `clip` out to
offer project-wide operations. A selected voice permits reference edits for that voice.
Studio validates the resolved target and the fields again when you inspect the proposal.
Check the fields against what you asked for: Studio does not compare them with the request's
wording. Local Studio chat still lets the author explicitly choose a wider scope.

### Project administration for trusted clients

Omitting `--context` retains the broader legacy tools listed below. These include commands
that change projects and write files. Use this mode only for clients you trust with that access.
On loopback, proposal tools for the Studio workspace are available alongside them.

For Claude Desktop, add the server to the existing `mcpServers` section of
`claude_desktop_config.json`. Keep any other servers you already use.

```json
{
  "mcpServers": {
    "kakapo": {
      "command": "kakapo",
      "args": ["mcp", "--url", "http://127.0.0.1:8770"]
    }
  }
}
```

If the client cannot find `kakapo` on its `PATH`, use the full path to the executable
in your virtual environment, such as `/path/to/kakapo/.venv/bin/kakapo`.
For Claude Code, run `claude mcp add kakapo -- kakapo mcp`.

| Tool | Effect |
| --- | --- |
| `list_projects`, `get_project` | Read project details. |
| `create_project`, `import_audio` | Create a project or add a local file to one. |
| `list_intents` | List available tasks for a project or clip. |
| `plan_intent` | Return a plan and its plain-language preview without executing it. |
| `run_plan` | Apply the plan and change the project. |
| `job_status`, `cancel_job` | Follow or stop a job. |
| `licence_report` | Read the recorded model and licence information. |
| `export_project` | Write a WAV or MP3 mix to disk. |

Configure the client to show the preview from `plan_intent` and get approval before passing
that exact plan to `run_plan`. Review file writes and project changes in the client as well.
An external agent can receive project data through these tools. Check the client's privacy
settings before connecting it to a project with sensitive material.


### Changing the model for a draft

For a pending single operation that supports a model choice, ask to try another installed
provider. The assistant can use `retry_with_model` to resubmit the validated operation with
only its model changed. If setup is offered, **Try** buttons for local alternatives request
this preview directly. Settings, wording, cue positions and durations stay in the draft.
Studio rechecks the selection, provider, licence and supported inputs before rendering.
Choosing a provider never applies an edit or changes the default model.

Providers marked for manual selection require an explicit choice. A setup suggestion is
a separate option. Saved chat text, changed selections, attached files, completed edits
and multi-operation plans do not grant permission to replay a draft.

### Saved chats

Open the assistant (⌘J) and use **New chat** for a separate task. The title above
the scope picker switches conversations. **Here** lists tasks in the current
workspace and project, chapter or voice. **All chats** searches across contexts.
Select a conversation to reopen its original editor and continue that specific
thread, even if a newer conversation exists there. Chats use the current clip,
range or line in the reopened editor. Past previews and approvals stay expired.
Pin, rename, archive or delete a task in history. Archived chats open for reading
with an **Unarchive and continue** button. If a destination is unavailable or
an unfinished edit blocks navigation, you can read the transcript and use
**Retry opening** after resolving the problem.

Switching editors restores the last selected conversation for that context after
any active request finishes. Changing the selected line, clip or range keeps
the conversation. In-progress text drafts stay in memory during navigation.
Use **Here → Resume unsent draft** to return to an unsubmitted task after
opening a saved conversation in that editor.
Switching tasks releases temporary file references and expires live controls.
The editor and book memory remain shared across tasks in the same book.

Completed exchanges and action receipts are kept locally in
`studio/assistant/history.sqlite3` inside the workspace. This includes the
words you send and text the assistant returns, which may be sensitive. Anyone
with access to this Studio workspace can read those chats. There is no cloud sync.
Attachments, preview audio, commands and approval or undo tickets are excluded.
Restored messages supply historical text only. Check the current selection before
requesting another edit. Direct edits, whole-book requests, file references and
unsaved selections create a boundary when restoring context for the model.

**Keep local chats** defaults to **Until deleted**. You can stop saving new
messages without deleting existing chats, or remove inactive chats after 7, 30
or 90 days. Confirming a time limit also removes older chats immediately.
Deleting chat history has no effect on applied edits or saved media.

### Conversation memory

Open **Settings → General → Conversation memory** or use the shortcut in the assistant header.
Choose 2, 4, 8, 16, 32 or 64 previous exchanges, or **Full**. The setting is the most exchanges the
model reads word for word. When a chat grows past it, or past about a quarter of the model's context
window, the assistant summarizes the oldest exchanges in one short note and keeps the recent ones as
they were. With **Full**, it summarizes only when the history would no longer fit. The summary keeps
decisions, applied or undone changes, outcomes, names and numbers; it never carries an approval. If
the summary cannot be written, the oldest exchanges are dropped as before.
Live action tickets expire after 30 minutes. Saved chats have their own retention setting. Start with eight.
Reduce the setting if replies get slow or memory is tight. Studio saves the setting on this device.
New chat starts fresh.

When you reopen a saved chat, for example after restarting Studio, the assistant gets back the same
history it had, from the chat's log, including summaries and the outcomes of applied edits. Previews
and approvals do not come back: a preview that was never applied is marked as expired. Chats saved
before this log existed come back as text only.

You can ask for an edit, select a different clip in the same project, then say “Do the same here.”
The assistant sees which edit was proposed, applied or undone and uses the current saved selection.
Review the new preview before applying it. The same works across lines in the open chapter and
between selected ranges. A different project, chapter or workspace starts a separate context.
Direct inspector requests, file references, unsaved turns and whole-book requests stay in their
original scope.

For a chapter the assistant gets backing clip counts by role and brief descriptions of up to eight
tracks, including level, mute and solo. This summary contains no audio.

### Generating music with a local model

Open the chapter in Script and press ⌘J. Ask for a short instrumental cue, for example
“Use the installed music model for 12 seconds of quiet piano under the opening.”
You can name a specific installed model. Check the model name and time range before rendering.
Without a duration, the chapter music tool proposes the selected passage or the full chapter,
up to ten minutes. Compare Before, Preview mix and Backing alone. Apply adds an editable layer.
Undo restores the previous mix. Cinematic scoring remains a separate option for arranging several layers.

For vocals in a chapter or project, ask for an original song or quote the exact lyric you want sung. You can then name an
installed model in a follow-up. Check the words in the preview and listen before applying.
Only music providers declaring lyric support qualify. Check for **Preview song**, the selected
model and the full lyrics. A follow-up can also use the last quoted draft expanding your
original line. A chapter score makes instrumental cues. Song generation can describe a vocal
style but cannot bind a singer from the voice bank. The singer and pronunciation can vary.

Studio refreshes installed model names and supported operations across workflows on each assistant
request. A model still has to pass local availability, language, memory and project licence checks.
Selecting a model for one music request leaves the assistant, Director and Reviewer settings alone.

### Programs the assistant writes

Some models can write a short Python program for work that would otherwise take many steps, such as checking
every clip, or for audio processing no tool offers. Studio runs it in the operating system's sandbox (macOS
now; Linux with bubblewrap installed; not yet Windows): it can only read what the assistant could read anyway,
and its own working folder; it has no network and cannot start other programs. It cannot change your project:
audio it makes comes back as a draft the assistant can propose, and you still approve every change. A model
gets this only if its profile says it can write code. Each run is saved in the chat's history.

### Assistant limits

Each chat has limits on the work the assistant starts by itself: render time, generated audio, model
decisions, program time and draft storage. When one runs out the assistant stops starting that kind of work
and tells you, and you can raise the limit in Settings › AI › Assistant limits (empty uses the default).
Work you approve is counted but never stopped by these limits. Two limits protect the computer and apply
to everything the assistant starts, approved or not: it will not load a model that needs more memory than
the studio allows, and it will not write a file that would leave too little free disk. What the chat has
used shows as a small line under the assistant's stages.

### Hooks

Hooks run your own commands when the assistant reaches certain points. The file format is the one
Claude Code uses, so a script you already have can usually be reused:

```json
{"hooks": {"PreToolUse": [{"matcher": "studio_apply", "hooks": [
  {"type": "command", "command": "~/bin/check-backup.sh", "timeout": 30}]}]}}
```

Studio reads two files:

* `hooks.json` in your configuration folder (`$KAKAPO_CONFIG_HOME`, else
  `$XDG_CONFIG_HOME/kakapo`, else `~/.config/kakapo`). These are yours and always run.
* `studio/hooks.json` in the workspace. It runs only after you trust it in Settings › AI, and only
  while its content stays exactly as trusted. Any change needs trusting again. Trust it on the
  computer that runs the studio: a phone or a forwarded request cannot.

Studio never reads hooks from a project archive or from any file the assistant's tools can write.

Events:

| Event | When | Can block |
| --- | --- | --- |
| `SessionStart` | A new chat begins | no |
| `UserPromptSubmit` | You send a message, before the model sees it | yes |
| `PreToolUse` | Before a model's read or proposal is prepared, and before an approved action runs (`studio_apply`, `studio_render`, `studio_undo`) | yes |
| `PostToolUse` | After a read or proposal was prepared | no |
| `Stop` | The assistant finished its turn | no |
| `RenderFinished`, `Applied`, `JobFinished`, `Exported` | After an approved action finished | no |

`matcher` is a regular expression for the tool's name. Leave it empty or use `*` to match every tool.
Each command runs in the workspace folder with a timeout (60 seconds unless `timeout` says otherwise),
as your own program, outside any sandbox. It reads one JSON object on stdin: `hook_event_name`,
`session_id`, `workspace`, and where they apply `tool_name`, `tool_input`, `tool_response` and `prompt`.

* Exit code 2 refuses. Its stderr is the reason. The model sees a refused result and can try another
  way, a refused message never reaches the model, and a refused approved action changes nothing.
* Exit code 0 with JSON on stdout can refuse with `{"decision": "block", "reason": "..."}`, or add a
  note for the model with `{"additionalContext": "..."}` or
  `{"hookSpecificOutput": {"additionalContext": "..."}}`. A note reaches the model in the same turn,
  or in the next one when the event comes after the turn.
* Any other result (another exit code, a timeout, a command that cannot start) is logged and ignored.

A hook can only tighten. Nothing it prints approves a proposal, widens its scope or changes its
arguments, and a refusal at a non-blocking event is ignored. Each run is logged in the saved chat as
`hook/invoked` and `hook/result`, with the outcome and a short reason only.
