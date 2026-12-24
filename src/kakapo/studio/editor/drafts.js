// A portable draft is plain text and speaker choices. Never restore paths,
// generated takes, plugin parameters, IDs or request objects from an import.
function chapterDraft({text = "", lines}) {
  if (typeof text !== "string" || !Array.isArray(lines)) throw Error(t("Invalid chapter draft."));
  return {text, lines: lines.map(({text, voice, label}) => {
    if (typeof text !== "string") throw Error(t("Invalid chapter draft."));
    return {text, voice: typeof voice === "string" ? voice : "", label: typeof label === "string" ? label : ""};
  })};
}
function exportDraft(draft) {
  const file = new Blob([JSON.stringify(chapterDraft(draft))], {type: "application/json"});
  const a = document.createElement("a");
  a.download = "Kakapo-draft.json";
  a.href = URL.createObjectURL(file);
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 60000);
}
const draftPreview = draft => (draft.text || draft.lines[0]?.text || "").slice(0, 100);
async function importDraft(draft) {
  if (!OWNS || !INFO || ownBusy()) return toast(t("Try Again"));
  if (!await ask(t("Import into a new chapter?"), draftPreview(draft), t("Import"))) return;
  if (!await ownAdd()) return;
  // Only a newly created, still empty chapter is a valid destination.
  if (!OWNCH || LINES.own.length || $("src").value) return toast(t("Try Again"));
  $("src").value = draft.text;
  LINES.own = ownLines(draft.lines);
  SEL.own = 0;
  render();
  return await ownSend();
}
$("draft-export").onclick = () => { newShut(); exportDraft(ownLocal()); };
$("draft-import").onclick = () => { newShut(); $("draft-file").click(); };
$("draft-file").onchange = async e => {
  const file = e.target.files[0];
  e.target.value = "";
  if (!file) return;
  let draft;
  try { draft = chapterDraft(JSON.parse(await file.text())); }
  catch { return toast(t("Invalid chapter draft.")); }
  await importDraft(draft);
};
