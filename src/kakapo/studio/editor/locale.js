// ---- the interface language, English or Simplified Chinese. A key is the English text, with {name} for what is filled in;
// the zh table is the JSON block #i18n (with its glossary above it). Static markup is marked: data-i18n (its text),
// data-i18n-html, data-i18n-title, data-i18n-placeholder, data-i18n-aria; everything built here goes through t.
const I18N = JSON.parse($("i18n").textContent);
let LANG = pref("lang") || ((navigator.language || "").toLowerCase().startsWith("zh") ? "zh" : "en");
if (!I18N.languages[LANG]) LANG = "en";
const MAC = /Mac|iPhone|iPad/.test(navigator.platform);
// texts name the Mac's keys; elsewhere the same shortcut is shown with the keys it has there (shortcuts.js)
const PC_KEYS = {"⌃⌘S": "Ctrl+B", "⌃⌘I": "Ctrl+I", "⌘↩": "Ctrl+Enter"};
const keyNames = s => MAC ? s : s.replace(/⌃⌘S|⌃⌘I|⌘↩/g, k => PC_KEYS[k]);
const MISSING = new Set();  // keys without a zh entry (a test keeps this empty)
function t(key, p) {  // a key "context|Text" is shown as Text in English (the same English word, two meanings in Chinese)
  let s = key.includes("|") ? key.slice(key.indexOf("|") + 1) : key;
  if (LANG === "zh") { const z = I18N.zh[key]; if (z != null) s = z; else MISSING.add(key); }
  s = keyNames(s);
  return p == null ? s : s.replace(/\{(\w+)\}/g, (m, k, at) => {
    if (p[k] == null) return m;
    let v = String(p[k]);  // Chinese: a space between a Chinese character and a Latin word or number put next to it
    if (LANG === "zh" && v) { if (HAN.test(s[at - 1] || "") && LATIN.test(v[0])) v = " " + v; if (HAN.test(s[at + m.length] || "") && LATIN.test(v.at(-1))) v += " "; }
    return v;
  });
}
const HAN = /\p{Script=Han}/u, LATIN = /[A-Za-z0-9]/;
const N_ = key => key;  // marks a key that is stored and translated where it is shown
const tn = (n, one, many, p) => t(n === 1 ? one : many, {...p, n});  // "1 line" / "{n} lines"
const tj = a => a.join(t(", "));  // a list of names
const tand = a => a.length < 2 ? a.join("") : tj(a.slice(0, -1)) + t(" and ") + a[a.length - 1];  // "A, B and C"
// what the server says for display (errors, progress stages) is English; known messages are translated here, by patterns
// where they hold names or numbers ({1}, {2}: the groups); any other message is shown as it is
const srv = (re, key) => [new RegExp("^" + re + "$", "s"), key];
const SRV = [
  srv("The plugin download returned HTTP (\\d+)\\. Check the link or add a local ZIP\\.", "The plugin download returned HTTP {1}. Check the link or add a local ZIP."),
  srv("Listen for (.+)\\. The emotion model leaned toward (.+)\\.", "Listen for {1}. The emotion model leaned toward {2}."),
  srv("Check the review request field (.+)\\.", "Check the review request field {1}."),
  srv("This workflow cannot check (.+)\\.", "This workflow cannot check {1}."),
  srv("The plugin is larger than (\\d+ MB); nothing was added\\. Leave out its weights: set-up downloads them\\.", "The plugin is larger than {1}; nothing was added. Leave out its weights: set-up downloads them."),
  srv("The plugin holds more than (\\d+) files; nothing was added\\.", "The plugin holds more than {1} files; nothing was added."),
  srv("The upload names a path that leads out of the plugin folder \\((.*)\\); nothing was added\\.", "The upload names a path that leads out of the plugin folder ({1}); nothing was added."),
  srv("The upload names (.+) twice; nothing was added\\.", "The upload names {1} twice; nothing was added."),
  srv("The \\.zip holds (.+), which is a link; nothing was added\\. Zip the files themselves\\.", "The .zip holds {1}, which is a link; nothing was added. Zip the files themselves."),
  srv("The \\.zip holds (.+), which is not a file or a folder; nothing was added\\. Zip the files themselves\\.", "The .zip holds {1}, which is not a file or a folder; nothing was added. Zip the files themselves."),
  srv("(.+) is already installed; adding this copy replaces it\\.", "{1} is already installed; adding this copy replaces it."),
  srv("(.+) is bundled with the studio; it cannot be installed over\\.", "{1} is bundled with the studio; it cannot be installed over."),
  srv("downloading (.+)", "downloading {1}"), srv("looking for (.+) on this computer", "looking for {1} on this computer"),  // a set-up's stages
  srv("checking (.+) and downloading what is missing", "checking {1} and downloading what is missing"),
  srv("Converting the weights of (.+?) failed: (.+)", "Converting the weights of {1} failed: {2}"),
  srv("designing (.+)", "designing {1}"), srv("mood clips of (.+)", "mood clips of {1}"),
  srv("(happy|sad|angry|fearful|disgusted|surprised) clip (\\d+) of (\\d+)", "{1} clip {2} of {3}"),
  srv("generation failed: (.+)", "generation failed: {1}"), srv("editing failed: (.+)", "editing failed: {1}"),
  srv("the voice bank (.+) is being built and uses the GPU; wait for it or cancel it", "the voice bank {1} is being built and uses the GPU; wait for it or cancel it"),
  srv("the voice bank (.+) is being built; wait for it or cancel it", "the voice bank {1} is being built; wait for it or cancel it"),
  srv("add 1 to (\\d+) recordings at once", "add 1 to {1} recordings at once"),
  srv("(.+): not an audio file that can be read", "{1}: not an audio file that can be read"), srv("(.+): too short", "{1}: too short"),
  srv("clip is ([\\d.]+)s; a reference clip must be 3-10 s long", "clip is {1}s; a reference clip must be 3-10 s long"),
  srv("these speakers were found for the bank (.+); switch back to it first", "these speakers were found for the bank {1}; switch back to it first"),
  srv("no such folder: (.+)", "no such folder: {1}"), srv("no chapter (.+)", "no chapter {1}"),
  srv("a line's request is not valid: (.+)", "a line's request is not valid: {1}"),
  srv("(\\d+) lines have no audio yet \\(first: line (\\d+)\\)", "{1} lines have no audio yet (first: line {2})"),
  srv("the speech model (.+) is not installed", "the speech model {1} is not installed"),
  srv("no model (.+)", "no model {1}"),
  srv("there is no chat model in (.+): download one under Models, or put a model's folder there", "there is no chat model in {1}: download one under Models, or put a model's folder there"),
  srv("(.+) is not a chat model's folder", "{1} is not a chat model's folder"),
  srv("the chat model needs the Python packages (.+): run scripts/install.sh again", "the chat model needs the Python packages {1}: run scripts/install.sh again"),
  srv("no such file: (.+)", "no such file: {1}"), srv("there is already a bank named (.+)", "there is already a bank named {1}"),
  srv("no build named (.+) to continue: give the recordings", "no build named {1} to continue: give the recordings"),
  srv("no reference clip for voice '(.+)'", "no reference clip for voice {1}"),
  srv("(.+) is being installed", "{1} is being installed"),
  srv("setting up the (.+) environment", "setting up the {1} environment"),
  srv("the description is longer than (\\d+) characters", "the description is longer than {1} characters"),
  srv("two edits overlap \\((\\w+) and (\\w+) on “(.*)”\\); edits cannot be inside each other", "two edits overlap ({1} and {2} on “{3}”); edits cannot be inside each other"),
  srv("a (\\w+) cannot be inside the words of a (\\w+) edit", "a {1} cannot be inside the words of a {2} edit"),
  srv("two (\\w+) edits on the same words \\(“(.*)”\\): change the first one instead", "two {1} edits on the same words (“{2}”): change the first one instead"),
  srv("these edits need (\\d+) passes over the recording; at most (\\d+) keep the voice \\(fewer edits on the same words\\)", "these edits need {1} passes over the recording; at most {2} keep the voice (fewer edits on the same words)"),
  srv("how the new words are said needs one more pass; at most (\\d+) keep the voice \\(fewer edits on the same words\\)", "how the new words are said needs one more pass; at most {1} keep the voice (fewer edits on the same words)"),
  srv("not a tag the model reads: (.+)", "not a tag the model reads: {1}"),
  srv("at most (\\d+) passes \\(one instruction per line\\)", "at most {1} passes (one instruction per line)"),
  srv("line (\\d+): (.+?)( \\(this line reads the new words of the line above\\))?", "line {1}: {2}{3}"),
  srv(" \\(this line reads the new words of the line above\\)", " (this line reads the new words of the line above)"),
  srv("(.+) \\(pass (\\d+) of (\\d+)\\)", "{1} (pass {2} of {3})"),
  srv("generating (\\d+)/(\\d+)", "generating {1}/{2}"), srv("editing, pass (\\d+) of (\\d+)", "editing, pass {1} of {2}"),
  srv("(\\d+) file\\(s\\)", "{1} file(s)"), srv("(\\d+) file\\(s\\), ([\\d.]+) min", "{1} file(s), {2} min"),
  srv("finding sentences and pauses \\(a quiet recording was made (\\d+) dB louder\\)", "finding sentences and pauses (a quiet recording was made {1} dB louder)"),
  srv("(\\d+) stretches found: choosing the (\\d+) best recorded across the voice's pace and pitch", "{1} stretches found: choosing the {2} best recorded across the voice's pace and pitch"),
  srv("(\\d+) clips", "{1} clips"), srv("(\\d+) clips: typicality, quality, pace, pitch", "{1} clips: typicality, quality, pace, pitch"),
  srv("([\\d.]+) min of audio", "{1} min of audio"), srv("(\\d+) speaker\\(s\\)", "{1} speaker(s)"),
  srv("(.+) \\((\\d+) of (\\d+)\\)", "{1} ({2} of {3})"),
  srv("(.+) could not start here: choose another speech model under Models", "{1} could not start here: choose another speech model under Models"),
  srv("(.+) needs (\\S+), a system library: install it \\(on Ubuntu or Debian: (sudo apt install \\S+)\\), then restart Kakapo", "{1} needs {2}, a system library: install it (on Ubuntu or Debian: {3}), then restart Kakapo"),
  srv("casting (.+)", "casting {1}"), srv("(\\d+) lines to generate", "{1} lines to generate"),
  // a bank build's step that stopped (pipeline/buildbank.py): its label, and the step's own sentence (below) inside
  srv("(.+?): (\\S+) stopped with exit code (-?\\d+): (.*)", "{1}: {2} stopped with exit code {3}: {4}"),
  // a step no plugin makes here (services/steps.py sentence); the command is one group, so its step is not translated
  srv("(.+?) needs (.+), which is not set up here: set it up under Models, or choose another plugin for it with `(python -m kakapo\\.services\\.steps --set \\w+=<plugin id>)`\\.",
      "{1} needs {2}, which is not set up here: set it up under Models, or choose another plugin for it with `{3}`."),
  srv("(.+?) needs (.+), whose worker could not start here \\((.*)\\): set it up again under Models, or choose another plugin for it with `(python -m kakapo\\.services\\.steps --set \\w+=<plugin id>)`\\.",
      "{1} needs {2}, whose worker could not start here ({3}): set it up again under Models, or choose another plugin for it with `{4}`."),
  srv("(.+?) needs a model that is set up here, and none is: set one up under Models, or choose a plugin for it with `(python -m kakapo\\.services\\.steps --set \\w+=<plugin id>)`\\.",
      "{1} needs a model that is set up here, and none is: set one up under Models, or choose a plugin for it with `{2}`."),
  srv("(.+?) needs (\\S+), which (.+) does not serve: choose another plugin for it with `(python -m kakapo\\.services\\.steps --set \\w+=<plugin id>)`\\.",
      "{1} needs {2}, which {3} does not serve: choose another plugin for it with `{4}`."),
  srv("(.+) cannot be made here now\\.", "{1} cannot be made here now."),
];
// the server's own messages, word for word (errors, job stages and messages, model descriptions): translated when known
const SERVER_TEXT = new Set([
  "This take is no longer on the clip.", "Keep at least one take on the clip.", "No other take can play within this clip’s trim.",
  "The converted vocal is nearly silent. Try another reference or conversion model.",
  "No clear audio in the source vocal. Choose another preview start or a different clip.",
  "The preview is nearly silent. Choose Auto or a shorter voice reference.",
  "saving", "converting", "Split before the final fade.", "The project changed. Reload and try again.",
  "The proposed value is out of range.",
  "Choose an unlocked, untrimmed clip on an anchored track.",
  "Request a move, gain change or trim for a single clip.",
  "Provide one start time.",
  "Provide a trim range.",
  "The trim must leave part of the recording.",
  "The clip already has these settings.",
  "That clip is missing, locked or already trimmed.",
  "Name the clip to move as well as the timing reference.",
  "Multiple clips have this name. Use a clip ID.",
  "Timeline direction needs a loaded local Director and between 1 and 40 editable clips.",
  "Name a clip or select it on the timeline first.",
  "Ask to move, trim or adjust the level of a clip.",
  "The Director did not return a clip edit.",
  "The target is unclear. Name the clip to change.",
  "The proposed level does not match the requested change.",
  "The proposed timing, level or trim goes beyond the request.",
  "Missing clip edit.",
  "The project or proposed edit changed. Review a new plan before applying the edit.",
  "This edit can no longer be undone. Check the current timeline.",
  "The speech model has changed.",
  "The selected recording is unavailable.",
  "This take already has a different edit history. Choose it from the take list to review it.",
  "Compare the saved source words with the processed recording.",
  "Compare the changed audio with the source and check the edit history.",
  "Compare the saved captions with the expected words.",
  "The project changed. Check the refreshed output and run review again.",
  "A resampled take exceeded its expected duration.",
  "A take ended before its expected duration.",
  "Check the trim points before reviewing the mix.",
  "Choose a mix with playable tracks lasting up to 24 hours.",
  "Choose a nonempty mix of up to 24 hours.",
  "Choose a time in this recording.",
  "Choose mono or stereo source files between 8 and 192 kHz.",
  "Finish or mute incomplete tracks before reviewing the mix.",
  "The complete mix could not be saved for review.",
  "The mix contains invalid audio levels.",
  "The mix contains missing or unreadable audio.",
  "The mix could not be rendered for review.",
  "The resampled length differs from the timeline.",
  "This mix is too large for a single WAV. Choose a shorter section.",
  "This recording is unavailable.",
  "Update the audio resampler to review long mixes with different sample rates.",
  "Check the recording and try an undamaged source.",
  "Compare the quieter speaker with the adjacent turns before matching levels.",
  "Listen for steady electrical hum before filtering.",
  "Audio changed outside the approved cut boundaries.",
  "Check the apparent direction against the cue.",
  "Move the first steps to the requested side.",
  "Bring the footsteps toward the centre as they approach.",
  "Check the distance cue. The last steps should sound closer.",
  "Move the final step earlier to leave a short gap before speech.",
  "Bring the final step closer to the start of speech.",
  "Choose either a fixed position or approaching footsteps.",
  "Choose aligned footsteps and dialogue to hear them together.",
  "Check the unused time against the requested duration.",
  "Compare the first audible sound with the intended cue.",
  "Listen at the edit and adjust its fade.",
  "Listen in mono for cancellation between channels.",
  "Shorten the content or extend the available time.",
  "Use a stereo project for left or right placement.",
  "Adjust the mix to the requested loudness and check the peaks again.",
  "Lower the output level to leave room for peaks.",
  "Listen for words covered by other tracks.",
  "Sound drops out here. Compare with the original for lost speech.",
  "Listen for music under this line and adjust the score if needed.",
  "Leave more headroom in the mix before creating a music break.",
  "Leave more headroom in the mix before lowering music behind dialogue.",
  "Preview the quieter music again before saving.",
  "Choose a full mix with dialogue masking and no requested music break.",
  "The score edit could not be verified. The original mix is unchanged.",
  "The local Director could not read this scene. Choose the music yourself.",
  "Preview the music break again before saving.",
  "This audio already has a different origin. The music take was not changed.",
  "Choose a line and review the music break first.",
  "Choose the full mix to check for music under a line.",
  "Dialogue drops sharply when tracks play together. Check their phase.",
  "The limiter reduced a loud peak. Listen for pumping or distortion.",
  "The channels nearly cancel in the mono mix. Compare with the stereo source.",
  "The pan setting silences this clip. Check its position in the mix.",
  "Audition a faster reading and check the pauses.",
  "Check the empty transcript passage.",
  "Check the order and duration of these transcript segments.",
  "Compare the speaker labels to the expected cast.",
  "Confirm the required names and terminology.",
  "Confirm who is speaking here.",
  "The translation repeats the source. Confirm that this was intended.",
  "The trim crosses a transcript segment. Listen for a cut word.",
  "Verify quantities and dates. The written numbers changed.",
  "Check the source recording and restore an undamaged version if available.",
  "Choose a mono or stereo recording between 8 and 192 kHz.",
  "Choose a project with audio.",
  "Choose a shorter clip to review the fade.",
  "Choose mono or stereo clips for the mix.",
  "Finish or mute the missing tracks before reviewing the mix.",
  "The project changed. Refresh the list and review the current take.",
  "Unmute a track with audio before reviewing the mix.",
  "A project review is running. Try again when it finishes.",
  "Align the stem and its source on the timeline.",
  "Choose the output, its source or a reference to play.",
  "Compare the level with the previous performance.",
  "The review stopped.",
  "Unable to read this output. Check its audio and transcript.",
  "Choose a single clip for this workflow.",
  "Choose a single dry speech take for the whisper check.",
  "Choose a supported review workflow.",
  "Choose an independent recording to compare.",
  "Choose an independent source or voice reference outside the audible mix.",
  "This workflow does not compare a source.",
  "This workflow does not compare a voice reference.",
  "Compare the words before and after processing.",
  "Check for distortion. Reduce the synthesis level if the signal is overloaded.",
  "Check the silence against the script. Shorten only unintended gaps.",
  "Check whether the voice reference was spoken in place of the script or before it.",
  "Compare with a longer reference in the same style. A shout or whisper can change the score.",
  "The original was closer to this voice. Listen to all three and check the reference.",
  "Compare with the preceding line before matching levels.",
  "Listen at the mismatch and check pronunciation before changing the script.",
  "Listen for a possible switch to another voice in this chapter.",
  "Listen for a second reading of the whole line.",
  "Render a fresh take with the same voice and words.",
  "Shorten the translation or extend the available time.",
  "This reading is much shorter than the reference. Compare the pace before replacing it.",
  "Try a slower reading, keeping the same emotion.",
  "Listen for a click or an abrupt splice. Check the edit before adding a short crossfade.",
  "Listen for a contracted or expanded word.",
  "The second listener heard the script. Check this word by ear.",
  "The narration mentions laughter. Check whether the opening sound is a laugh.",
  "The characters may sound alike. Confirm the wording in context.",
  "Listen for distortion from flattened peaks. Lowering playback volume cannot restore lost detail.",
  "Listen for a pitched section in the requested whisper. Decide whether the contrast fits this line.",
  "The preceding narration describes a whisper. Listen for ordinary speech here.",
  "This character used a different voice earlier. Check the assignment.",
  "Listen for a level change within the same performance.",
  "This take does not clearly match the assigned voice. Check it against the cast.",
  "The narration calls for speed. This line is slower than the voice reference.",
  "The narration calls for a slow line. This reading is faster than the voice reference.",
  "The voice, clip or model changed. Reopen the voice and try again.",
  "Choose a local speech model that can use a reference clip.", "Type a short test sentence.",
  "Could not render or check this voice on this computer.", "The reference recording is missing. Choose another clip.",
  "The reference is silent or damaged. Choose another clip.",
  "Wait for the book job to finish before reviewing this chapter.",
  "Reopen the current take and check the voice and model settings.",
  "this speech model cannot use a second clip for a line", "set Voice clips to at least two or clear the second clip",
  "choose two available clips from this voice", "choose two different clips from this voice", "both clips need transcripts for this speech model",
  "Stereo position must be between -1 and 1.",
  "This comparison has changed.", "Could not use this comparison.", "Could not withdraw this comparison.",
  "The recording changed. Listen to the current take first.", "Check the decision and note length.",
  "Wait for the book job to finish before changing notes.", "The chapter or notes changed. Reopen direction notes.",
  "This edit can no longer be undone.", "Choose a named character or the narrator.", "Unknown chapter or note category.",
  "Use a short term or character name.", "Keep each direction note within 160 characters.",
  "The chapter changed. Reopen the scene selection.", "Wait for the chapter job to finish before creating a scene.",
  "Finish generating the selected lines before creating a scene.", "Choose 1 to 32 consecutive lines.",
  "Choose a scene between 2 and 90 seconds.", "Unknown chapter.",
  "This track is the chapter's lines; change them in the book.", "This chapter has no lines yet: split it first.",
  "This track is the chapter's lines; change them in Your own chapter.",
  "Only chapters of your own are added, renamed or deleted one by one.", "Your own chapter is not a book.",
  "Use a public HTTPS link to a GitHub repository or plugin ZIP.",
  "The plugin directory is invalid. Try again later or add a trusted ZIP.",
  "The plugin download exceeds the size limit.",
  "Could not download the plugin data. Check your connection or add a local ZIP.",
  "The plugin link redirects too many times.",
  "The plugin service returned invalid data.",
  "Choose the exact plugin ZIP from the GitHub release and paste its link.",
  "The listing changed. Refresh the marketplace and review it again.",
  "Provide a plugin link or choose a marketplace listing.",
  "The plugin ZIP does not match the registry checksum. Nothing was added.",
  "The plugin manifest does not match the listing. Nothing was added.",
  "Choose a plugin folder or a .zip of one.", "The file is not a .zip that can be read; nothing was added.", "The .zip is encrypted; nothing was added.",
  "There is no plugin.toml in the folder or the .zip, nor in the one folder inside it; choose the plugin's own folder.",
  "That plugin is no longer waiting to be added (it was added or cancelled, or chosen more than an hour ago); choose it again.",
  "That plugin is no longer waiting to be added.",
  "the chat model did not load",
  "cancelled", "the line's recording is gone; generate it again", "the editing model (dots.tts.edit) is not installed: set KAKAPO_DOTS_PYTHON",
  "that recording is gone; add it again", "speech recognition is not installed (the dots environment); type the words",
  "speech recognition took too long; type the words", "speech recognition failed; type the words", "a line and a note are needed",
  "the local LLM is not available; add the edits by hand", "this voice bank has no voices yet: add one first",
  "no speech model that designs voices is set up here yet: set one up under Models",
  "the director's words are for a speech model directed in words: choose one under Models",
  "this speech model is directed in words: the director writes words for each line (mode \"words\")",
  "generate every line first", "name and transcript are required", "another voice is being built; wait for it to finish",
  "give the voice a name (at most 40 characters)", "gender must be male or female, and age one of child, young, middle-aged or old",
  "choose at least one audio file", "no such upload", "no speakers are waiting to be named", "name at least one of the speakers that were found",
  "give each speaker a different name", "this bank has no such voice", "a line is being generated; stop it or wait", "no such voice bank",
  "the default bank cannot be deleted", "this bank has a narrator voice of its own", "this voice bank has no voices to save",
  "choose a new name for the bank: 1-40 letters, digits, spaces, dots, dashes or underscores", "choose the audiobook's audio files, or give a folder of them",
  "no unfinished build of that name", "no such book", "a job is running on this book; pause it first", "no such chapter",
  "a job is running on this chapter; pause it first", "a line is being generated; stop it or wait, then switch", "it is being installed; stop that first",
  "it is the speech model in use: choose another one under Models first", "it is the chat model in use: choose another one under Models first",
  "Reads the text: who says each line and how, casting, the director's words and edit plans. The small, fast one: it stays loaded beside any speech model.",
  "The same steps with a larger model: it names the speaker of a quoted line more often (80% against 70% on held-out books), and takes twice as long.",
  "the last chapter has no next chapter to join", "nothing to do: choose chapters and steps", "this job is already running or waiting",
  "paused: run it again to continue", "starting", "finished", "finding speakers and moods", "exporting the chapter", "split", "cast", "direct", "generate", "export", "design",
  "Breeze TTS 2 is not installed: install it under Models (Mac only; research and non-commercial use)", "describe the voice in a few words (at most 400 characters)",
  "a voice is being designed; wait for it to finish", "BreezeBlue Research and Non-Commercial License (weights and what they make)",
  "Makes a voice for a character from a description of it, when none of your voices fits. The voice is kept as clips like a recorded one, and its lines are spoken from them by the speech model. Research and non-commercial use only.",
  "a bank name is 1-40 letters, digits, spaces, dots, dashes or underscores",
  "this EPUB file is damaged (not a zip archive)", "this EPUB has no readable package file (META-INF/container.xml)",
  "this book is protected by DRM, so its text cannot be read. Use a DRM-free copy.", "this DOCX file is damaged", "this FB2 file is damaged",
  "this FB2 book has no text", "this file is not a PDF (it may be a web page saved under a .pdf name, or a broken download)",
  "PDF books need pdftotext (poppler: brew install poppler)", "this PDF is password-protected",
  "this PDF has no text layer (a scan): text recognition (OCR) is not supported. Use an EPUB or a PDF with text.",
  "this is not a Kindle book that can be read (KFX and Print Replica books are not supported); convert it to EPUB first",
  "this Kindle book is protected by DRM, so its text cannot be read. Use a DRM-free copy.",
  "Kindle books (MOBI, AZW, AZW3) need the `mobi` package or Calibre, and neither is installed; or convert the book to EPUB first",
  "this zip holds no book", "KFX Kindle books cannot be read; convert the book to EPUB first", "no text was found in this book",
  "speed must be a number", "speed must use steps of 0.01", "speed must be 0.55-0.99 (slower) or 1.01-1.95 (faster)", "an edit must be an object",
  "emotion level must be 1, 2 or 3", "pitch must be -9, -7, -5, +5, +7 or +9 semitones", "how the new words are said: an emotion, a description, a pitch or a speed",
  "pause: add (ins) or shorten (red)", "pause level must be 1, 2 or 3", "the line has no text", "the line's text contains markup the model would read as an edit",
  "two edits at the same place between words", "no edits yet", "tags cannot be inside other tags: one instruction never nests (stack edits as passes, one per line)",
  "the words outside the tags must be the line's own words; to change words use <sub targ=\"new\">old</sub>, <ins>new</ins> or <del>old</del>",
  "no instruction yet", "the note is empty", "the edit failed", "uv is needed to set up environments: run scripts/install.sh, or see https://docs.astral.sh/uv/",
  "making its environment", "installing its packages", "installing its package", "environment ready", "converting its weights", "weights ready", "starting the worker",
  "sharing its files with the other environments", "ready",
  "stopped", "downloading", "installed", "failed", "queued", "loading the model", "converting the model (first run only)", "generating",
  "loading the editing model", "editing", "done", "decode", "remove music", "level", "recognise", "cut", "choose", "words", "measure", "find the speakers", "samples",
  "finding sentences and pauses", "cutting clips at pauses", "saving the bank", "speech recognition", "finding the characters (LLM)", "choosing the voices",
  "removing background music", "checking the clips", "moods, quality and delivery", "how names are said", "voice cards (LLM)",
  "no direction: the voice's usual delivery", "typed by hand", "CC BY-NC 4.0 (non-commercial use only)", "MERaLiON Public Licence (MIT terms, with attribution)", "no licence stated by its authors",
  "Speaks the lines in a cloned voice, in Chinese or English. The studio's default speech model.",
  "The earlier IndexTTS: about 30% slower, tied with 2.5 in a blind test. Chinese and English.",
  "Speaks the lines and follows a description of the delivery in words (the director's \"words\" mode).",
  "Edits a recording from a note: emotion, pitch, speed, pauses or words, in the same voice.",
  "Hears recordings in Chinese, English and 28 other languages, with punctuation and the time of every word: the sentences of uploaded voices and audiobooks, and the words of a project's clips.",
  "Checks speech: hears each generated line exactly as said (a book's line check), picks a voice bank's clean clips, and gives every sentence and clip its voice print.",
  "Labels the mood of every sentence of an audiobook voice bank and of added voices.",
  "Removes background music from recordings before they become voices (Kimberley Jensen's vocal model).",
  "Tells the speakers of a conversation apart, so each becomes a voice.",
  "Scoring the moods of clips", "Finding who speaks when", "Recognising speech", "Removing background music",  // services/steps.py JOBS
  "Reading the text with the chat model", "Checking what speech says", "Making voiceprints", "Scoring recording quality", "Designing a voice",
  "Cannot locate the restart in the manuscript.",
  "Check the highlighted wording before saving.",
  "Choose a cut to hear.",
  "Choose a finished recording for a transcript edit.",
  "Choose a gap longer than 1.5 seconds.",
  "Choose existing transcript segments once each.",
  "Choose one edit per selected segment.",
  "Choose the last sentence to keep, before the end of the recording.",
  "Cut outside the source recording.",
  "No clear pause at this boundary. Adjust the cut manually.",
  "No room to smooth this cut.",
  "Preview these cuts before saving or listening.",
  "The recording ended unexpectedly.",
  "The recording is no longer available.",
  "The selected take changed. Open the transcript again.",
  "The transcript changed. Preview these cuts again.",
  "The transcript needs ordered, finite timestamps.",
  "These edits overlap. Choose one cut at this boundary.",
  "This cut would cross retained speech.",
  "This segment has no isolated repeated opening.",
  "Transcribe the selected take first.",
  "Transcribe the take with unique segment IDs first.",
  "Unable to read or save this recording.",
  "Unknown transcript action.",
  "Use the untrimmed take for this edit.",
  "Use trim for the start or end of a recording.",
  "Word alignment is uncertain.",
]);
const srvPart = x => MOOD_LABEL()[x] ?? ts(x ?? "");  // a part of a server message: a mood name, or more server text
function ts(m) {
  if (m == null || m === "" || LANG === "en") return m;
  m = String(m);
  if (SERVER_TEXT.has(m)) return t(m);
  for (const [re, key] of SRV) { const g = m.match(re); if (g) return t(key, g.map((x, k) => k ? srvPart(x) : x)); }
  return m;
}
const cap = s => s ? s[0].toUpperCase() + s.slice(1) : s;
function srvError(detail, fallback) { const e = new Error(ts(detail || fallback)); e.raw = detail || fallback; return e; }  // e.raw: the server's own words
function applyKeys() {  // static markup carries the Mac's keys; data-pc-keys holds the others, a space between two
  if (MAC) return;
  document.querySelectorAll("[data-pc-keys]").forEach(el => {
    const keys = el.dataset.pcKeys.split(" ");
    if (el.hasAttribute("aria-keyshortcuts")) el.setAttribute("aria-keyshortcuts", keys.join("+").replace("Ctrl", "Control"));
    else el.innerHTML = keys.map(k => `<kbd>${k}</kbd>`).join(" ");
  });
}
function applyStatic() {  // the marked static markup in the current language (keys are read once, from the English)
  document.documentElement.lang = LANG === "zh" ? "zh-CN" : "en";
  document.querySelectorAll("[data-i18n]").forEach(el => {
    const n = [...el.childNodes].find(x => x.nodeType === 3 && x.data.trim()); if (!n) return;
    el._i18n ??= n.data.trim(); n.data = n.data.match(/^\s*/)[0] + t(el._i18n) + n.data.match(/\s*$/)[0];
  });
  document.querySelectorAll("[data-i18n-html]").forEach(el => { el._i18nh ??= el.innerHTML.trim(); el.innerHTML = t(el._i18nh); });
  [["data-i18n-title", "title"], ["data-i18n-placeholder", "placeholder"], ["data-i18n-aria", "aria-label"]].forEach(([flag, attr]) =>
    document.querySelectorAll(`[${flag}]`).forEach(el => { const k = "_i18n_" + attr; el[k] ??= el.getAttribute(attr) || ""; el.setAttribute(attr, t(el[k])); }));
}
function renderLangSwitch() {
  $("langsw").innerHTML = Object.entries(I18N.languages).map(([k, name]) => `<button type="button" lang="${k === "zh" ? "zh-CN" : "en"}" aria-pressed="${k === LANG}" onclick="setLang('${k}')">${esc(name)}</button>`).join("");
  $("langsw").setAttribute("aria-label", t("Language"));
}
function setLang(l) { if (l === LANG || !I18N.languages[l]) return; LANG = l; pref("lang", l); relang(); }
function relang() {  // everything shown again in the new language; what you were doing stays as it was
  studioUI.refresh("all");
  applyStatic(); renderLangSwitch(); renderSide(); if (pjShown()) pjRender(); pjRelang();
  fileNames($("addfiles"), "addfilenames"); fileNames($("buildfiles"), "buildfilenames"); fillBasis($("addbasis")); fillBasis($("buildbasis"));
  if (!INFO) return;
  showStatus(STATUS || INFO.status); showDirectMode(); loadModels(); showTitle(); renderCast(); bhTextSum(); refreshTools();
  lines().forEach((l, i) => rowLabels(i)); render(); renderSide(); renderInspector();
  if (LAST_BUILD) showBuild(LAST_BUILD);
  if (ED) { edTitle(); renderEdit(); }
  if (exShown()) renderExports();
  if ($("setupsheet").open && PLUG.data) renderPlugins();
  nowPlaying(); markSources();
}
// every line has audio: Generate All makes them all again (the words models give a new take; IndexTTS would give the same)
const allMade = () => { const L = lines(); return vox() && L.length > 0 && L.every(l => l.res); };
function genAllTool() {  // Generate All, Stop while it runs, Regenerate All once every line has audio
  studioUI.refresh("chapter");
  const b = $("genall"), stop = BUSY === "generate" || MODE === "book" && bookJobHere(), again = !stop && allMade();
  setTool(b, stop ? t("Stop") : again ? t("Regenerate All") : t("Generate All"), stop ? "stop" : again ? "regen" : "wave");
  b.title = again ? t("Make every line again, as a new take (⌘↩)") : directFirst() ? t("Direct every line, then generate them (⌘↩)") : t("Generate every line that has no audio yet (⌘↩)");
}
async function askRegenAll() {  // every line a new take (the page counts it up, as Regenerate does for one line); false if not wanted
  const L = lines();
  if (!(await ask(tn(L.length, "Regenerate the line?", "Regenerate all {n} lines?"),
    MODE === "book" ? t("Every line is made again as a new take, and the chapter is exported again. The audio it has now is replaced.") : t("Every line is made again as a new take. The audio it has now is replaced."),
    t("Regenerate All")))) return false;
  L.forEach(l => { l.take = (l.take || 0) + 1; l.res = null; l.check = null; l.failed = null; });
  render(); return true;
}
function refreshTools() {  // the toolbar buttons that turn into Stop while their job runs
  genAllTool();
  setTool($("direct"), BUSY === "direct" ? (STOP ? t("Stopping…") : t("Stop")) : t("Direct"), BUSY === "direct" ? "stop" : "sparkles");
  setTool($("playall"), ...playAllLabel());
}
// mood names and direction levels are stored in English; these are their labels
const MOOD_LABEL = () => ({auto: t("auto"), neutral: t("neutral"), happy: t("happy"), angry: t("angry"), sad: t("sad"), melancholic: t("melancholic"),
  surprised: t("surprised"), fearful: t("fearful"), disgusted: t("disgusted")});
const ml = m => MOOD_LABEL()[m] ?? m;
const LEVEL_LABEL = () => ({low: t("low"), normal: t("normal"), high: t("high"), light: t("light"), medium: t("medium"), strong: t("strong"),
  none: t("none"), long: t("long"), "very long": t("very long")});
const lv = v => LEVEL_LABEL()[v] ?? v;
applyKeys(); applyStatic(); renderLangSwitch();

async function init() {
  INFO = await api("/api/info");
  $("model").textContent = `${INFO.engine}${INFO.version ? " " + INFO.version : ""}`;
  showDirectMode();
  showStatus(INFO.status);
  loadModels();
  useReadySpeech().then(ok => { if (!ok && !pref("narratorskip")) chooseNarrator(); }).catch(() => {});  // no speech model yet: a choice, asked once
  setInterval(() => { if (!WATCH && !document.hidden) pollProgress(); }, 10000);  // the model's state; a hidden page asks again when it shows
  document.addEventListener("visibilitychange", () => { if (!document.hidden) { pollBooksSoon(0); if (!WATCH) pollProgress(); } });
  await restoreOwn();
  await loadSample();
  renderCast(); render(); watchBuild(); loadBooks({restore: true}); pollBooksSoon(0);
}
