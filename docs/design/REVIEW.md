# Local project review

The Director proposes an edit. The Reviewer checks what the project actually
plays against the user's intent. Running a check or listening leaves the project
unchanged. Keep a preference between two acceptable takes separate from the
technical findings.

## Request a check

Read `GET /api/projects/{pid}/review` for the current revision, available takes
and workflow profiles. Each profile lists its checks, whether it supports a mix,
and the questions that call for judgment. The list describes capabilities.
Evidence in a particular result tells you what ran.

Send a `POST` to the same URL. This example checks the first available take
against the expected sentence. In the editor, use the clip the user selected.

```js
const url = `/api/projects/${encodeURIComponent(projectId)}/review`
const { revision, clips } = await (await fetch(url)).json()
const { clip, take } = clips[0]
const request = {
  contract: 'review/1', revision, workflow: 'audiobook',
  target: { clip, take },
  intent: { script: 'Wait for the second bell.', language: 'en' }
}
const response = await fetch(url, {
  method: 'POST', headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify(request)
})
```

Use `{ mix: true }` as the target for a supported full mix. For a comparison,
`source` identifies the original speech or other input and `reference` identifies
the intended voice. Both use the same clip and take fields as a single target.
Use project IDs and take keys, leaving local paths out of the request.

- For cleanup, supply the original take as the source. A gap suggests a loss
  of audio. It cannot identify a missing word on its own.
- For dubbing, supply the source text, translation and any required terms.
  A number or term discrepancy merits a listen. A match cannot establish
  translation quality.
- For aligned footsteps, supply a dry effect and the dialogue stem as the
  source. Set `approach_from` to the expected starting side. Dense mixes and
  unclear dialogue onsets can prevent a reliable measurement.
- For masking, review the mix with the dialogue and music on separate tracks.
  For an intended pause, set `music_break_clip` to the dialogue clip ID.

See the [request fields](../../src/kakapo/studio/review_request.py) and
[workflow profiles](../../src/kakapo/reviewer/profiles.py) for supported combinations.

## Read a chapter finding in context

When the immediately preceding narrator line names the speaker and says
they laughed, the chapter reviewer can label a short opening “ha ha” or
“呵呵” as a possible scripted laugh. The remaining words must match. The
review keeps the recognized text, the difference and any aligned timestamp.
The finding asks for a listen and never triggers a retake on its own.
The cue alone cannot prove that the speaker actually laughed.

## Interpret the result

The runtime chooses ready, local specialists under the project's policy.
Unavailable checks appear in `missing`. Ambiguous evidence and subjective
questions appear in `uncertain`. Keep both visible alongside `evidence`,
`models` and `findings`. A recommendation of `accept`, `ask`, `repair` or
`regenerate` never starts a job by itself.

Post the same request to `/review/listen` with a `role` of `target`, `source`
or `reference` and a time `at_s` within that recording. An aligned approach
can also use `context` to play the mix at the effect's timeline offset.
File-level findings may have no timestamp. On HTTP 409, refresh the project
and rerun the check before presenting any earlier result as current.

## Preview and undo

For an offered music repair, post the review request to
`/review/music-duck/preview` or `/review/music-break/preview`. Audition the
returned WAV. Only on confirmation, send the same request to the corresponding
`/apply` endpoint with the `X-Preview-Approval` token in the `approval` field.
The server rechecks the source, proposed change and mix. Refresh the revision
after saving. The matching `/undo` action restores the previous music take.

The recording inspector uses `/api/projects/{pid}/clips/{cid}/review/{action}`.
Inspect the current take first. The returned ticket binds the findings to the
recording. Preview the corrected passage using `listen` before applying that
same level adjustment. Inspect the new take for a fresh ticket before undoing
the change. Other findings may require a manual edit.
