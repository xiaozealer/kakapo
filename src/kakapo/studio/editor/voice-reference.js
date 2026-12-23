// Shared picker. State belongs to the host, so a conversation and a modal can coexist.
const vrTime = (s) => Number(s.toFixed(2)) + " s";
const vrKey = (voice, id) => "bank:" + JSON.stringify([INFO.bank.current, voice, id]);
function referenceReason(code) {
  return (
    {
      whole_file: t("Full recording"),
      best_section: t("Selected for consistent audio activity"),
      no_voice: t("No clear voice detected"),
      clipping: t("Possible clipping"),
      quiet: t("Low level"),
      noisy: t("Possible background noise"),
      pauses: t("Long pauses"),
      too_short: t("Recording too short"),
      shorter_than_recommended: t("Short reference"),
      narrow_pitch: t("Limited pitch range"),
      little_voiced: t("Little voiced audio"),
    }[code] || ""
  );
}
function mountVoiceReference(host, opts) {
  const project = opts.project || null,
    op = opts.op,
    manage = opts.manage;
  const sourceId = opts.clip || (op === "convert_voice/1" && project && project === PJ.id ? PJ.sel : null);
  const clip = sourceId && pjClip(sourceId),
    take = pjTake(clip);
  const bank = (INFO?.voices || []).filter((v) => v.default_ref && INFO.bank?.current && (!manage || manage === v.name));
  const clips = project && PJ.id === project ? Object.values(pjClips()).filter((c) => pjTake(c) && c.id !== opts.clip) : [];
  const option = (key, text) => `<option value="${esc(key)}">${esc(text)}</option>`;
  const first = opts.initial,
    ref = first?.source || (manage && bank.length ? vrKey(manage, bank[0].default_ref) : "");
  const el = (name) => host.querySelector("[data-vr=" + name + "]");
  const all = (attr) => Array.from(host.querySelectorAll("[" + attr + "]"));
  const button = (k, label, cls = "btn") => `<button class="${cls}" type="button" data-vr="${k}">${label}</button>`;
  const modes = (key, list) =>
    `<div class="vr-seg">${list.map(([id, title]) => `<button type="button" data-${key}="${id}">${title}</button>`).join("")}</div>`;
  let src = ref?.startsWith("bank:")
    ? "bank"
    : ref && clips.some((c) => c.id === ref)
      ? "clip"
      : ref
        ? "upload"
        : bank.length
          ? "bank"
          : "upload";
  let upload = src === "upload" ? { key: ref, name: first.name } : null;
  let data,
    mode = "auto",
    a,
    b,
    seq = 0,
    dead = false,
    preview,
    playing = [],
    playId = 0,
    drag,
    busy = false,
    automaticOffset = true,
    manual = false;
  const captured = INFO?.bank?.current;
  let currentButton = null;
  const restoreButton = () => {
    if (currentButton) {
      currentButton.el.innerHTML = currentButton.label;
      currentButton = null;
    }
  };
  const maxOffset = clip ? Math.max(0, pjDur(clip) - 10) : 0;
  const offset = clip ? Math.max(0, Math.min(PJ.t - pjStart(clip), maxOffset)) : 0;
  host.innerHTML = `<div class="vr">
    ${modes("origin", [
      ["bank", t("Voice bank")],
      ["upload", t("Upload")],
      ["clip", t("Project clip")],
    ])}
    <div data-vr="bank"><select class="field" data-vr="voice" aria-label="${t("Saved voice")}">${option("", t("Choose a voice…"))}${bank.map((v) => option(v.name, v.name)).join("")}</select>
    <select class="field" data-vr="recording" aria-label="${t("Recording")}" hidden></select></div>
    <div data-vr="upload" hidden><button type="button" data-vr="browse" class="btn">${ic("plus")}${t("Choose recording…")}</button> <span data-vr="filename"></span>
    <input type="file" accept="${PJ_ACCEPT}" hidden data-vr="file"><div class="small">${t("Use a recording you have permission to use. It stays off the timeline.")}</div></div>
    <div data-vr="clip" hidden><select class="field" data-vr="project" aria-label="${t("Project clip")}">${option("", clips.length ? t("Choose a clip…") : t("No other clips in this project"))}${clips.map((c) => option(c.id, pjChoiceName(clips, c) + " · " + (pjTrackOf(c)?.name || ""))).join("")}</select></div>
    <div data-vr="details" hidden>
      <div class="vr-wave" data-vr="wave"><div data-vr="zone"></div><canvas data-vr="canvas"></canvas></div>
      <div class="vr-line small"><span>0:00</span><span data-vr="span"></span><span data-vr="dur"></span></div>
      <div class="vr-line">${modes("length", [
        ["auto", t("Auto")],
        ["all", t("Full recording")],
        ["trim", t("Custom")],
      ])}
      ${button("play", ic("play") + t("Listen"))}</div>
      <div data-vr="bounds" class="vr-line" hidden>${["start", "end"].map((id, i) => `<label>${i ? t("End") : t("Start")} <input class="field" data-vr="${id}" type="number" step="any" min="0"> s</label>`).join("")}</div>
      <div class="small" data-vr="reason"></div>
      <div data-vr="summary"></div><div class="small" data-vr="limits"></div>
      <div class="small" data-vr="advice" aria-live="polite"></div>
      <label data-vr="words" hidden>${t("Words spoken in this range")}<textarea class="field" data-vr="text" rows="2"></textarea></label>
      <div data-vr="saveRow"><details><summary>${t("Save a copy to voice bank…")}</summary>
        <input class="field" data-vr="name" maxlength="40" placeholder="${t("Voice name")}" aria-label="${t("Voice name")}">
        <select class="field" data-vr="basis" aria-label="${t("Permission")}">${option("", t("Permission…"))}${option("mine", t("My voice"))}${option("consent", t("I have permission"))}${option("licensed", t("Licensed"))}</select>
        ${button("save", t("Save selected audio"))}</details></div>
      <div data-vr="audition" hidden><div class="vr-line"><label>${t("Vocal start")} <input class="field" data-vr="offset" type="number" min="0" step="any" value="${offset.toFixed(2)}"> s</label>
        ${button("test", t("Preview 10 seconds"))}</div>
        <div data-vr="compare" class="vr-line" hidden>${button("original", t("Original vocal"))}${button("converted", t("Converted vocal"))}${button("mix", t("With backing"))}</div></div>
    </div>
    <div role="status" aria-live="polite" class="small" data-vr="status"></div>
    <div class="vr-line vr-foot">${button("cancel", t("Cancel"))}${button("use", manage ? t("Set as default") : t("Use reference"), "btn primary")}</div>
  </div>`;
  if (ref?.startsWith("bank:")) el("voice").value = JSON.parse(ref.slice(5))[1];
  if (src === "clip") el("project").value = ref;
  el("name").value = manage || "";
  const post = (route, body) => pjApi("POST", "/api/reference/" + route, body);
  const status = (s = "", warn = false) => {
    el("status").textContent = s;
    el("status").classList.toggle("warn", warn);
  };
  const set = (k, v) => all("data-" + k).forEach((x) => x.setAttribute("aria-pressed", String(x.dataset[k] === v)));

  function stop() {
    playId++;
    playing.forEach((n) => n.stop());
    playing = [];
    restoreButton();
  }
  async function play(parts, button = "play") {
    const same = currentButton?.el === el(button);
    stop();
    if (same) return;
    const id = playId;
    pjPause();
    const ctx = pjCtx();
    await ctx.resume();
    const buffers = await Promise.all(parts.map(([key]) => lineBuffer("/api/artifacts/" + key + "/audio")));
    if (id !== playId || dead) return;
    if (buffers.some((x) => !x)) return status(t("Cannot play this recording."), true);
    const at = ctx.currentTime + 0.03;
    parts.forEach(([, start, dur], i) => {
      const n = ctx.createBufferSource(),
        gain = ctx.createGain();
      n.buffer = buffers[i];
      gain.gain.value = 1 / parts.length;
      n.connect(gain).connect(ctx.destination);
      n.onended = () => {
        if (id === playId && i === 0) stop();
      };
      playing.push(n);
      n.start(at, start, dur);
    });
    currentButton = { el: el(button), label: el(button).innerHTML };
    el(button).textContent = t("Stop");
  }
  async function cancelJob(run) {
    // The job ID can arrive after the picker closes. Stop only this request.
    const url = "/api/jobs/" + run.job + "/cancel";
    try {
      await pjApi("POST", url).catch(() => pjApi("POST", url)); // idempotent retry
    } catch {
      const message = t("Could not stop the preview. Try again.");
      if (dead) return toast(message, 5000);
      if (preview !== run) return;
      run.stopping = false;
      renderPreview();
      status(message, true);
    }
  }
  function invalidate() {
    stop();
    el("compare").hidden = true;
    if (!preview || preview.stopping) return;
    preview.stale = true;
    preview.stopping = true;
    if (!dead) renderPreview();
    if (preview.job) cancelJob(preview);
  }
  function renderPreview() {
    const test = el("test");
    test.textContent = preview ? (preview.stopping ? t("Stopping preview…") : t("Cancel preview")) : t("Preview 10 seconds");
    if (preview) test.disabled = !!preview.stopping;
  }
  function draw() {
    if (!data || dead) return;
    const canvas = el("canvas"),
      w = canvas.clientWidth * 2,
      h = canvas.clientHeight * 2;
    if (!w || !h) return;
    canvas.width = w;
    canvas.height = h;
    const g = canvas.getContext("2d"),
      d = data.dur,
      wave = data.peaks;
    const peak = Math.max(0.01, ...wave.map((p) => Math.max(-p[0], p[1])));
    for (let x = 0; x < w; x += 6) {
      const [lo, hi] = wave[Math.floor((x / w) * wave.length)];
      g.fillStyle = (x / w) * d >= a && (x / w) * d <= b ? "#5085ed" : "#8491aa";
      g.fillRect(x, (0.5 - (hi / peak) * 0.45) * h, 4, Math.max(2, ((hi - lo) / peak) * 0.45 * h));
    }
    Object.assign(el("zone").style, { left: (a / d) * 100 + "%", width: ((b - a) / d) * 100 + "%" });
  }
  function render() {
    const d = data.dur,
      limits = data.limits,
      duration = b - a;
    const invalid =
      !(a >= 0 && b <= d && b > a) ||
      duration + 0.00001 < (limits.min_s || 0) ||
      duration > (limits.max_s || Infinity) + 0.00001;
    const whole = a === 0 && b === d;
    const audition = !!(clip && take && op === "convert_voice/1" && data.model);
    const long = !!(limits.preview_above_s && duration > limits.preview_above_s + 0.00001);
    set("length", mode);
    el("bounds").hidden = mode !== "trim";
    el("start").value = +a.toFixed(4);
    el("end").value = +b.toFixed(4);
    el("span").textContent = vrTime(a) + " – " + vrTime(b);
    el("dur").textContent = vrTime(d);
    el("reason").textContent =
      mode === "auto"
        ? [data.auto.reason, ...(data.auto.warnings || [])].map(referenceReason).filter(Boolean).join(" · ")
        : "";
    el("summary").textContent =
      (invalid ? t("Adjust range") : t("Selected") + " · " + vrTime(duration)) + (data.model ? " · " + data.model.name : "");
    el("summary").classList.toggle("warn", invalid);
    el("limits").textContent = [
      limits.min_refs > 1 ? t("Minimum recordings") + " · " + limits.min_refs : "",
      limits.min_s ? t("Min ") + vrTime(limits.min_s) : "",
      limits.max_s ? t("Max ") + vrTime(limits.max_s) : t("Model maximum unknown"),
      limits.recommended_s
        ? t("Runtime default ") + vrTime(limits.recommended_s)
        : t("Studio suggests ") + vrTime(limits.target_s),
    ]
      .filter(Boolean)
      .join(" · ");
    const advice = el("advice");
    advice.hidden = !long;
    advice.classList.toggle("warn", long);
    advice.textContent = t("Long references can produce silence. Try Auto for a shorter sample or continue with this selection.");
    el("words").hidden = !limits.needs_text || !!(whole && data.text);
    const valid =
      !invalid && !(mode === "auto" && data.auto.reason === "no_voice") && (el("words").hidden || !!el("text").value.trim());
    el("use").disabled = !valid;
    el("save").disabled = !valid;
    el("test").disabled = !valid || (opts.refCount || 1) < (limits.min_refs || 1);
    el("audition").hidden = !audition;
    renderPreview();
    el("use").hidden = !!manage && (src !== "bank" || !whole);
    el("saveRow").querySelector("summary").textContent = manage ? t("Save selected audio") : t("Save a copy to voice bank…");
    el("saveRow").hidden = src === "bank" && whole;
    if (manage) el("saveRow").querySelector("details").open = true;
    draw();
  }
  function range(m, x, y) {
    invalidate();
    status();
    mode = m;
    const bound = (v) => Math.max(0, Math.min(v, data.dur));
    a = bound(x);
    b = bound(y);
    el("text").value = "";
    render();
  }
  async function load(initial = null) {
    const id = ++seq;
    invalidate();
    data = null;
    set("origin", src);
    for (const name of ["bank", "clip", "upload"]) el(name).hidden = name !== src;
    el("details").hidden = true;
    el("use").disabled = true;
    el("recording").hidden = true;
    el("filename").textContent = upload?.name || "";
    const v = bank.find((x) => x.name === el("voice").value);
    let source =
      src === "bank"
        ? v && vrKey(v.name, (manual && el("recording").value) || v.default_ref)
        : src === "clip"
          ? el("project").value
          : upload?.key;
    if (initial) source = initial.source;
    if (!source) return status();
    if (captured !== INFO.bank?.current && src === "bank") return status(t("Reopen this voice."), true);
    status(t("Analyzing recording…"));
    try {
      const res = await post("inspect", {
        project,
        op,
        source,
        model: opts.model,
        lang: opts.lang,
        auto_clip: src === "bank" && !manual && !initial,
      });
      if (dead || id !== seq) return;
      data = res;
      if (src === "bank") {
        const chosen = JSON.parse(res.source.slice(5))[2];
        el("recording").hidden = false;
        el("recording").innerHTML =
          option("", t("Auto")) +
          res.clips
            .map((c, i) =>
              option(
                c.id,
                `${i + 1} · ${vrTime(c.dur)} ${c.emotion || ""}${c.default ? t(" · Default") : ""}${!manual && c.id === chosen ? t(" · Auto pick") : ""}`,
              ),
            )
            .join("");
        el("recording").value = chosen;
      }
      el("details").hidden = false;
      if (initial && initial.original === data.key && !(initial.review && initial.mode === "auto")) {
        range(initial.mode, initial.start_s, initial.end_s);
        el("text").value = initial.text || "";
        render();
      } else if (manage && src === "bank") range("all", 0, data.dur);
      else range("auto", res.auto.start_s, res.auto.end_s);
    } catch (e) {
      if (id === seq && !dead) status(e.message, true);
    }
  }
  all("data-origin").forEach(
    (x) =>
      (x.onclick = () => {
        src = x.dataset.origin;
        manual = false;
        load();
      }),
  );
  el("voice").onchange = () => {
    manual = false;
    load();
  };
  el("recording").onchange = () => {
    manual = !!el("recording").value;
    load();
  };
  el("project").onchange = () => load();
  el("browse").onclick = () => el("file").click();
  el("file").onchange = async (e) => {
    const f = e.target.files[0];
    if (!f) return;
    e.target.value = "";
    const fd = new FormData();
    fd.append("file", f);
    const id = ++seq;
    invalidate();
    el("details").hidden = true;
    el("use").disabled = true;
    status(t("Decoding audio…"));
    try {
      const r = await fetch("/api/reference/upload", { method: "POST", body: fd }),
        result = await r.json();
      if (id !== seq || dead) return;
      if (!r.ok) throw Error(result.detail || r.statusText);
      upload = result;
      load();
    } catch (err) {
      if (!dead && id === seq) status(err.message, true);
    }
  };
  all("data-length").forEach(
    (x) =>
      (x.onclick = () => {
        const m = x.dataset.length;
        if (m === "auto") range(m, data.auto.start_s, data.auto.end_s);
        else if (m === "all") range(m, 0, data.dur);
        else {
          mode = m;
          render();
          el("start").focus();
        }
      }),
  );
  for (const k of ["start", "end"])
    el(k).onchange = () => range("trim", el("start").valueAsNumber || 0, el("end").valueAsNumber || 0);
  el("text").oninput = () => {
    invalidate();
    render();
  };
  const wave = el("wave"),
    time = (e) => {
      const r = wave.getBoundingClientRect();
      return ((e.clientX - r.left) / r.width) * data.dur;
    };
  function move(e) {
    if (!drag || !data) return;
    const x = time(e),
      w = drag.b - drag.a,
      gap = Math.min(data.dur, 0.05);
    if (drag.side === "move") {
      const from = Math.max(0, Math.min(data.dur - w, drag.a + x - drag.x));
      range("trim", from, from + w);
    } else if (drag.side === "start") range("trim", Math.min(x, b - gap), b);
    else range("trim", a, Math.max(x, a + gap));
  }
  wave.onpointerdown = (e) => {
    if (e.button !== 0 || !data) return;
    const x = time(e),
      pad = (14 * data.dur) / wave.clientWidth;
    drag = {
      a,
      b,
      x,
      side: x > a + pad && x < b - pad && b - a < data.dur ? "move" : Math.abs(x - a) < Math.abs(x - b) ? "start" : "end",
    };
    wave.setPointerCapture(e.pointerId);
    move(e);
  };
  wave.onpointermove = move;
  wave.onlostpointercapture = () => {
    drag = null;
  };
  const observer = new ResizeObserver(draw);
  observer.observe(wave);
  el("play").onclick = () => play([[data.key, a, b - a]]);
  async function selection() {
    const source = data.source,
      id = seq,
      start_s = a,
      end_s = b;
    const { key } = await post("select", { project, source, original: data.key, start_s, end_s });
    if (id !== seq || dead || a !== start_s || b !== end_s) throw Error(t("Selection changed."));
    const [bank, voice] = src === "bank" ? JSON.parse(source.slice(5)) : [];
    return {
      key,
      source,
      voice,
      bank,
      original: data.key,
      name: voice || (src === "clip" ? pjClip(source)?.name : upload?.name) || t("Recording"),
      start_s,
      end_s,
      mode,
      model: data.model,
      limits: data.limits,
      text: el("words").hidden ? (a === 0 && b === data.dur ? data.text : "") : el("text").value.trim(),
    };
  }
  const action = (fn) => async () => {
    if (busy || dead) return;
    busy = true;
    try {
      await fn(await selection());
    } catch (e) {
      if (!dead) status(e.message, true);
    } finally {
      busy = false;
    }
  };
  el("cancel").onclick = opts.onCancel;
  el("use").onclick = action(async (result) => {
    if (manage) {
      if (captured !== INFO.bank.current || result.voice !== manage) throw Error(t("Reopen this voice."));
      await useRef(manage, null, JSON.parse(result.source.slice(5))[2]);
    }
    opts.onUse(result);
  });
  el("save").onclick = action(async (r) => {
    const name = el("name").value.trim(),
      basis = el("basis").value;
    if (!name || !basis) throw Error(t("Enter the name and permission to save."));
    await pjApi("POST", "/api/voice/save-reference", { ...r, name, basis, bank: captured, project });
    await refreshAssistantInfo();
    if (dead) return;
    status(t("Saved in the voice bank. Default unchanged."));
    if (manage && name === manage) {
      await fillRefs(manage, null);
      opts.onUse(r);
    }
  });
  el("offset").onchange = () => {
    automaticOffset = false;
    invalidate();
    status();
    if (data) render();
  };
  el("test").onclick = async () => {
    if (preview) {
      invalidate();
      status();
      return;
    }
    if (busy || dead) return;
    invalidate();
    const run = { job: null, stopping: false, stale: false };
    preview = run;
    renderPreview();
    status(t("Generating preview… "));
    try {
      const result = await selection();
      if (run.stale) return;
      const pos = el("offset").valueAsNumber;
      if (!Number.isFinite(pos) || pos < 0 || pos >= pjDur(clip)) throw Error(t("Choose a start within the vocal."));
      const params = { ...opts.params?.(), voice: opts.previewRefs?.(result) || [vrParam(result)] };
      const r = await post("preview", {
        project, clip: clip.id, take, offset: pos, auto_offset: automaticOffset, params, model: result.model.id,
      });
      run.job = r.job;
      if (run.stale) cancelJob(run);
      else if (pos !== el("offset").valueAsNumber) invalidate();
      else el("offset").value = +r.offset.toFixed(4);
      while (!dead) {
        const st = await pjApi("GET", "/api/jobs/" + run.job);
        if (dead) return;
        if (["done", "failed", "cancelled"].includes(st.state)) run.job = null;
        if (run.stale) {
          if (!run.job) return;
          await new Promise((done) => setTimeout(done, 200));
          continue;
        }
        const step = st.steps[0];
        if (st.state === "done") {
          const key = step.artifacts[0];
          if (!key || step.failed_items) throw Error(step.error || t("No preview audio."));
          const audio = [key, 0, r.duration];
          el("original").onclick = () => play([[r.original, 0, r.duration]], "original");
          el("converted").onclick = () => play([audio], "converted");
          const backing =
            clip.payload?.source &&
            Object.values(pjClips()).find(
              (c) => c.payload?.source === clip.payload.source && c.payload?.stem === "music" && pjTake(c),
            );
          const at = backing && pjStart(clip) + r.offset - pjStart(backing);
          el("mix").hidden = !backing || at < 0 || at >= pjDur(backing);
          if (!el("mix").hidden)
            el("mix").onclick = () =>
              play([audio, [pjTake(backing), pjTrim(backing) + at, Math.min(r.duration, pjDur(backing) - at)]], "mix");
          el("compare").hidden = false;
          status(step.conversion_warning ? conversionNote(step.conversion_warning) : t("Preview ready · ") + vrTime(r.duration));
          break;
        }
        if (["failed", "cancelled"].includes(st.state)) throw Error(step.error || st.error || t("Preview stopped."));
        status(t("Generating preview… ") + (step.stage || ""));
        await new Promise((done) => setTimeout(done, 550));
      }
    } catch (e) {
      if (run.job && !run.stopping) await cancelJob(run);
      if (!run.stale) status(ts(e.message), true);
    } finally {
      preview = null;
      if (!dead && data) render();
    }
  };
  load(first);
  return () => {
    dead = true;
    seq++;
    observer.disconnect();
    invalidate();
    host.replaceChildren();
  };
}
window.mountVoiceReference = mountVoiceReference;
function vrParam(r) {
  return { audio: r.source, selection: { key: r.key, start_s: r.start_s, end_s: r.end_s }, text: r.text };
}
function openReferencePanel(opts) {
  const panel = $("voicepicker"),
    host = $("voicepickerbody");
  $("voicepickertitle").textContent = opts.manage ? t("Manage References") + " · " + opts.manage : t("Reference Voice");
  const cleanup = mountVoiceReference(host, {
    ...opts,
    onCancel: () => panel.close(),
    onUse: (r) => {
      panel.close();
      opts.onUse?.(r);
    },
  });
  panel.addEventListener("close", cleanup, { once: true });
  openSheet("voicepicker");
}

function intentReference(name, index = 0) {
  const intent = INTENT,
    params = intentValues(),
    it = intent.it;
  const op = it.ops?.find((x) => x === "convert_voice/1" || x === "speak/1") || it.ops?.[0];
  const list = ((intent.references ||= {})[name] ||= []);
  openReferencePanel({
    project: PJ.id,
    op,
    clip: intent.clip,
    model: intent.provider || it.plugin?.id,
    lang: params.lang,
    refCount: Math.max(list.length, index + 1),
    initial: list[index],
    params: intentValues,
    previewRefs: (r) => {
      const chosen = list.slice();
      chosen[index] = r;
      return chosen.map(vrParam);
    },
    onUse: (r) => {
      if (intent !== INTENT) return;
      list[index] = r;
      if (!intent.provider && r.model && it.models?.some((m) => m.id === r.model.id)) intent.provider = r.model.id;
      intent.values[name] = list.map(vrParam);
      intentRender();
    },
  });
}
function referenceField(name, lab) {
  const list = INTENT.references?.[name] || [];
  const rows = list
    .map(
      (r, i) => `<div class="vr-line">
    <button type="button" class="btn" onclick="intentReference(${q(name)},${i})">${ic("wave")}${r.review ? t("Review") + " · " : ""}${esc(r.name)} · ${vrTime(r.end_s - r.start_s)}</button>
    <button type="button" class="link" onclick="removeReference(${q(name)},${i})">${t("Remove")}</button></div>`,
    )
    .join("");
  const add = list.length < (list[0]?.limits.max_refs || 1);
  return `<div>${lab}${rows}${add ? `<button id="ip-${esc(name)}" type="button" class="btn" onclick="intentReference(${q(name)},${list.length})">${ic("wave")}${list.length ? t("Add another recording…") : t("Reference Voice…")}</button>` : ""}</div>`;
}
function removeReference(name, i) {
  intentValues();
  const list = INTENT.references[name];
  list.splice(i, 1);
  INTENT.values[name] = list.length ? list.map(vrParam) : "";
  intentRender();
}
function manageVoiceReference() {
  openReferencePanel({ project: PJ.id || null, manage: REFS_VOICE, op: "speak/1" });
}
