// The file address stays in the fragment. Never fetch it, auto-launch, or put it into HTML.
const byId = id => document.getElementById(id);
function review() {
  const value = projectLink.parse(location.href);
  const ok = value && location.href === projectLink.webLink(value);
  byId("invalid").hidden = !!ok;
  byId("review").hidden = !ok;
  byId("open").removeAttribute("href");
  byId("copy").textContent = "Copy direct file URL";
  byId("fallback").hidden = true;
  byId("fallback").value = "";
  byId("copy").onclick = null;
  if (!ok) return;
  for (const key of ["host", "file", "path"]) byId(key).textContent = value[key];
  byId("open").href = projectLink.appLink(value);
  byId("copy").onclick = async () => {
    const current = location.href;
    try {
      await navigator.clipboard.writeText(value.url);
      if (current === location.href) byId("copy").textContent = "File URL copied";
    } catch {
      if (current !== location.href) return;
      const field = byId("fallback");
      field.value = value.url;
      field.hidden = false;
      field.select();
    }
  };
}
window.addEventListener("hashchange", review);
review();
