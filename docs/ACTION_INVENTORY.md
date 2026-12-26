# Editor action inventory

See [Adding a Studio action](ACTIONS.md) for the registration and preview contract.
Run `python scripts/audit_editor_actions.py --check` from the checkout for live counts and gaps.
Pass `--json` for each family's bindings and occurrence counts by surface.

* **Direct** means a planner tool (`tool.`) or trusted local command (`ui.`) can perform the named action or stage it for approval in a compatible workspace.
* **Guided** means Studio stages the specified task and the user finishes a required step, such as selecting a file, choosing an installed model, or confirming an installation or deletion.
* **Opens** means the assistant can reach the relevant editor or dialog. The user must finish the action there.
* **Missing** records an unexposed capability. The description identifies the work still needed.
* **Manual** records deliberate human decisions, in-dialog interactions, navigation within results and system controls. These groups are reported separately.

The contract names remain `studio.actions/1`, `assistant/1` and `review/1`. Bind a
client to the current menu's `schema_hash` when the available operations change.
Use `revision` to detect changes in the selected data.

The denominator is the number of direct, guided, opens and missing **families**. Multiple buttons,
menu items and platform shortcuts often do the same job. Each row below counts once.
Event occurrences include repeated templates and both branches of conditional handlers.
They measure source coverage only. They do not establish availability for a particular
selection, backend readiness, model accuracy or successful execution.

The check reads Vue click, double-click, context, change, input, blur, toggle, Enter, v-model and submit
bindings, legacy DOM listeners and generated HTML, macOS menu actions and Finder
service and editor buttons, and Finder file API endpoints. It does not interpret arbitrary JavaScript, generated
plugin menus, pointer gestures, arbitrary keyboard shortcuts or
platform services installed on a particular machine. A reused handler with another
row or payload can share a key. Cover new behavior inside a shared handler with
a dedicated integration test.

Add a new handler to its family or create a row. Use a specific reason when a
binding remains manual. A retired binding or route must also leave the table.
The columns are classification and route, user action or reason, then aliases. A family with multiple routes lists the primary route first, followed by related commands. The audit checks all of them.
`#` denotes a legacy ID. Bare names are generated handlers and dotted names
identify component methods, menu actions or native targets.

```actions
[Library]
direct tool.new_project | Start a project | #new-proj #newprojform
direct tool.start_template | Start from template | #new-tpl #tplgrid StartChapter.action.new-tpl
direct tool.open_project | Open a saved project | Library.editor.project Exports.editor.project openProject
direct tool.duplicate_project | Duplicate open project | #pj-dup #pjs-dup
direct tool.timeline_project | Rename open project | #pjname #pjs-rename
guided tool.delete_project | Delete project | #pj-del #pjs-del
guided tool.save_project_archive | Save project archive | #pj-save #savego
guided tool.open_project_file | Open project archive from disk | #openprojbtn #openprojfile
direct ui.new_chapter | Create personal chapter | #new-own Library.action.new-own
direct ui.open_personal_chapter | Open personal chapter | #tab-own Library.editor.own
direct ui.open_sample_chapter | Open samples | #tab-sample
direct tool.chapter_settings | Rename personal chapter | #own-rename #ownname
guided tool.delete_personal_chapter | Delete personal chapter | #own-del
manual | Library tree expansion and context menus | #projlist #projaddbtn Library.editor.foldOwn Library.editor.foldBook
manual | Choose a private browser draft to export or a local file to import into a new chapter | #draft-export #draft-import #draft-file
manual | Review interrupted edits and choose which drafts to export or recover | #draft-recover desktop-state.b
manual | Retry a failed save or dismiss the recovery dialog before closing Studio | #draft-retry #draft-done

[Books]
guided tool.import_manuscript | Import manuscript | #new-book StartChapter.action.new-book mac.new-book #book-file
direct tool.open_chapter | Choose chapter | #bh-book #bks-open Library.editor.manage Library.editor.read #bk-open bookOpenSel
direct ui.previous_chapter | Previous chapter | #bh-prev
direct ui.next_chapter | Next chapter | #bh-next
direct tool.book_settings | Rename book | #bk-title
direct tool.chapter_settings | Rename chapter | bookPatch.title
direct tool.chapter_settings | Include chapter | bookPatch.include
direct tool.merge_chapters | Merge chapters | bookMerge
direct tool.book_settings | Simplify untouched traditional Chinese | #bk-simpsw
direct tool.book_settings | Change casting policy | #bk-casting
guided tool.delete_book | Delete book | #bks-del #bk-del
direct tool.comparison_history | View comparison history | #bk-comparisons
direct ui.show_source_text | Toggle source text | #composebtn
direct tool.edit_chapter_source | Edit chapter source text | #src
direct ui.split_text_into_lines | Split chapter into lines | #split bookSplit StartChapter.editor.split mac.split
direct tool.resplit_chapter | Re-split saved chapter | bookResplit
direct ui.direct_all_lines | Direct chapter | #direct bookDirect mac.direct
direct ui.generate_missing_lines | Generate missing lines and export on books | #genall bookGenerate mac.genall
direct ui.pause_chapter_job | Pause current book job | bookPause.pause
direct ui.stop_chapter_job | Stop current book job | bookPause.stop
direct ui.stop_all | Stop generation and playback | mac.Stop
direct ui.show_running_chapter | Jump to active book job | showJobChapter
guided tool.plan_chapter_queue | Queue remaining or selected chapters | bookRemaining #pk-go
direct tool.plan_chapter_queue | Preselect untouched unfinished chapters for confirmation | #pk-left
manual | Choose a book workflow, brief and preview before producing chapters | bookProduction #pk-preview #pk-recipe #pk-layers
manual | Chapter search and queue selection within dialogs | BSEL #bk-search #pk-list #pk-all #pk-none
manual | Duplicate progress bar dispatches existing chapter steps | dynamic.act

[Script]
direct tool.edit_script | Assign a line voice | setVoice
direct tool.edit_script | Assign a voice to a character in saved script | setSpeakerVoice
direct tool.edit_script | Set acting words for next generation | fitWords settings.field
direct ui.direct_selected_line | Direct a line | directLine LineActions.controls.direct
direct ui.generate_selected_line | Generate selected line | gen LineActions.controls.generate LineInspector.source.generate
direct ui.cancel_line_generation | Cancel active line generation | cancelGen LineActions.controls.cancel
direct ui.play_selected_line | Play selected line | play LineActions.controls.play menu.line-play
direct ui.play_original_audio | Play original | LineActions.controls.original
direct ui.play_chapter_from_cursor | Play chapter | #playall mac.playall
direct tool.set_performance | Set line mood and blend | setMood setMood2
direct tool.set_performance | Set leading vocal sound | setSound
direct tool.set_performance | Set or reset performance controls | setPerf resetPerf
direct tool.copy_performance | Copy performance to other lines | perfToAll
direct tool.set_performance | Pin line voice reference | pickRef
direct tool.inspect_performance | Inspect line direction | select LineActions.inspect LineInspector.reviewer
direct ui.next_missing_line | Find missing recording | ChapterTools.jump
direct ui.toggle_inline_controls | Toggle inline controls | ChapterTools.inline
direct ui.next_line | Step through lines | LineInspector.source.adjacent Workspace.production.step
direct ui.open_chapter_actions tool.open_chapter_timeline | Chapter actions menu | #chmore
direct tool.copy_scene | Copy lines to a separate scene | SceneCopy.open SceneCopy.create #ch-timeline menu.copy
manual | Set copy range in dialog | SceneCopy.startAt
manual | Inline slider readout | formatField
direct tool.edit_script | Replace script line text | #lines.input
manual | Line context menu | #lines.contextmenu

[Production]
direct tool.score | Enhance audiobook | Workspace.production.enhance Assistant.chapterEffects
direct tool.score_scene | Score standalone scene | SceneScore.open SceneScore.askDirector SceneScore.makePreview
manual | Scene audition, iterations and explicit approval | SceneScore.mood SceneScore.setting SceneScore.audition SceneScore.save.undo SceneScore.save.apply SceneScore.perform.loading
manual | Personal timeline divider height and reset | TimelineDivider.reset
direct ui.toggle_chapter_timeline | Toggle chapter timeline | #abbtn
direct ui.toggle_mixer | Toggle mix desk | Workspace.toggleMixer
direct ui.toggle_solo_narration | Monitor narration | Workspace.production.soloNarration
direct ui.stop_solo | Clear monitor solo | Workspace.production.clearMonitor
direct ui.zoom_in_chapter | Zoom chapter in | #abzin
direct ui.zoom_out_chapter | Zoom chapter out | #abzout
direct ui.fit_chapter_view | Fit chapter view | #abfit
direct tool.backing_track | Mute backing track | MixDesk.production.updateTrack.mute
direct tool.backing_track | Solo backing track | MixDesk.production.updateTrack.solo MixDesk.production.soloLayer
direct tool.backing_track | Set backing track level | MixDesk.production.updateTrack.gain_db
guided tool.import_backing_audio | Import backing audio | chapter-timeline.picker #abadd #ab-music #ab-sound #abaddmenu
direct tool.seek_playback | Jump to cue | MixDesk.production.cue
direct tool.preview_speed | Adjust preview speed | MixDesk.speed
direct tool.set_chapter_duration | Set or clear a personal chapter duration target | #abtargets
direct tool.fit_chapter_duration | Fit personal chapter to target time | #abtargetfit
direct tool.generate_template_layers | Generate pending template layers | #abtodo
direct ui.play_pause_workspace | Play or pause current workspace selection | Workspace.production.toggle
direct ui.show_current_script_line | Jump to the corresponding script row | MixDesk.$emit.script

[Timeline]
direct ui.play_pause_timeline | Toggle transport | #pjplay
direct ui.zoom_in | Zoom in | #pjzin
direct ui.zoom_out | Zoom out | #pjzout
guided tool.import_media | Import media | #pjfiles Timeline.api.importFiles #pjfileat menu.file
direct tool.list_add_clip_actions ui.open_add_clip_menu | Add clip menu | #pjaddbtn
direct tool.list_project_actions ui.open_project_actions | Project menu | #pjmore
direct tool.project_licenses | View project licenses | #pj-licence
direct tool.timeline_track | Rename track | Timeline.api.update.name
direct tool.timeline_track | Mute track | Timeline.api.update.mute
direct tool.timeline_track | Solo track | Timeline.api.update.solo
direct tool.timeline_track | Track level | Timeline.api.update.gain_db TrackLevel.$event.target TrackLevel.change TrackLevel.emit.change
direct tool.add_track | Add track | Timeline.api.add
direct tool.delete_track | Delete track | Timeline.api.remove
direct tool.timeline_clip | Pan clip | pjClipSet.pan
direct tool.timeline_clip | Rename clip | pjClipSet.name
direct tool.timeline_clip | Clip start | pjClipSet.start_s
direct tool.timeline_clip | Clip level | Timeline.api.clipGain pjSetClipGain
manual | Monitor an isolated clip or the current stem group by ear | menu.listen menu.solo-stems pjEditAudio.solo-stems
manual | Choose overlapping clips to silence or put on independent tracks | menu.clip-mute menu.move-new Timeline.api.unstack
direct tool.choose_take | Choose project take | pjClipSet.chosen
direct tool.split_clip | Split a timeline clip at an audio position | menu.cut-here pjEditAudio.split
manual | Choose the exact clips on one track to merge into a recording | menu.merge-audio pjEditAudio.merge
manual | Remove a recording from the selected clip’s takes | pjEditAudio.remove-take
manual | Restore the previous timeline snapshot after splitting, merging or removing a take | pjEditAudio.undo
direct tool.delete_clip | Remove clip | menu.del pjDelClip
direct ui.audition_project_take | Audition a project take alone | pjAudition
direct tool.edit_speech_text | Edit speech clip script | pjText
manual | Recover an unsaved draft or discard it | pjTextSave pjDiscardText
direct tool.regenerate_speech | Regenerate existing speech clip | pjSpeak
direct ui.next_transcript_segment | Jump to next transcript timestamp | pjSeg
guided ui.cancel_project_job ui.open_project_job | Show or cancel active project job | pjShowJob #planstop
direct ui.reload_timeline | Reload timeline | Timeline.api.reload
direct tool.enhance/1 tool.separate/1 | Configure starter tasks | #pj-music #pj-clean
manual | Context menus and parameter forms | #abbody #pjtl #pjctx #pj-actions #pj-split menu.split #splitbody #splitform menu.tools menu.back #intentform intents.select intents.mode
manual | Select, audition or dismiss a personal voice reference in the shared picker | AttachmentPicker.voiceReference VoiceReferencePicker.emit.cancel intentReference manageVoiceReference removeReference voice-reference.x
manual | Gain and pan readouts | this.setAttribute.aria-valuetext
manual | Project-specific approvals and rollback | #plango
manual | License details, attestations, rights and remote permissions | licClip licPolicy licRemote licAttest pjSetRights setVoiceRights
```

```actions
[Recording and transcript]
guided tool.edit_line_phrase | Edit recorded words and delivery | menu.line-edit openEdit LineActions.controls.edit
direct tool.edit_clip_phrase | Open word-by-word editor on a project clip | pjEditWords
direct tool.choose_take | Switch recorded take | Recording.edit.use
direct tool.cuts | Preview inferred pauses and repeated material | pjTranscriptCuts TranscriptCuts.select.pauses TranscriptCuts.select.restarts TranscriptCuts.run.preview
direct tool.cut_transcript_segments | Select a numbered transcript passage to remove | TranscriptCuts.select.remove
direct tool.undo_cuts | Restore cut transcript source | pjUndoCuts
manual | Reuse existing transcript draft | TranscriptCuts.reuse
direct tool.review/1 | Check recording quality | RecordingReview.check
direct ui.identify_recording_speakers | Identify speakers | RecordingReview.check.item
direct ui.select_passage_repair_scope | Set passage repair scope | RecordingReview.scope.passage
direct ui.select_speaker_repair_scope | Set speaker repair scope | RecordingReview.scope.speaker
manual | Review decisions in the current recording | RecordingReview.commit.apply RecordingReview.commit.undo RecordingReview.kept.add RecordingReview.kept.delete
direct ui.stop_recording_scan | Stop recording scan | RecordingReview.stop
manual | Navigate recording findings | RecordingReview.select RecordingReview.position RecordingReview.emit.timeline ReviewPassages.page ReviewPassages.position
manual | Listen and refine transcript draft | TranscriptCuts.change TranscriptCuts.clearSelection TranscriptCuts.keep TranscriptCuts.listen TranscriptCuts.listen.after TranscriptCuts.listen.before TranscriptCuts.page
manual | Approve transcript draft | TranscriptCuts.run.apply
manual | Draft word selection and playback | Recording.edit.all Recording.edit.pick Recording.edit.form Recording.edit.play
manual | Draft form values | Choices.edit.set EditForm.edit.rate EditForm.edit.set EditForm.edit.set.sayFactor EditForm.edit.text EditForm.edit.text.text
manual | Draft form lifecycle | EditForm.edit.remove EditForm.edit.cancel EditForm.edit.commit Recording.edit.cancel Recording.edit.clear Recording.edit.remove Recording.edit.merge
manual | Recording editor code and instruction drafting | Recording.edit.mode Recording.edit.code Recording.edit.note Recording.edit.plan
manual | Check for signed desktop updates and choose automatic checks or previews | AppUpdates.send AppUpdates.toggle.automatic AppUpdates.toggle.preview mac.checkForAppUpdates
manual | Approve downloading the optional Mac AI tools | mac.downloadAI
manual | Expand supporting material and options | VoiceAudition.expanded Recording.edit.expand.showHelp Recording.edit.expand.showIns Recording.edit.expand.showTakes Settings.edit.expand.showSet
manual | Editor-specific sampler parameters | Recording.edit.clean Settings.display Settings.edit.opt Settings.edit.opt.num_steps Settings.edit.opt.ode_method Settings.edit.opt.seed Settings.edit.opt.use_xvector Settings.edit.reset
manual | Audition and approve current local recording draft | #edgo #edprev Recording.edit.remake Recording.edit.discard

[Review]
direct ui.toggle_script_issues | Toggle inline chapter review | ScriptFindings.toggle
direct tool.review | Check chapter performances | reviewChapter ScriptFindings.check ReviewInbox.start
direct ui.check_changed_lines | Check changed lines only | ReviewInbox.start.true
direct tool.review/1 | Check timeline output | OutputReview.check
direct tool.repair | Preview targeted fix on a selected line | FindingActions.act.preview
direct ui.check_selected_recording | Inspect selected take | LineInspector.action.review listenDecision.review
direct ui.compare_performances | Compare performance candidates | LineInspector.action.compare listenDecision.compare
direct tool.preview_repairs ui.preview_selected_repairs | Compare selected repairs | ReviewInbox.compare
direct tool.repair ui.estimate_performance | Estimate and audition replacement performance | TakeReview.submit.estimate TakeReview.submit.preview
direct tool.remember_direction_note | Save a character note | BookMemory.submit.save
direct tool.stop_direction_note | Stop an inherited character note | BookMemory.submit.stop
direct tool.restore_direction_note | Restore manual note edit | BookMemory.submit.undo
direct tool.read_direction_notes | Read active direction notes | listenDecision.notes LineInspector.action.notes
direct tool.set_review_pace | Change review pacing targets | PaceTargets.updatePace
direct ui.ignore_line_finding | Ignore or reopen selected finding | FindingActions.act.ignore
direct tool.forget_review | Remove review reports | ReviewInbox.forget
manual | Retain a human-reviewed result | ReviewInbox.keep
direct tool.compare_output | Change output comparison references | OutputReview.reference OutputReview.source OutputReview.choose
manual | Human feedback and comparison consent | LineInspector.action.accept LineInspector.action.reject CompareTakes.reset CompareTakes.reveal CompareTakes.status CompareTakes.submit
manual | Human approval and rollback of an audition | RepairQueue.commit RepairUndo.reopen TakeReview.submit.select ReviewEvidence.emit.score OutputReview.commitScore.undo
manual | Navigate chapter results | ChapterReview.active ChapterReview.listen ChapterReview.open ChapterReview.limit ChapterReview.stop ScriptFindings.jump ScriptFindings.limit ScriptFindings.listen
direct ui.stop_chapter_check | Stop chapter checks | ReviewInbox.stop
manual | Select and navigate review results | ReviewInbox.filter ReviewInbox.selected ReviewInbox.toggle ReviewInbox.audition ReviewInbox.open ReviewInbox.script ReviewInbox.visit ReviewInbox.limit ReviewInbox.emit.recording
manual | Select a proposed repair path | FindingActions.act.assistant FindingActions.act.manual
manual | Audition selected review evidence | RepairQueue.at RepairQueue.alternative.seek RepairQueue.original.seek ReviewApproach.$emit.play ReviewEvidence.emit.play ReviewEvidence.emit.timeline ReviewEvidence.playSample ReviewEvidence.seek
manual | Scrub or stop local playback | TakeAudio.pause TakeAudio.scrub TakeAudio.seek ContextAudition.play LineInspector.player.seek TakeReview.seek TakeReview.stop TakeReview.leave
manual | Review source view refresh and navigation | OutputReview.cancel OutputReview.emit.recording OutputReview.reload
manual | Edit memory form | BookMemory.copyEarlier BookMemory.edit BookMemory.reset BookMemory.visibleNotes

[Voices]
direct tool.casting_pool | Configure casting and available voices | #speakersbtn mac.speakersbtn openSpeakers setPool
direct tool.recast_speakers | Recast speakers | #recastbtn #recastallbtn
guided tool.capture_voice | Record a voice | #recbtn #recvoice2 #recvoicebtn #mrec openAdd.record StartChapter.action.recvoice2 mac.recvoice2
guided tool.capture_voice | Add voice from files | #addvoice2 #addbtn #addfiles #mfiles openAdd.files StartChapter.action.addvoice2 mac.addvoice2
direct tool.design_voice/1 | Design a new voice | #designbtn #designvoice2 #dsform openDesign
direct tool.voice | Audition a voice | VoiceAudition.generate references.button lines.audition
direct tool.voice_references | Inspect saved references | Cast.editor.refs openRefs
direct tool.voice_reference | Choose or hide a library reference | useRef removeRef restoreRefs
direct tool.voice_preset | Choose model preset | setPreset references.select
direct tool.new_bank | Create a bank | #bank-new #newbankform
direct tool.switch_bank | Switch bank | #bank
direct tool.set_narrator | Set default narrator | #narr
direct tool.restore_voices | Restore hidden voices | restoreVoices
direct tool.inspect_voice_bank | Bank actions | #bankmenubtn mac.bankmenubtn
guided tool.bank_archive | Import voice bank | #bank-load #bank-file StartChapter.action.bank-file
guided tool.bank_archive | Save voice bank | #bank-save
guided tool.delete_bank | Delete voice bank | #bank-del
guided tool.build_voice_bank | Build bank from recordings | #bank-build #buildfiles #buildform
guided tool.voice_extraction | Cancel or resume voice extraction | cancelBuild continueBuild discardBuild
guided tool.starter_voices | Install starter voices | starterVoices StartChapter.editor.starters
guided tool.remove_voice | Remove voice | Cast.editor.remove
direct ui.play_voice_sample | Hear saved voice sample | Cast.editor.sample
direct ui.hear_voice_preset | Audition preset | hearPreset
manual | Audition references already open in inspector | playUrl
manual | Author and refine voice form | #dsdesc #dssuggest dsSetTimbre dynamic.set
manual | Microphone takes and final recording consent | #multi #addform dropTake
manual | Reference and sample dialog controls | #mmoods VoiceAudition.text VoiceAudition.jump.reference VoiceAudition.jump.sample

[Models]
direct tool.model_activity | Show activity | #activitybtn
direct tool.model_settings | Open model settings | #setupbtn ModelRow.emit.roles LocalModelRow.emit.roles ModelRow.emit.managePlugin Plugins.emit.viewModel App.editor.models mac.Models openSetup openSetup.listening openSetup.designing openSetup.editing Recording.edit.setup
direct tool.models tool.switch_model | Select a model | #m-llm #m-speech #m-assistant #m-reviewer AssistantModel.choose ChatHub.use
manual | Ask the local agent to interpret public model metadata or a model card's recommended settings | MetadataAdvice.inspect ModelOptions.inspect
manual | Filter visible Hub results by compatibility without changing the install request | ChatHub.compatible ChatHub.model.compatible ModelSearch.compatible ModelSearch.model.compatible
manual | Search for models and review revisions and licenses before download | ChatHub.clear ChatHub.changeTask ChatHub.resetResults ChatHub.model.target ChatHub.model.query ChatHub.download ChatHub.more ChatHub.search ChatHub.search.singing ChatHub.stop
manual | Test a local chat model with one short request without running tools | LocalModelRow.testModel
manual | Choose a local runtime in Model Library, open a compatible version in Settings or start setup | ChatHub.chooseRuntime ChatHub.setupRuntime ChatHub.openOffer LocalModelRow.emit.setup ModelRow.emit.setupRuntime
manual | Inspect installed versions, check for updates and choose a release channel, version or commit | Runtimes.advanced Runtimes.picked Runtimes.check Runtimes.checkAll Runtimes.channel Runtimes.candidate Runtimes.commit Runtimes.model.commit[r.id]
manual | Users control installation, validation, switching, pinning, rollback and removal of shared runtime versions | Runtimes.recommended Runtimes.installChosen Runtimes.act Runtimes.remove Runtimes.uninstall
manual | App settings, language and conversation memory | App.openPreferences Assistant.openPreferences SettingsNavigation.navigate #speech-settings GeneralSettings.language GeneralSettings.model.turns
manual | Personal model defaults, project overrides and saved presets | AssistantModel.chooseEffort AssistantModel.emit.tune ModelOptions.applyRecommendations ModelOptions.change ModelOptions.deletePreset ModelOptions.load ModelOptions.loadPreset ModelOptions.making ModelOptions.model.presetName ModelOptions.open ModelOptions.removing ModelOptions.reset ModelOptions.save ModelOptions.select ModelOptions.selectValue ModelOptions.storePreset Models.reveal
manual | Enter a new local model folder | AssistantModel.model.address AssistantModel.useFolder
manual | Trust a workspace hooks file: runs the user's own commands, so only a person decides after reading it | AssistantHooks.trust
manual | Set the assistant's resource limits: the model has no tool that changes its own budgets | AssistantLimits.model.draft[budget] AssistantLimits.save
manual | Choose how a new assistant chat starts (Draft renders without a click): the user's own approval preference, never set by the assistant | AssistantMode.model.drafts
manual | Let the Director's local model translate (Settings › AI models): the user's own opt-in, never set by the assistant; dedicated translators and policy still decide | Models.selection.translateLocally
manual | Show another size of one model or a task's folded alternatives in Model Library: changes only what the library shows | Models.pick Models.toggle ModelRow.open LocalModelRow.open Models.showAdd
manual | Choose a remote model source or inspect a previous download before reinstalling | Models.togglePanel.discover Models.reinstall
manual | Local filesystem access requires the user to choose a folder and confirm the model or role | Models.togglePanel.importing LocalImport.model.target LocalImport.model.path LocalImport.path LocalImport.submit LocalImport.emit.show ChatHub.localImportRequest ModelSearch.localFiles NarratorSetup.localFiles FolderField.browse FolderField.emit.submit FolderField.model.path LocalImport.model.language LocalImport.model.name LocalImport.model.role LocalImport.selectRevision LocalImport.useFiles LocalImport.cancel
manual | The user tests a local checkpoint, restores its location or removes the registration without deleting the original files | ExternalModel.cancel ExternalModel.model.folder ExternalModel.openForm ExternalModel.openForm.detach ExternalModel.openForm.locate ExternalModel.run ExternalModel.run.locate ExternalModel.run.transcription ExternalModel.run.recheck ExternalModel.run.refresh ExternalModel.run.test
manual | Compare narrator memory estimates, choose a voice model and review its licence before downloading | Models.api.chooseNarrator NarratorSetup.accepted NarratorSetup.go NarratorSetup.load NarratorSetup.model.accepted NarratorSetup.model.picked NarratorSetup.more NarratorSetup.skip
manual | The user selects a trusted local speech server port and connects or disconnects it | LocalServer.model.port LocalServer.save LocalServer.connect
manual | Review cached or interrupted downloads and confirm removal of local files | Models.cleanup ModelFiles.storage.remove Models.storage.remove
guided tool.online_model_search tool.model_setup | Search online and install models | #hubform plans.splitSetup findModel Models.api.find ModelSearch.api.task ModelSearch.api.add ModelRow.api.setup Plugins.commands.setup dynamic.onclick
direct tool.search_models | Refresh or search local models by name or installation state | Models.model.query Models.refresh
direct tool.inspect_model | Inspect declared licence and project eligibility | ModelRow.api.licence
direct tool.preview_narration tool.switch_model | Preview model narration | SpeechPreview.generate ModelRow.narrate
guided tool.add_plugin | Add plugin | #padir #pazip #pago Plugins.commands.addPlugin
manual | Browse community listings and explicitly review a release or a trusted public link before installing | #palink #palinkform Plugins.refresh Plugins.model.query Plugins.review Plugins.switchSource
guided tool.model_setup | Stop setup or remove a plugin after confirmation | ModelRow.api.stop Plugins.commands.stop Plugins.commands.remove
direct ui.unload_models | Unload models | #unload #unload2
direct tool.generation_settings | Adjust idle timeout | #m-idle
direct tool.generation_settings | Change batch and reference sizes | #m-batch #m-refs
direct tool.generation_settings | Set global direction strength | #m-strength
guided tool.direction_mode tool.switch_model | Set global direction mode | #m-direct
manual | License acceptance and account retry | #pldownload #plhfagain

[Exports]
direct tool.export | Export chapter | #export MixDesk.production.exportChapter mac.export bookExport
direct tool.export | Export timeline | #pj-wav #pj-mp3
direct tool.export | Project export options | #pjexport
direct ui.open_exports | Open export history | #tab-exports
direct tool.audition_export | Audition exported artifact (30 seconds at a time) | Exports.api.play Exports.api.seek
direct tool.open_export | Open or reveal an export | Exports.api.reveal Exports.api.open exDo.reveal exDo.open exOpen
direct tool.reexport_chapter | Re-export stale output | Exports.api.again
direct tool.rename_export | Rename exported file | Exports.api.rename exDo.rename
direct tool.delete_export | Delete exported file | exDo.delete
manual | Filter and browse exports | #exsearch Exports.api.fold Exports.api.menu

[Shell]
direct ui.show_keyboard_shortcuts | Keyboard shortcuts | App.editor.keys mac.KeyboardShortcuts
direct ui.toggle_inspector | Toggle inspector | #inspbtn #pjinspbtn mac.ShoworHideInspector
direct ui.review_output | Show review output | Workspace.output.true
direct ui.review_issues | Show review issues | Workspace.output.false
direct ui.toggle_sidebar | Toggle sidebar | #sidebtn #sidebtn3 #sidebtn4 mac.ShoworHideSidebar
direct ui.change_language | Change application language | setLang
direct ui.show_script ui.show_timeline ui.show_review | Switch workspace with tab bar | Workspace.change
manual | Fill or dismiss action form and request preview | ActionForm.append ActionForm.emit.back ActionForm.emit.decline ActionForm.model.message ActionForm.set ActionForm.steps.splice ActionForm.submit
manual | Command palette lifecycle | Commands.modal.close Commands.open Commands.toggleMode Commands.item.run Commands.results
manual | Browse and manage local conversations and choose their retention | Assistant.toggleHistory ChatHistory.cancel ChatHistory.choice ChatHistory.emit.back ChatHistory.emit.resume ChatHistory.load ChatHistory.model.choice ChatHistory.model.query ChatHistory.model.title ChatHistory.openChat ChatHistory.reading ChatHistory.remove ChatHistory.rename ChatHistory.update.delete ChatHistory.update.flag ChatHistory.update.rename ChatHistory.update.retention ChatHistory.view
manual | Compose or dismiss a request, or answer an assistant question | Assistant.toggle Assistant.$event.preventDefault Assistant.askSelection Assistant.choice Assistant.close Assistant.example Assistant.fresh Assistant.more Assistant.send Assistant.submit Suggestions.emit.choose Assistant.retry
manual | Edit, redirect, send or remove a queued request | QueuedMessages.$emit.edit QueuedMessages.$emit.remove QueuedMessages.$emit.retarget QueuedMessages.$emit.send QueuedMessages.$emit.steer
manual | Expand activity details or scroll to the latest message | ActivityRow.open ActivitySummary.open Assistant.toLatest
manual | Attach or remove local files, selections and voices | Assistant.attachments.error Assistant.attachments.remove AttachmentPicker.chooseFiles AttachmentPicker.mode AttachmentPicker.model.query AttachmentPicker.pin AttachmentPicker.selected AttachmentPicker.voices
manual | Choose scope before asking | Assistant.openSelection Assistant.selectSpan Assistant.detachSelection EditWithAI.mode EditWithAI.close EditWithAI.submit menu.assistant
manual | Choose this chat's assistant mode (Plan, Interactive, Autonomous): it decides which tier asks, so only the user switches it | Assistant.model.mode
manual | Review a proposed plan: approve it (applies nothing), revise it in the composer, or cancel it | Assistant.approvePlan Assistant.focus Assistant.cancelPlan
manual | Pause, resume or stop the chat's goal: only the user resumes a goal they paused, and a goal round never approves anything | Assistant.goalControl.pause Assistant.goalControl.resume Assistant.goalControl.stop
manual | Approve chapter subagents' drafts one chapter at a time or all together, or undo one chapter: Approve all is the same single approvals in order, each chapter keeps its own result and Undo, and a preview still asks before it is applied | Assistant.approveDraft Assistant.approveAllDrafts Assistant.undoDraft
manual | Browse, audition and approve assistant proposals | AuditionPlayer.choose AuditionPlayer.load ResultList.start Assistant.act.confirm Assistant.act.plan Assistant.act.advance Assistant.act.resume Assistant.act.switch Assistant.act.undo Assistant.undoControl Assistant.dismiss Assistant.invoke Assistant.check Assistant.stopRequest Assistant.jump Assistant.downloadSubtitles
manual | Alert acceptance and local dialog dismissal | #alertyes #alertno #tplcancel #newprojcancel #licdone #intentcancel #inspclose #keysclose actions.d #bankmenu
manual | Close book and performance dialogs | #bk-done #pk-cancel #edclose #edx BookMemory.dialog.close ChapterReview.dialog.close ScriptFindings.close CompareTakes.dialog.close TakeReview.close
manual | Close project and review dialogs | #splitcancel #plancancel #planclose #plandone #savecancel RepairQueue.close SceneCopy.close SceneScore.close TranscriptCuts.sheet.close
manual | Close model and voice dialogs | #hubdone #pacancel #plcancel #setupdone #addcancel #build-close #newbankcancel #spkdone #mclose #dscancel VoiceAudition.dialog.close

[Mac and Finder]
manual | macOS application lifecycle | mac.NSApplication.hide mac.NSApplication.hideOtherApplications mac.NSApplication.orderFrontStandardAboutPanel mac.NSApplication.terminate mac.NSApplication.unhideAllApplications mac.NSApplication.arrangeInFront
manual | macOS text editing and clipboard | mac.NSText.copy mac.NSText.cut mac.NSText.delete mac.NSText.paste mac.NSText.selectAll mac.NSTextView.pasteAsPlainText mac.redo mac.undo
manual | macOS window controls and zoom | mac.NSWindow.performClose mac.NSWindow.performMiniaturize mac.NSWindow.performZoom mac.NSWindow.toggleFullScreen mac.actualSize mac.document mac.zoomIn mac.zoomOut
manual | Native app settings, diagnostics and browser | mac.openHelp mac.openInBrowser mac.openLog mac.reloadPage mac.showSettings
manual | Open command palette or AI Kakapo | mac.ShoworHideAIKakapo mac.StudioActions Assistant.commands.open
manual | Finder service activation and file grants | mac.chooseFiles mac.setupFileService finder.editWithKakapo
manual | Finder assistant request and retry lifecycle | finder.cancel finder.preview finder.refresh finder.retry finder.keepPreview files.preview files.poll files.cancel files.retry files.discard
manual | Finder selection and preview playback | finder.select finder.nextIssue finder.listen finder.showStudio files.audio
manual | Native output destination and handoff | finder.chooseDirectory finder.openInStudio finder.reveal finder.saveAs files.save files.open_in_studio
```


```actions
[Form fields]
manual | Command and chat input before submission | Commands.model.query Assistant.model.draft Assistant.model.choice Assistant.model.first Assistant.model.last EditWithAI.model.start EditWithAI.model.end EditWithAI.model.message
manual | Search, filters, selection and sort order | ChapterTools.model.query Exports.model.stale Exports.model.sort Cast.model.query
manual | Human performance preferences | CompareTakes.model.index CompareTakes.model.rating CompareTakes.model.reason
manual | Edit character memory draft | BookMemory.model.speaker BookMemory.model.kind BookMemory.model.subject BookMemory.model.draft
manual | Select support clip and individual repairs | TakeReview.model.supportId RepairQueue.model.picked RecordingReview.model.position
manual | Audition input text and subject | SpeechPreview.model.voice SpeechPreview.model.text VoiceAudition.model.text
manual | Draft selection for scene copy | SceneCopy.model.first SceneCopy.model.last SceneCopy.model.spatial
manual | Edit parameters in score dialog | SceneScore.model.mood SceneScore.model.setting SceneScore.model.clear SceneScore.model.effect SceneScore.model.anchor SceneScore.model.balance SceneScore.model.align
manual | Mirror existing preview and inline controls | MixDesk.model.rate Workspace.model.inline
manual | Filter transcript suggestions | TranscriptCuts.model.query TranscriptCuts.model.hintsOnly TranscriptCuts.model.chosenOnly TranscriptCuts.model.checked
manual | Define output evaluation brief | OutputReview.model.workflow OutputReview.model.target OutputReview.model.brief.approach_from OutputReview.model.brief.source_text OutputReview.model.brief.translation OutputReview.model.brief.script
manual | Set optional review targets | OutputReview.model.brief.duration_s OutputReview.model.brief.cue_s OutputReview.model.brief.target_lufs OutputReview.model.brief.speakers OutputReview.model.brief.music_break_clip
manual | Enter optional review context | OutputReview.model.brief.brief OutputReview.model.brief.terms OutputReview.model.brief.whisper OutputReview.model.brief.mood OutputReview.model.brief.min_rate OutputReview.model.brief.side
```
