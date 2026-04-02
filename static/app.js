const DESCRIPTION_LIMIT = 280;
const state = {
  tool: null,
  selectedSourceId: null,
  selectedChunkStart: null,
  selectedChunkEnd: null,
  targetFilePath: null,
  targetFileName: null,
  jobLogSizes: {},
  jobStatuses: {},
  showScheduled: true,
  showUnscheduled: true,
  initialFileLoadDone: false,
};

function $(id) {
  return document.getElementById(id);
}

function log(text) {
  const el = $("log");
  el.textContent += (el.textContent ? "\n" : "") + text;
  el.scrollTop = el.scrollHeight;
}

function showMissingSources(missingSources) {
  const modal = $("missing-sources-modal");
  const list = $("missing-sources-list");
  list.innerHTML = missingSources.map((item, index) => `
    <div
      class="missing-source-card"
      data-index="${index}"
      data-filename="${item.filename}"
      data-youtube-video-id="${item.youtube_video_id || ""}"
      data-publish-date="${item.publish_date || ""}"
    >
      <div>${item.filename}</div>
      <div><a href="${item.youtube_url}" target="_blank" rel="noreferrer">${item.youtube_url}</a></div>
      <div>${item.publish_date || "Unknown upload date"}</div>
      <div class="row">
        <input type="text" id="missing-base-name-${index}" placeholder="Human readable source name" />
        <button data-action="submit-missing-source" data-index="${index}">Save</button>
      </div>
    </div>
  `).join("");
  modal.classList.remove("hidden");
}

function hideMissingSources() {
  $("missing-sources-modal").classList.add("hidden");
  $("missing-sources-list").innerHTML = "";
}

function currentShort() {
  return state.tool?.current_short || null;
}

function selectedSource() {
  const short = currentShort();
  if (!short) return null;
  return short.sources.find((source) => source.youtube_video_id === state.selectedSourceId) || null;
}

function youtubeTimestamp(start) {
  return Math.max(0, Math.round(start - 1));
}

function escapeHtml(value) {
  return String(value)
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;");
}

function textareaCharsPerLine() {
  const textarea = $("description");
  if (!textarea) return 1;
  const style = window.getComputedStyle(textarea);
  const canvas = document.createElement("canvas");
  const context = canvas.getContext("2d");
  if (!context) return 1;
  context.font = `${style.fontStyle} ${style.fontVariant} ${style.fontWeight} ${style.fontSize} / ${style.lineHeight} ${style.fontFamily}`;
  const charWidth = context.measureText("0").width || 8;
  const paddingLeft = Number.parseFloat(style.paddingLeft) || 0;
  const paddingRight = Number.parseFloat(style.paddingRight) || 0;
  const borderLeft = Number.parseFloat(style.borderLeftWidth) || 0;
  const borderRight = Number.parseFloat(style.borderRightWidth) || 0;
  const available = textarea.clientWidth - paddingLeft - paddingRight - borderLeft - borderRight;
  return Math.max(1, Math.floor(available / charWidth));
}

function lastVisualLineLength(text, cols) {
  const lines = text.split("\n");
  let current = 0;
  for (const line of lines) {
    if (!line.length) {
      current = 0;
      continue;
    }
    current = line.length % cols;
    if (current === 0) current = cols;
  }
  return current;
}

function renderDescriptionBudget() {
  const textarea = $("description");
  const text = textarea.value || "";
  const used = text.length;
  const remaining = DESCRIPTION_LIMIT - used;
  const ratio = Math.max(0, Math.min(1, used / DESCRIPTION_LIMIT));
  $("description-budget-fill").style.width = `${ratio * 100}%`;
  $("description-budget-fill").style.background = remaining < 0 ? "#b42318" : "#111";
  $("description-budget-text").textContent = `${used} / ${DESCRIPTION_LIMIT}`;
  $("description-budget-text").style.color = remaining < 0 ? "#b42318" : "#555";
  textarea.classList.toggle("over-budget", remaining < 0);

  const cols = textareaCharsPerLine();
  const lastLineLen = text.length ? lastVisualLineLength(text, cols) : 0;
  const roomOnLine = Math.max(0, cols - lastLineLen);
  const spendable = Math.max(0, Math.min(roomOnLine, remaining));
  const empty = Math.max(0, roomOnLine - spendable);
  const guide = $("description-line-guide");

  if (!text.length) {
    const starter = Math.min(cols, DESCRIPTION_LIMIT);
    guide.innerHTML = `<span class="guide-fill">${"·".repeat(starter)}</span>${"·".repeat(Math.max(0, cols - starter))}`;
    guide.classList.remove("over-budget");
    return;
  }

  const prefix = "&nbsp;".repeat(lastLineLen);
  const fill = `<span class="guide-fill">${"·".repeat(spendable)}</span>`;
  const trail = "·".repeat(empty);
  guide.innerHTML = `${prefix}${fill}${trail}`;
  guide.classList.toggle("over-budget", remaining < 0);
}

function renderSelectedLink() {
  const source = selectedSource();
  if (!source || state.selectedChunkStart == null) {
    $("selected-link").textContent = "No exported timeline data yet.";
    return;
  }
  const rounded = youtubeTimestamp(state.selectedChunkStart);
  const url = `https://www.youtube.com/watch?v=${source.youtube_video_id}&t=${rounded}s`;
  $("selected-link").innerHTML = `
    <div class="summary-name">${source.human_name}</div>
    <div class="summary-link"><a href="${url}" target="_blank" rel="noreferrer">${url}</a></div>
  `;
}

function renderQueue() {
  const container = $("short-queue");
  const shorts = state.tool?.shorts || [];
  const visible = shorts.filter((item) => {
    const scheduled = Boolean((item.schedule_date || "").trim());
    return (scheduled && state.showScheduled) || (!scheduled && state.showUnscheduled);
  });

  if (!visible.length) {
    container.innerHTML = "<div class='queue-empty'>No shorts match the current filters.</div>";
    return;
  }

  container.innerHTML = `<ul class="queue-list">${visible.map((item) => {
    const label = item.title || item.filename || item.timeline_key;
    const filename = item.filename || "(no filename)";
    const uploaded = item.upload_date ? `Uploaded: ${item.upload_date}` : "Not uploaded";
    const active = currentShort()?.timeline_key === item.timeline_key ? "active" : "";
    return `
      <li class="queue-item ${active}">
        <div>
          <div class="queue-title">${escapeHtml(label)}</div>
          <div class="queue-meta">${escapeHtml(filename)}</div>
          <div class="queue-meta">${escapeHtml(uploaded)}</div>
        </div>
        <div class="queue-schedule">
          <label for="schedule-${item.timeline_key}">Schedule</label>
          <input type="date" id="schedule-${item.timeline_key}" data-schedule-key="${item.timeline_key}" value="${escapeHtml(item.schedule_date || "")}" />
        </div>
      </li>
    `;
  }).join("")}</ul>`;
}

function buildUploadDescription(platform) {
  const base = $("description").value.trim();
  if (!base) return "";
  if (platform !== "youtube") return base;
  const source = selectedSource();
  if (!source || state.selectedChunkStart == null) return base;
  const rounded = youtubeTimestamp(state.selectedChunkStart);
  const url = `https://www.youtube.com/watch?v=${source.youtube_video_id}&t=${rounded}s`;
  return `${base}\n\n${source.human_name}\n${url}`;
}

function renderSources() {
  const short = currentShort();
  const container = $("sources");
  const subtitles = $("subtitles-view");
  if (!short) {
    container.innerHTML = "<p class='message'>No exported timeline data yet.</p>";
    subtitles.textContent = "No exported timeline data yet.";
    renderSelectedLink();
      return;
  }
  subtitles.textContent = short.subtitles || "";
  container.innerHTML = `<ul class="source-list">${short.sources.map((source) => `
    <li class="source-card ${state.selectedSourceId === source.youtube_video_id ? "active" : ""}">
      <div class="source-name">${source.human_name}</div>
      <div class="source-meta">
        <div>${source.filename}</div>
        <div><a href="https://www.youtube.com/watch?v=${source.youtube_video_id}" target="_blank" rel="noreferrer">${source.youtube_video_id}</a></div>
      </div>
      <div class="chunk-list">
        ${source.chunks.map((chunk) => `
          <button
            class="${state.selectedSourceId === source.youtube_video_id && state.selectedChunkStart === chunk.start && state.selectedChunkEnd === chunk.end ? "selected" : ""}"
            data-source-id="${source.youtube_video_id}"
            data-start="${chunk.start}"
            data-end="${chunk.end}"
          >${chunk.start} - ${chunk.end}</button>
        `).join("")}
      </div>
    </li>
  `).join("")}</ul>`;
  renderSelectedLink();
}

function renderState() {
  const latestPath = state.tool?.latest_short_path || null;
  const latestName = state.tool?.latest_short_name || "(none)";
  if (!state.targetFilePath) {
    state.targetFilePath = latestPath;
    state.targetFileName = latestName;
  }
  const label = state.targetFileName || "(none)";
  $("target-short").textContent = label;
  const short = currentShort();
  $("description").value = short?.description || "";
  renderDescriptionBudget();
  if (short) {
    const selectedSource = short.sources.find((source) => source.youtube_video_id === state.selectedSourceId);
    const selectedChunk = selectedSource?.chunks.find((chunk) => chunk.start === state.selectedChunkStart && chunk.end === state.selectedChunkEnd);
    if (!selectedSource || !selectedChunk) {
      state.selectedSourceId = short.selected_source_id;
      state.selectedChunkStart = short.selected_chunk_start;
      const fallbackSource = short.sources.find((source) => source.youtube_video_id === state.selectedSourceId);
      const fallbackChunk = fallbackSource?.chunks.find((chunk) => chunk.start === state.selectedChunkStart);
      state.selectedChunkEnd = fallbackChunk?.end ?? null;
    }
  }
  renderSources();
  renderQueue();
  const available = new Set((state.tool?.providers || []).map((provider) => provider.name));
  [
    ["open-codex", "codex"],
    ["open-gemini", "gemini"],
    ["open-claude", "claude"],
  ].forEach(([id, provider]) => {
    $(id).disabled = !available.has(provider);
  });
}

async function refreshState() {
  const response = await fetch("/api/tool/state");
  const payload = await response.json();
  state.tool = payload;
  renderState();
  if (!state.initialFileLoadDone && state.targetFileName) {
    state.initialFileLoadDone = true;
    loadFromFilename(false).catch((error) => {
      if (error?.payload?.error === "missing_sources") {
        showMissingSources(error.payload.missing_sources || []);
        log("Missing source names need to be filled in before loading that file.");
        return;
      }
      log(String(error));
    });
  }
}

async function postJson(url, body) {
  const response = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body || {}),
  });
  const payload = await response.json();
  if (!response.ok) {
    const error = new Error(payload.error || "Request failed.");
    error.payload = payload;
    throw error;
  }
  return payload;
}

async function masterSelectedFile() {
  if (!state.targetFilePath) {
    throw new Error("No file selected to master.");
  }
  log(`Mastering ${state.targetFileName || state.targetFilePath}...`);
  const payload = await postJson("/api/tool/master-file", { video_path: state.targetFilePath });
  state.tool = payload.state;
  renderState();
  log(payload.stdout?.trim() || "Mastering complete.");
}

function pickFile() {
  log("Opening file picker...");
  fetch("/api/tool/pick-file")
    .then((response) => response.json().then((payload) => ({ response, payload })))
    .then(({ response, payload }) => {
      if (!response.ok) {
        throw new Error(payload.error || "Failed to choose file.");
      }
      state.targetFilePath = payload.path;
      state.targetFileName = payload.filename;
      if (payload.state) {
        state.tool = payload.state;
      }
      if (payload.short) {
        state.selectedSourceId = payload.short.selected_source_id ?? null;
        state.selectedChunkStart = payload.short.selected_chunk_start ?? null;
        const selectedSource = payload.short.sources?.find((source) => source.youtube_video_id === state.selectedSourceId);
        const selectedChunk = selectedSource?.chunks?.find((chunk) => chunk.start === state.selectedChunkStart);
        state.selectedChunkEnd = selectedChunk?.end ?? null;
      }
      renderState();
      log(`Selected ${state.targetFileName}.`);
      if (payload.missing_sources?.length) {
        showMissingSources(payload.missing_sources);
        log(`Matched ${payload.mapped_timeline_key}, but source names need to be filled in before loading.`);
      } else if (payload.mapped_timeline_key) {
        if (payload.auto_exported) {
          log(`Loaded ${state.targetFileName} by refreshing timeline ${payload.mapped_timeline_key}.`);
        } else {
          log(`Loaded existing exported data for ${state.targetFileName}.`);
        }
      } else {
        log(`No timeline id known for that mp4: ${state.targetFileName}.`);
      }
    })
    .catch((error) => log(String(error)));
}

async function loadFromFilename(forceRefresh) {
  if (!state.targetFileName) {
    throw new Error("No selected filename.");
  }
  const payload = await postJson("/api/tool/load-file", {
    filename: state.targetFileName,
    force_refresh: forceRefresh,
  });
  state.tool = payload.state;
  if (payload.short) {
    state.selectedSourceId = payload.short.selected_source_id ?? null;
    state.selectedChunkStart = payload.short.selected_chunk_start ?? null;
    const selectedSource = payload.short.sources?.find((source) => source.youtube_video_id === state.selectedSourceId);
    const selectedChunk = selectedSource?.chunks?.find((chunk) => chunk.start === state.selectedChunkStart);
    state.selectedChunkEnd = selectedChunk?.end ?? null;
  }
  renderState();
  if (!payload.mapped_timeline_key) {
    log(`No timeline id known for that mp4: ${state.targetFileName}.`);
    return;
  }
  if (payload.auto_exported) {
    log(`Loaded ${state.targetFileName} by refreshing timeline ${payload.mapped_timeline_key}.`);
  } else {
    log(`Loaded existing exported data for ${state.targetFileName}.`);
  }
}

async function exportTimelineData() {
  log("Exporting timeline data...");
  try {
    const payload = await postJson("/api/tool/export", {});
    state.tool = payload.state;
    const short = payload.short;
    if (short?.filename) {
      state.targetFileName = short.filename;
      state.targetFilePath = `/Volumes/Mac-Windows/Moloclips/Shorts/${short.filename}`;
    }
    state.selectedSourceId = short?.selected_source_id ?? null;
    state.selectedChunkStart = short?.selected_chunk_start ?? null;
    const selectedSource = short?.sources?.find((source) => source.youtube_video_id === state.selectedSourceId);
    const selectedChunk = selectedSource?.chunks?.find((chunk) => chunk.start === state.selectedChunkStart);
    state.selectedChunkEnd = selectedChunk?.end ?? null;
    renderState();
    log(`Exported timeline data for ${short.timeline_key}.`);
  } catch (error) {
    if (error?.payload?.error === "missing_sources") {
      showMissingSources(error.payload.missing_sources || []);
      log("Missing source names need to be filled in before export.");
      return;
    }
    throw error;
  }
}

async function saveDescription() {
  const short = currentShort();
  if (!short) {
    log("No short to save.");
    return;
  }
  const payload = await postJson("/api/tool/save-description", {
    timeline_key: short.timeline_key,
    description: $("description").value,
  });
  state.tool = payload.state;
  renderState();
  log(`Saved description for ${short.timeline_key}.`);
}

async function saveScheduleDate(timelineKey, scheduleDate) {
  const payload = await postJson("/api/tool/save-schedule", {
    timeline_key: timelineKey,
    schedule_date: scheduleDate,
  });
  state.tool = payload.state;
  renderState();
}

async function uploadToPlatform(platform) {
  const short = currentShort();
  if (!state.targetFilePath) {
    throw new Error("No file selected.");
  }
  const description = buildUploadDescription(platform);
  if (!description) {
    throw new Error("Description is required before upload.");
  }
  log(`Uploading ${platform} for ${state.targetFileName || state.targetFilePath}...`);
  const payload = await postJson("/api/tool/upload-platform", {
    platform,
    video_path: state.targetFilePath,
    description,
    timeline_key: short?.timeline_key || "",
  });
  state.tool = payload.state;
  renderState();
  log(payload.note || `${platform} upload finished.`);
}

async function runAi(provider) {
  if (!currentShort()) {
    log("No short data available yet.");
    return;
  }
  const payload = await postJson("/api/tool/ai", { provider });
  const job = payload.job;
  state.jobLogSizes[job.id] = 0;
  state.jobStatuses[job.id] = job.status;
  log(`[${provider}] started job ${job.id}`);
}

async function refreshJobs() {
  const response = await fetch("/api/tool/jobs");
  const payload = await response.json();
  for (const job of payload.jobs || []) {
    const previousSize = state.jobLogSizes[job.id] || 0;
    const nextLog = job.log || "";
    if (nextLog.length > previousSize) {
      const delta = nextLog.slice(previousSize).trim();
      if (delta) {
        log(`[${job.provider}] ${delta}`);
      }
      state.jobLogSizes[job.id] = nextLog.length;
    }
    if (state.jobStatuses[job.id] && state.jobStatuses[job.id] !== job.status) {
      log(`[${job.provider}] ${job.status}`);
    }
    state.jobStatuses[job.id] = job.status;
  }
}

document.addEventListener("click", (event) => {
  const modalButton = event.target.closest("button[data-action='submit-missing-source']");
  if (modalButton) {
    const index = Number(modalButton.dataset.index);
    const card = modalButton.closest(".missing-source-card");
    const filename = card?.dataset.filename || "";
    const publishDate = card?.dataset.publishDate || "";
    const youtubeVideoId = card?.dataset.youtubeVideoId || "";
    const input = $(`missing-base-name-${index}`);
    const baseName = input?.value.trim();
    if (!baseName) {
      log("Human readable source name is required.");
      return;
    }
    postJson("/api/tool/add-source", {
      filename,
      youtube_video_id: youtubeVideoId,
      base_name: baseName,
      publish_date: publishDate,
    }).then(async () => {
      card?.remove();
      if (!$("missing-sources-list").children.length) {
        hideMissingSources();
        await loadFromFilename(true);
      }
    }).catch((error) => log(String(error)));
    return;
  }
  const button = event.target.closest("button[data-source-id]");
  if (!button) return;
  state.selectedSourceId = button.dataset.sourceId;
  state.selectedChunkStart = Number(button.dataset.start);
  state.selectedChunkEnd = Number(button.dataset.end);
  renderSources();
});

document.addEventListener("change", (event) => {
  const input = event.target.closest("input[data-schedule-key]");
  if (input) {
    saveScheduleDate(input.dataset.scheduleKey, input.value || "")
      .then(() => log(`Saved schedule for ${input.dataset.scheduleKey}.`))
      .catch((error) => log(String(error)));
    return;
  }
  if (event.target === $("show-scheduled")) {
    state.showScheduled = event.target.checked;
    renderQueue();
    return;
  }
  if (event.target === $("show-unscheduled")) {
    state.showUnscheduled = event.target.checked;
    renderQueue();
  }
});

document.addEventListener("DOMContentLoaded", async () => {
  $("master-file").addEventListener("click", () => masterSelectedFile().catch((error) => log(String(error))));
  $("pick-file").addEventListener("click", pickFile);
  $("refresh-from-file").addEventListener("click", () => loadFromFilename(true).catch((error) => {
    if (error?.payload?.error === "missing_sources") {
      showMissingSources(error.payload.missing_sources || []);
      log("Missing source names need to be filled in before refreshing that file.");
      return;
    }
    log(String(error));
  }));
  $("export-timeline").addEventListener("click", () => exportTimelineData().catch((error) => log(String(error))));
  $("upload-youtube").addEventListener("click", () => uploadToPlatform("youtube").catch((error) => log(String(error))));
  $("upload-tiktok").addEventListener("click", () => uploadToPlatform("tiktok").catch((error) => log(String(error))));
  $("upload-twitter").addEventListener("click", () => uploadToPlatform("x").catch((error) => log(String(error))));
  $("upload-instagram").addEventListener("click", () => uploadToPlatform("instagram").catch((error) => log(String(error))));
  $("save-description").addEventListener("click", () => saveDescription().catch((error) => log(String(error))));
  $("description").addEventListener("input", renderDescriptionBudget);
  $("open-codex").addEventListener("click", () => runAi("codex").catch((error) => log(String(error))));
  $("open-gemini").addEventListener("click", () => runAi("gemini").catch((error) => log(String(error))));
  $("open-claude").addEventListener("click", () => runAi("claude").catch((error) => log(String(error))));
  $("show-scheduled").checked = state.showScheduled;
  $("show-unscheduled").checked = state.showUnscheduled;
  window.addEventListener("resize", renderDescriptionBudget);
  await refreshState();
  await refreshJobs().catch(() => {});
  window.setInterval(() => {
    refreshJobs().catch(() => {});
  }, 1500);
});
