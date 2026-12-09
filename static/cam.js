(() => {
  "use strict";

  const $ = (id) => document.getElementById(id);
  const el = (tag, attrs = {}, ...kids) => {
    const n = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) {
      if (v === undefined || v === null) continue;
      if (k === "className") n.className = v;
      else if (k === "text") n.textContent = v;
      else if (k === "hidden") n.hidden = Boolean(v);
      else if (k === "on") {
        for (const [ev, fn] of Object.entries(v)) n.addEventListener(ev, fn);
      } else n.setAttribute(k, String(v));
    }
    for (const c of kids) {
      if (c !== null && c !== undefined) n.appendChild(typeof c === "string" ? document.createTextNode(c) : c);
    }
    return n;
  };

  const fmtBytes = (b) => {
    if (!Number.isFinite(b) || b <= 0) return "0 B";
    if (b >= 1024 * 1024) return `${(b / (1024 * 1024)).toFixed(1)} MB`;
    if (b >= 1024) return `${Math.round(b / 1024)} KB`;
    return `${b} B`;
  };

  const state = {
    days: [],
    counts: {},
    canPin: false,
    tab: "stills",
    day: null,
    manifest: null,
    idx: 0,
    fps: 3,
    timer: null,
    rate: 1,
    pins: { stills: [], videos: [], tags: [] },
    pinKind: "all",
    pinTag: "",
    modalTarget: null,
    thumbsRenderedDay: null,
    highlights: [],
    highlightsUpdatedAt: null,
  };

  let toastTimer = null;
  function toast(msg) {
    const t = $("cam-toast");
    if (!t) return;
    t.textContent = msg;
    t.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { t.hidden = true; }, 2800);
  }

  async function api(url, opts = {}) {
    const resp = await fetch(url, { credentials: "same-origin", ...opts });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) throw new Error(data.detail || data.error || `HTTP ${resp.status}`);
    return data;
  }

  function stopPlay() {
    if (state.timer) {
      clearInterval(state.timer);
      state.timer = null;
    }
    const btn = $("still-play-btn");
    if (btn) btn.textContent = "\u25B6 Play";
  }

  function startPlay() {
    const frames = state.manifest?.frames || [];
    if (frames.length < 2) return;
    stopPlay();
    if (state.idx >= frames.length - 1) state.idx = 0;
    const btn = $("still-play-btn");
    if (btn) btn.textContent = "\u23F8 Pause";
    state.timer = setInterval(() => {
      const f = state.manifest?.frames || [];
      if (!f.length) return stopPlay();
      if (state.idx >= f.length - 1) {
        stopPlay();
        return;
      }
      setFrame(state.idx + 1);
    }, Math.round(1000 / state.fps));
  }

  function syncUrl() {
    const u = new URL(window.location.href);
    u.searchParams.set("tab", state.tab);
    if (state.day) u.searchParams.set("date", state.day);
    history.replaceState(null, "", u.pathname + u.search);
  }

  function updateHeader() {
    const c = state.counts || {};
    $("cam-admin-pill").hidden = !state.canPin;
    const totalPins = (c.pinned_stills || 0) + (c.pinned_videos || 0);
    $("cam-pin-badge").textContent = String(totalPins);
    $("cam-stats-bar").textContent =
      `${c.days || 0} day(s) \u00B7 ${c.stills || 0} still(s) \u00B7 ${c.timelapses || 0} timelapse(s) \u00B7 ${totalPins} pinned`;
  }

  function renderDateBar() {
    const sel = $("cam-day-select");
    const inp = $("cam-date-input");
    sel.replaceChildren();
    for (const d of state.days) {
      const bits = [];
      if (d.still_count) bits.push(`${d.still_count} stills`);
      if (d.has_timelapse) bits.push("MP4");
      if (d.has_live) bits.push("live");
      sel.appendChild(el("option", { value: d.date, text: `${d.date} (${bits.join(" \u00B7 ")})` }));
    }
    if (state.day) {
      sel.value = state.day;
      inp.value = state.day;
    }
    if (state.days.length) {
      inp.max = state.days[0].date;
      inp.min = state.days[state.days.length - 1].date;
    }
    const i = state.days.findIndex((d) => d.date === state.day);
    $("cam-prev-day").disabled = i < 0 || i >= state.days.length - 1;
    $("cam-next-day").disabled = i <= 0;
  }

  function renderTicks(frames) {
    const box = $("still-ticks");
    box.replaceChildren();
    if (!frames.length) return;
    const count = Math.min(5, frames.length);
    for (let k = 0; k < count; k++) {
      const idx = count === 1 ? 0 : Math.round((k * (frames.length - 1)) / (count - 1));
      box.appendChild(el("span", { text: frames[idx].time_label }));
    }
  }

  function setFrame(index) {
    const frames = state.manifest?.frames || [];
    if (!frames.length) return;
    state.idx = Math.max(0, Math.min(frames.length - 1, index));
    const f = frames[state.idx];

    const img = $("still-img");
    img.src = f.url;
    img.alt = `WittCam ${state.day} ${f.time_label}`;
    img.hidden = false;
    $("still-empty").hidden = true;

    $("still-src-badge").hidden = f.source !== "live";
    $("still-pin-badge").hidden = !f.pinned;
    $("still-time-label").textContent = f.time_label;
    $("still-index-label").textContent = `${state.idx + 1} / ${frames.length} \u00B7 ${fmtBytes(f.size_bytes)}`;

    const slider = $("still-slider");
    slider.max = String(Math.max(0, frames.length - 1));
    slider.value = String(state.idx);
    $("still-step-back").disabled = state.idx <= 0;
    $("still-step-fwd").disabled = state.idx >= frames.length - 1;

    const dl = $("still-download-btn");
    dl.href = f.url;
    dl.download = `${state.day}_${f.hhmm}.jpg`;
    dl.hidden = false;

    const pinBtn = $("still-pin-btn");
    pinBtn.hidden = !state.canPin;
    pinBtn.classList.toggle("is-pinned", Boolean(f.pinned));
    pinBtn.textContent = f.pinned ? "\u2605 Pinned (Edit)" : "\u2606 Pin Frame";

    const note = $("still-pin-note");
    const noteBits = [f.pin_tag ? `[${f.pin_tag}]` : "", f.pin_label || ""].filter(Boolean);
    note.textContent = noteBits.join(" ");
    note.hidden = !f.pinned || !noteBits.length;

    const grid = $("still-thumbs-grid");
    if ($("still-thumbs-details").open) {
      grid.querySelectorAll(".cam-thumb-btn").forEach((b, bi) => b.classList.toggle("active", bi === state.idx));
    }
    if (state.idx + 1 < frames.length) {
      const pre = new Image();
      pre.src = frames[state.idx + 1].url;
    }
  }

  function renderThumbs(force = false) {
    const det = $("still-thumbs-details");
    const grid = $("still-thumbs-grid");
    const frames = state.manifest?.frames || [];
    $("still-thumbs-summary").textContent = `Contact sheet thumbnails (${frames.length} frames)`;
    if (!det.open) return;
    if (!force && state.thumbsRenderedDay === state.day && grid.childElementCount === frames.length) return;
    state.thumbsRenderedDay = state.day;
    grid.replaceChildren();
    frames.forEach((f, idx) => {
      const btn = el(
        "button",
        {
          type: "button",
          className: `cam-thumb-btn${idx === state.idx ? " active" : ""}`,
          on: { click: () => { stopPlay(); setFrame(idx); } },
        },
        el("img", { src: f.thumb_url, loading: "lazy", alt: f.time_label }),
        el("div", { className: "cam-thumb-cap" }, el("span", { text: f.time_label }), el("span", { text: f.pinned ? "\u2605" : "" }))
      );
      grid.appendChild(btn);
    });
  }

  function renderStillsPanel() {
    stopPlay();
    const frames = state.manifest?.frames || [];
    if (!frames.length) {
      $("still-img").hidden = true;
      $("still-empty").textContent = `No 5-minute still frames archived for ${state.day || "this date"}.`;
      $("still-empty").hidden = false;
      $("still-src-badge").hidden = true;
      $("still-pin-badge").hidden = true;
      $("still-time-label").textContent = "--:--";
      $("still-index-label").textContent = "0 / 0";
      $("still-slider").max = "0";
      $("still-slider").value = "0";
      $("still-ticks").replaceChildren();
      $("still-download-btn").hidden = true;
      $("still-pin-btn").hidden = true;
      $("still-pin-note").hidden = true;
      $("still-thumbs-summary").textContent = "Contact sheet thumbnails (0 frames)";
      $("still-thumbs-grid").replaceChildren();
      return;
    }
    renderTicks(frames);
    setFrame(frames.length - 1);
    renderThumbs(true);
  }

  function renderTimelapsePanel() {
    const tl = state.manifest?.timelapse || null;
    const vid = $("tl-video");
    const empty = $("tl-empty");
    $("tl-date-label").textContent = state.day || "--";

    if (!tl) {
      vid.pause();
      vid.removeAttribute("src");
      vid.load();
      vid.hidden = true;
      empty.textContent = `No daily timelapse video for ${state.day || "this date"} yet (runs at 8:00 PM AEST).`;
      empty.hidden = false;
      $("tl-meta-label").textContent = "";
      $("tl-pin-badge").hidden = true;
      $("tl-download-btn").hidden = true;
      $("tl-pin-btn").hidden = true;
      $("tl-pin-note").hidden = true;
    } else {
      const srcUrl = `${tl.url}?v=${tl.mtime}`;
      if (vid.dataset.loaded !== srcUrl) {
        vid.dataset.loaded = srcUrl;
        vid.src = srcUrl;
        vid.playbackRate = state.rate;
      }
      vid.hidden = false;
      empty.hidden = true;
      $("tl-meta-label").textContent = fmtBytes(tl.size_bytes);
      $("tl-pin-badge").hidden = !tl.pinned;

      const dl = $("tl-download-btn");
      dl.href = tl.url;
      dl.download = `wittcam_${tl.date}.mp4`;
      dl.hidden = false;

      const pinBtn = $("tl-pin-btn");
      pinBtn.hidden = !state.canPin;
      pinBtn.classList.toggle("is-pinned", Boolean(tl.pinned));
      pinBtn.textContent = tl.pinned ? "\u2605 Pinned (Edit)" : "\u2606 Pin Timelapse";

      const note = $("tl-pin-note");
      const bits = [tl.pin_tag ? `[${tl.pin_tag}]` : "", tl.pin_label || ""].filter(Boolean);
      note.textContent = bits.join(" ");
      note.hidden = !tl.pinned || !bits.length;
    }

    const chips = $("tl-days-list");
    chips.replaceChildren();
    const tlDays = state.days.filter((d) => d.has_timelapse);
    for (const d of tlDays.slice(0, 30)) {
      chips.appendChild(
        el("button", {
          type: "button",
          className: `cam-pill${d.date === state.day ? " active" : ""}`,
          text: `${d.date}${d.timelapse_pinned ? " \u2605" : ""}`,
          on: { click: () => selectDay(d.date) },
        })
      );
    }
  }

  function renderPinnedPanel() {
    const tagWrap = $("pin-tag-filters");
    tagWrap.replaceChildren();
    const tags = ["", ...(state.pins.tags || [])];
    for (const tg of tags) {
      tagWrap.appendChild(
        el("button", {
          type: "button",
          className: `cam-pill${state.pinTag === tg ? " active" : ""}`,
          text: tg ? tg[0].toUpperCase() + tg.slice(1) : "All tags",
          on: { click: () => { state.pinTag = tg; renderPinnedPanel(); } },
        })
      );
    }

    const match = (item) => (!state.pinTag || item.tag === state.pinTag);
    const vids = state.pinKind === "still" ? [] : (state.pins.videos || []).filter(match);
    const stills = state.pinKind === "video" ? [] : (state.pins.stills || []).filter(match);

    $("pinned-empty").hidden = vids.length + stills.length > 0;
    $("pinned-videos-section").hidden = vids.length === 0;
    $("pinned-stills-section").hidden = stills.length === 0;

    const vGrid = $("pinned-videos-grid");
    vGrid.replaceChildren();
    for (const v of vids) {
      const actions = [el("a", { className: "cam-btn", href: v.url, download: v.id, text: "Download" })];
      if (state.canPin) {
        actions.push(el("button", {
          type: "button", className: "cam-btn", text: "Edit / Unpin",
          on: { click: () => openPinModal({ mode: "edit", kind: "video", pin_id: v.id, date: v.date, label: v.label, tag: v.tag }) },
        }));
      }
      vGrid.appendChild(
        el("article", { className: "cam-pin-card" },
          el("video", { src: v.url, controls: "", playsinline: "", preload: "metadata" }),
          el("div", { className: "cam-pin-body" },
            el("div", { className: "cam-pin-meta" }, el("span", { text: `${v.date} \u00B7 ${fmtBytes(v.size_bytes)}` }), el("span", { className: "cam-tag-badge", text: v.tag || "timelapse" })),
            el("div", { className: "cam-pin-title", text: v.label || `Daily Timelapse (${v.date})` }),
            el("div", { className: "cam-pin-actions" }, ...actions)
          )
        )
      );
    }

    const sGrid = $("pinned-stills-grid");
    sGrid.replaceChildren();
    for (const s of stills) {
      const cap = `${s.date} ${s.time_label}${s.label ? " \u2014 " + s.label : ""}`;
      const actions = [el("a", { className: "cam-btn", href: s.url, download: s.id, text: "Download" })];
      if (state.canPin) {
        actions.push(el("button", {
          type: "button", className: "cam-btn", text: "Edit / Unpin",
          on: { click: () => openPinModal({ mode: "edit", kind: "still", pin_id: s.id, date: s.date, label: s.label, tag: s.tag }) },
        }));
      }
      sGrid.appendChild(
        el("article", { className: "cam-pin-card" },
          el("img", { src: s.thumb_url, loading: "lazy", alt: cap, on: { click: () => openLightbox("still", s.url, cap) } }),
          el("div", { className: "cam-pin-body" },
            el("div", { className: "cam-pin-meta" }, el("span", { text: `${s.date} ${s.time_label}`.trim() }), el("span", { className: "cam-tag-badge", text: s.tag || "still" })),
            el("div", { className: "cam-pin-title", text: s.label || s.id }),
            el("div", { className: "cam-pin-actions" }, ...actions)
          )
        )
      );
    }
  }

  function closeHighlightModal() {
    const dlg = $("cam-hl-modal");
    const vid = $("cam-hl-modal-video");
    if (vid) {
      vid.pause();
      vid.removeAttribute("src");
      vid.removeAttribute("poster");
      vid.load();
    }
    if (dlg && dlg.open) dlg.close();
  }

  function openHighlightModal(clip) {
    const dlg = $("cam-hl-modal");
    const vid = $("cam-hl-modal-video");
    const tagEl = $("cam-hl-modal-tag");
    const titleEl = $("cam-hl-modal-title");
    const metaEl = $("cam-hl-modal-meta");
    const blurbEl = $("cam-hl-modal-blurb");
    const actsEl = $("cam-hl-modal-actions");
    if (!dlg || !vid) return;

    const tagCls = ["storm", "sunrise", "sunset", "fog"].includes(clip.tag) ? ` cam-tag-${clip.tag}` : "";
    if (tagEl) {
      tagEl.className = `cam-tag-badge${tagCls}`;
      tagEl.textContent = clip.tag || clip.kind || "clip";
    }
    if (titleEl) titleEl.textContent = clip.title || "Suggested Clip";
    if (metaEl) {
      metaEl.textContent = `${clip.date} · ${clip.time_range || ""} · ${clip.duration_s}s · ${fmtBytes(clip.size_bytes)}`;
    }
    if (blurbEl) blurbEl.textContent = clip.blurb || "";

    if (clip.poster_url) vid.poster = `${clip.poster_url}?thumb=1`;
    else vid.removeAttribute("poster");
    vid.src = `${clip.video_url}?v=${clip.mtime || 0}`;
    vid.currentTime = 0;

    if (actsEl) {
      const mActions = [
        el("button", {
          type: "button",
          className: "cam-btn",
          text: "View Stills",
          on: {
            click: () => {
              closeHighlightModal();
              switchTab("stills", false);
              selectDay(clip.date, null, clip.start_hhmm);
              $("panel-stills")?.scrollIntoView({ behavior: "smooth", block: "start" });
            },
          },
        }),
        el("a", {
          className: "cam-btn",
          href: clip.video_url,
          download: `${clip.id}.mp4`,
          text: "Download MP4",
        }),
      ];
      if (state.canPin) {
        mActions.push(
          el("button", {
            type: "button",
            className: `cam-btn cam-btn-pin${clip.pinned ? " is-pinned" : ""}`,
            text: clip.pinned ? "★ Pinned" : "☆ Pin",
            on: {
              click: () => {
                closeHighlightModal();
                if (clip.pinned && clip.pin_id) {
                  openPinModal({
                    mode: "edit",
                    kind: "video",
                    pin_id: clip.pin_id,
                    date: clip.date,
                    label: clip.pin_label || clip.title,
                    tag: clip.tag,
                    sub: `${clip.date} · ${clip.time_range}`,
                  });
                } else {
                  openPinModal({
                    mode: "highlight",
                    kind: "video",
                    clip_id: clip.id,
                    date: clip.date,
                    label: `${clip.title} (${clip.time_range})`,
                    tag: clip.tag,
                    sub: `${clip.date} · ${clip.time_range} · ${clip.duration_s}s`,
                  });
                }
              },
            },
          }),
          el("button", {
            type: "button",
            className: "cam-btn cam-btn-danger",
            text: "Dismiss",
            on: {
              click: () => {
                closeHighlightModal();
                dismissHighlightClip(clip);
              },
            },
          })
        );
      }
      actsEl.replaceChildren(...mActions);
    }

    if (!dlg.open) dlg.showModal();
    vid.play().catch(() => {});
  }

  function renderHighlights() {
    const sec = $("cam-highlights-section");
    const grid = $("cam-hl-grid");
    const empty = $("cam-hl-empty");
    const scanBtn = $("cam-hl-scan-btn");
    if (!sec || !grid) return;

    const clips = (state.highlights || []).slice(0, 3);
    if (scanBtn) scanBtn.hidden = !state.canPin;
    sec.hidden = clips.length === 0 && !state.canPin;
    if (empty) empty.hidden = clips.length > 0;

    const sub = $("cam-hl-sub");
    if (sub) {
      sub.textContent = clips.length
        ? `Top ${clips.length} recent highlight${clips.length === 1 ? "" : "s"} · tap a clip for full-size playback`
        : "Auto-detected from WeeWX telemetry & sky frames";
    }

    grid.replaceChildren();
    for (const c of clips) {
      const tagCls = ["storm", "sunrise", "sunset", "fog"].includes(c.tag) ? ` cam-tag-${c.tag}` : "";
      const previewEl = c.poster_url
        ? el("img", { src: `${c.poster_url}?thumb=1`, alt: `${c.title} (${c.date})`, loading: "lazy" })
        : el("video", { src: `${c.video_url}?v=${c.mtime || 0}`, preload: "metadata", muted: "", playsinline: "" });

      const thumbBtn = el(
        "button",
        {
          type: "button",
          className: "cam-hl-thumb",
          "aria-label": `Play ${c.title} (${c.date})`,
          on: { click: () => openHighlightModal(c) },
        },
        previewEl,
        el("span", { className: `cam-tag-badge cam-hl-chip-tl${tagCls}`, text: c.tag || c.kind }),
        el("span", { className: "cam-hl-chip-br", text: `${c.duration_s}s` }),
        el("span", { className: "cam-hl-play", "aria-hidden": "true", text: "▶" })
      );

      const actions = [
        el("button", {
          type: "button",
          className: "cam-btn",
          text: "Stills",
          on: {
            click: () => {
              switchTab("stills", false);
              selectDay(c.date, null, c.start_hhmm);
              $("panel-stills")?.scrollIntoView({ behavior: "smooth", block: "start" });
            },
          },
        }),
      ];

      if (state.canPin) {
        actions.push(
          el("button", {
            type: "button",
            className: `cam-btn cam-btn-pin${c.pinned ? " is-pinned" : ""}`,
            text: c.pinned ? "★ Pinned" : "☆ Pin",
            on: {
              click: () => {
                if (c.pinned && c.pin_id) {
                  openPinModal({
                    mode: "edit",
                    kind: "video",
                    pin_id: c.pin_id,
                    date: c.date,
                    label: c.pin_label || c.title,
                    tag: c.tag,
                    sub: `${c.date} · ${c.time_range}`,
                  });
                } else {
                  openPinModal({
                    mode: "highlight",
                    kind: "video",
                    clip_id: c.id,
                    date: c.date,
                    label: `${c.title} (${c.time_range})`,
                    tag: c.tag,
                    sub: `${c.date} · ${c.time_range} · ${c.duration_s}s`,
                  });
                }
              },
            },
          }),
          el("button", {
            type: "button",
            className: "cam-btn cam-btn-danger",
            text: "Dismiss",
            on: { click: () => dismissHighlightClip(c) },
          })
        );
      }

      grid.appendChild(
        el(
          "article",
          { className: "cam-hl-item" },
          thumbBtn,
          el(
            "div",
            { className: "cam-hl-body" },
            el(
              "div",
              { className: "cam-hl-meta" },
              el("span", { text: `${c.date} · ${c.time_range || ""}` }),
              el("span", { text: fmtBytes(c.size_bytes) })
            ),
            el("button", {
              type: "button",
              className: "cam-hl-title",
              text: c.title,
              on: { click: () => openHighlightModal(c) },
            }),
            el("p", { className: "cam-hl-blurb", text: c.blurb }),
            el("div", { className: "cam-hl-actions" }, ...actions)
          )
        )
      );
    }
  }

  async function loadHighlights() {
    try {
      const data = await api("/api/cam/archive/highlights?limit=3");
      state.highlights = data.clips || [];
      state.highlightsUpdatedAt = data.updated_at || null;
      if (data.can_pin !== undefined) state.canPin = Boolean(data.can_pin);
      renderHighlights();
    } catch (err) {
      const sec = $("cam-highlights-section");
      if (sec) sec.hidden = true;
    }
  }

  async function dismissHighlightClip(clip) {
    if (!window.confirm(`Dismiss "${clip.title}" (${clip.date})? It will not be re-suggested.`)) return;
    try {
      await api(`/api/cam/archive/highlights/${encodeURIComponent(clip.id)}`, { method: "DELETE" });
      toast("Suggested clip dismissed");
      await loadHighlights();
    } catch (err) {
      toast(`Dismiss failed: ${err.message}`);
    }
  }

  async function scanHighlightsNow() {
    const btn = $("cam-hl-scan-btn");
    if (!btn) return;
    btn.disabled = true;
    btn.textContent = "Scanning...";
    try {
      const res = await api("/api/cam/archive/highlights/scan?days=2", { method: "POST" });
      const s = res.scan || {};
      const builtN = (s.built || []).length;
      toast(builtN ? `Built ${builtN} new suggested clip(s)` : `Scan complete (${s.detected_count || 0} detected)`);
      await loadHighlights();
    } catch (err) {
      toast(`Scan failed: ${err.message}`);
    } finally {
      btn.disabled = false;
      btn.textContent = "Scan Now";
    }
  }

  function openLightbox(kind, url, caption) {
    const dlg = $("cam-lightbox");
    const img = $("lb-img");
    const vid = $("lb-video");
    $("lb-caption").textContent = caption;
    if (kind === "still") {
      vid.pause(); vid.hidden = true;
      img.src = url; img.hidden = false;
    } else {
      img.hidden = true;
      vid.src = url; vid.hidden = false;
    }
    dlg.showModal();
  }

  function openPinModal(target) {
    state.modalTarget = target;
    $("pin-modal-title").textContent = target.mode === "edit" ? "Edit Pinned Favourite" : `Pin ${target.kind === "video" ? "Timelapse" : "Still Frame"}`;
    $("pin-modal-sub").textContent = target.sub || `${target.date}${target.filename ? " \u00B7 " + target.filename : ""}`;
    $("pin-label-input").value = target.label || "";
    $("pin-tag-select").value = target.tag || "";
    $("pin-modal-err").textContent = "";
    $("pin-unpin-btn").hidden = !target.pin_id;
    $("pin-modal").showModal();
  }

  async function savePinModal(ev) {
    ev.preventDefault();
    const t = state.modalTarget;
    if (!t) return;
    const label = $("pin-label-input").value.trim();
    const tag = $("pin-tag-select").value;
    const btn = $("pin-save-btn");
    btn.disabled = true;
    $("pin-modal-err").textContent = "";
    try {
      if (t.mode === "edit" && t.pin_id) {
        await api(`/api/cam/archive/pin/${encodeURIComponent(t.kind)}/${encodeURIComponent(t.pin_id)}`, {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ label, tag }),
        });
        toast("Pin updated");
      } else if (t.mode === "highlight" && t.clip_id) {
        await api(`/api/cam/archive/highlights/${encodeURIComponent(t.clip_id)}/pin`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ label, tag }),
        });
        toast("Suggested clip pinned");
      } else {
        const body = t.kind === "still"
          ? { kind: "still", date: t.date, filename: t.filename, label, tag }
          : { kind: "video", date: t.date, label, tag };
        await api("/api/cam/archive/pin", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body),
        });
        toast(t.kind === "still" ? "Still frame pinned" : "Timelapse pinned");
      }
      $("pin-modal").close();
      await refreshAll(state.day, state.idx);
    } catch (err) {
      $("pin-modal-err").textContent = err.message || "Save failed";
    } finally {
      btn.disabled = false;
    }
  }

  async function deletePinFromModal() {
    const t = state.modalTarget;
    if (!t || !t.pin_id) return;
    const btn = $("pin-unpin-btn");
    btn.disabled = true;
    try {
      await api(`/api/cam/archive/pin/${encodeURIComponent(t.kind)}/${encodeURIComponent(t.pin_id)}`, { method: "DELETE" });
      $("pin-modal").close();
      toast("Unpinned");
      await refreshAll(state.day, state.idx);
    } catch (err) {
      $("pin-modal-err").textContent = err.message || "Unpin failed";
    } finally {
      btn.disabled = false;
    }
  }

  async function selectDay(day, keepIdx = null, focusHhmm = null) {
    if (!day) return;
    state.day = day;
    state.thumbsRenderedDay = null;
    renderDateBar();
    syncUrl();
    try {
      const m = await api(`/api/cam/archive/days/${encodeURIComponent(day)}`);
      state.manifest = m;
      state.canPin = Boolean(m.can_pin);
      renderStillsPanel();
      if (focusHhmm && m.frames.length) {
        const idx = m.frames.findIndex((f) => f.hhmm >= focusHhmm);
        setFrame(idx >= 0 ? idx : m.frames.length - 1);
      } else if (keepIdx !== null && m.frames.length) {
        setFrame(keepIdx);
      }
      renderTimelapsePanel();
    } catch (err) {
      toast(`Could not load ${day}: ${err.message}`);
    }
  }

  async function loadPinned() {
    const data = await api("/api/cam/archive/pinned");
    state.pins = data;
    state.canPin = Boolean(data.can_pin);
    renderPinnedPanel();
  }

  function switchTab(tab, autoJump = true) {
    stopPlay();
    state.tab = tab;
    document.querySelectorAll(".cam-tab").forEach((b) => {
      const on = b.dataset.tab === tab;
      b.classList.toggle("active", on);
      b.setAttribute("aria-selected", on ? "true" : "false");
    });
    $("panel-stills").hidden = tab !== "stills";
    $("panel-timelapses").hidden = tab !== "timelapses";
    $("panel-pinned").hidden = tab !== "pinned";
    $("cam-date-bar").hidden = tab === "pinned";

    if (tab === "pinned") {
      loadPinned().catch((e) => toast(e.message));
    } else if (autoJump && state.days.length) {
      const cur = state.days.find((d) => d.date === state.day);
      if (tab === "timelapses" && (!cur || !cur.has_timelapse)) {
        const best = state.days.find((d) => d.has_timelapse);
        if (best) selectDay(best.date);
      } else if (tab === "stills" && (!cur || !cur.still_count)) {
        const best = state.days.find((d) => d.still_count > 0);
        if (best) selectDay(best.date);
      }
    }
    syncUrl();
  }

  async function refreshAll(preferDay = null, keepIdx = null) {
    const data = await api("/api/cam/archive/days");
    state.days = data.days || [];
    state.counts = data.counts || {};
    state.canPin = Boolean(data.can_pin);
    updateHeader();
    renderDateBar();
    await loadHighlights();

    if (state.tab === "pinned") {
      await loadPinned();
    }
    if (!state.days.length) {
      $("still-empty").textContent = "No archived webcam frames or timelapses found yet.";
      return;
    }
    let target = preferDay && state.days.some((d) => d.date === preferDay) ? preferDay : null;
    if (!target) {
      if (state.tab === "timelapses") target = (state.days.find((d) => d.has_timelapse) || state.days[0]).date;
      else target = (state.days.find((d) => d.still_count > 0) || state.days[0]).date;
    }
    await selectDay(target, keepIdx);
  }

  document.addEventListener("DOMContentLoaded", () => {
    const params = new URLSearchParams(window.location.search);
    const initTab = ["stills", "timelapses", "pinned"].includes(params.get("tab")) ? params.get("tab") : "stills";
    const initDate = params.get("date");

    document.querySelectorAll(".cam-tab").forEach((b) => b.addEventListener("click", () => switchTab(b.dataset.tab, true)));
    $("cam-day-select").addEventListener("change", (e) => selectDay(e.target.value));
    $("cam-date-input").addEventListener("change", (e) => {
      const v = e.target.value;
      if (v) selectDay(v);
    });
    $("cam-prev-day").addEventListener("click", () => {
      const i = state.days.findIndex((d) => d.date === state.day);
      if (i >= 0 && i + 1 < state.days.length) selectDay(state.days[i + 1].date);
    });
    $("cam-next-day").addEventListener("click", () => {
      const i = state.days.findIndex((d) => d.date === state.day);
      if (i > 0) selectDay(state.days[i - 1].date);
    });
    $("cam-latest-btn").addEventListener("click", () => {
      const best = state.tab === "timelapses"
        ? (state.days.find((d) => d.has_timelapse) || state.days[0])
        : (state.days.find((d) => d.still_count > 0) || state.days[0]);
      if (best) selectDay(best.date);
    });
    $("cam-refresh-btn").addEventListener("click", () => refreshAll(state.day, null));
    $("cam-hl-scan-btn")?.addEventListener("click", scanHighlightsNow);
    $("cam-hl-modal-close")?.addEventListener("click", closeHighlightModal);
    $("cam-hl-modal")?.addEventListener("click", (e) => {
      if (e.target === $("cam-hl-modal")) closeHighlightModal();
    });
    $("cam-hl-modal")?.addEventListener("close", () => {
      const vid = $("cam-hl-modal-video");
      if (vid) {
        vid.pause();
        vid.removeAttribute("src");
        vid.load();
      }
    });

    $("still-slider").addEventListener("input", (e) => { stopPlay(); setFrame(Number(e.target.value)); });
    $("still-step-back").addEventListener("click", () => { stopPlay(); setFrame(state.idx - 1); });
    $("still-step-fwd").addEventListener("click", () => { stopPlay(); setFrame(state.idx + 1); });
    $("still-play-btn").addEventListener("click", () => (state.timer ? stopPlay() : startPlay()));
    document.querySelectorAll("[data-fps]").forEach((b) => {
      b.addEventListener("click", () => {
        state.fps = Number(b.dataset.fps) || 3;
        document.querySelectorAll("[data-fps]").forEach((x) => x.classList.toggle("active", x === b));
        if (state.timer) startPlay();
      });
    });
    $("still-thumbs-details").addEventListener("toggle", () => renderThumbs(false));
    $("still-img").addEventListener("click", () => {
      const f = (state.manifest?.frames || [])[state.idx];
      if (f) openLightbox("still", f.url, `${state.day} ${f.time_label}`);
    });
    $("still-pin-btn").addEventListener("click", () => {
      const f = (state.manifest?.frames || [])[state.idx];
      if (!f) return;
      openPinModal({
        mode: f.pinned ? "edit" : "create",
        kind: "still",
        date: state.day,
        filename: f.filename,
        pin_id: f.pin_id,
        label: f.pin_label,
        tag: f.pin_tag,
        sub: `${state.day} \u00B7 ${f.time_label}`,
      });
    });

    document.querySelectorAll(".tl-rate-btn").forEach((b) => {
      b.addEventListener("click", () => {
        state.rate = Number(b.dataset.rate) || 1;
        $("tl-video").playbackRate = state.rate;
        document.querySelectorAll(".tl-rate-btn").forEach((x) => x.classList.toggle("active", x === b));
      });
    });
    $("tl-pin-btn").addEventListener("click", () => {
      const tl = state.manifest?.timelapse;
      if (!tl) return;
      openPinModal({
        mode: tl.pinned ? "edit" : "create",
        kind: "video",
        date: tl.date,
        pin_id: tl.pin_id,
        label: tl.pin_label,
        tag: tl.pin_tag,
        sub: `Daily Timelapse \u00B7 ${tl.date}`,
      });
    });

    document.querySelectorAll(".pin-kind-btn").forEach((b) => {
      b.addEventListener("click", () => {
        state.pinKind = b.dataset.kind;
        document.querySelectorAll(".pin-kind-btn").forEach((x) => x.classList.toggle("active", x === b));
        renderPinnedPanel();
      });
    });

    $("pin-modal-form").addEventListener("submit", savePinModal);
    $("pin-cancel-btn").addEventListener("click", () => $("pin-modal").close());
    $("pin-unpin-btn").addEventListener("click", deletePinFromModal);
    $("lb-close").addEventListener("click", () => { $("lb-video").pause(); $("cam-lightbox").close(); });
    $("cam-lightbox").addEventListener("click", (e) => {
      if (e.target === $("cam-lightbox")) { $("lb-video").pause(); $("cam-lightbox").close(); }
    });

    document.addEventListener("keydown", (e) => {
      if (state.tab !== "stills") return;
      if ($("pin-modal").open || $("cam-lightbox").open) return;
      if (/INPUT|SELECT|TEXTAREA/.test(document.activeElement?.tagName || "")) return;
      if (e.key === "ArrowLeft") { e.preventDefault(); stopPlay(); setFrame(state.idx - 1); }
      else if (e.key === "ArrowRight") { e.preventDefault(); stopPlay(); setFrame(state.idx + 1); }
      else if (e.key === " ") { e.preventDefault(); state.timer ? stopPlay() : startPlay(); }
    });

    switchTab(initTab, false);
    refreshAll(initDate, null).catch((err) => {
      $("cam-stats-bar").textContent = `Error loading archive: ${err.message}`;
    });
  });
})();
