"use strict";

const state = {
  mode: null, // "preset" | "upload"
  presetId: null,
  uploadedFile: null,
  maxUploadBytes: 5 * 1024 * 1024,
  analysis: null,
  selectedChannel: null,
};

const els = {
  versionBadge: document.getElementById("version-badge"),
  modeIndicator: document.getElementById("mode-indicator"),
  uploadLimitHint: document.getElementById("upload-limit-hint"),
  presetGrid: document.getElementById("preset-grid"),
  powerlineSelect: document.getElementById("powerline-select"),
  remediateCheckbox: document.getElementById("remediate-checkbox"),
  dropzone: document.getElementById("dropzone"),
  fileInput: document.getElementById("edf-file-input"),
  errorBox: document.getElementById("error-box"),
  resultsSection: document.getElementById("results-section"),
  verdictBadge: document.getElementById("verdict-badge"),
  verdictTitle: document.getElementById("verdict-title"),
  verdictSummary: document.getElementById("verdict-summary"),
  remediationStrip: document.getElementById("remediation-strip"),
  btnCsv: document.getElementById("btn-download-csv"),
  btnParquet: document.getElementById("btn-download-parquet"),
  channelSelect: document.getElementById("channel-select"),
  showRaw: document.getElementById("show-raw-checkbox"),
  showFiltered: document.getElementById("show-filtered-checkbox"),
  showBursts: document.getElementById("show-bursts-checkbox"),
  burstChip: document.getElementById("burst-summary-chip"),
  psdChip: document.getElementById("psd-summary-chip"),
  waveformCanvas: document.getElementById("waveform-canvas"),
  psdCanvas: document.getElementById("psd-canvas"),
  qcTableBody: document.getElementById("qc-table-body"),
  telemetryStats: document.getElementById("telemetry-stats"),
  telemetryTools: document.getElementById("telemetry-tools"),
  btnRefreshTelemetry: document.getElementById("btn-refresh-telemetry"),
};

function showError(message) {
  els.errorBox.textContent = message;
  els.errorBox.classList.remove("hidden");
}

function clearError() {
  els.errorBox.textContent = "";
  els.errorBox.classList.add("hidden");
}

function formatBytes(bytes) {
  if (!bytes || bytes <= 0) return "bounded";
  const mb = bytes / (1024 * 1024);
  return `${mb.toFixed(mb >= 10 ? 0 : 1)} MB`;
}

function badgeClass(status) {
  if (status === "PASS") return "pill pill-pass";
  if (status === "WARN") return "pill pill-warn";
  return "pill pill-fail";
}

async function fetchJson(url, options = {}) {
  const resp = await fetch(url, options);
  if (!resp.ok) {
    let detail = `Request failed (${resp.status})`;
    try {
      const errBody = await resp.json();
      if (errBody && errBody.detail) detail = String(errBody.detail);
    } catch {
      // ignore parse errors
    }
    throw new Error(detail);
  }
  return resp.json();
}

async function init() {
  try {
    const [health, presetPayload] = await Promise.all([
      fetchJson("/health"),
      fetchJson("/v1/demo/presets"),
    ]);

    els.versionBadge.textContent = `v${health.version}`;
    state.maxUploadBytes = presetPayload.max_upload_bytes || health.max_upload_bytes || state.maxUploadBytes;
    const isPublic = Boolean(health.public_demo_mode);
    els.modeIndicator.textContent = isPublic ? "Public Demo Mode (Stateless)" : "Local Mode";
    els.modeIndicator.className = isPublic ? "pill pill-pass" : "pill pill-muted";

    const durHint =
      presetPayload.max_duration_sec > 0 ? ` · max ${presetPayload.max_duration_sec}s duration` : "";
    els.uploadLimitHint.textContent = `Max ${formatBytes(state.maxUploadBytes)}${durHint} · processed strictly in memory`;

    renderPresets(presetPayload.presets || []);
    await refreshTelemetry();
    // Auto-load the 60 Hz hum preset so first-time visitors immediately see live before/after DSP!
    await runPreset("powerline_60hz");
  } catch (err) {
    showError(`Failed to initialize playground: ${err.message}`);
  }
}

function renderPresets(presets) {
  els.presetGrid.textContent = "";
  presets.forEach((preset) => {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "preset-btn";
    btn.dataset.presetId = preset.id;

    const top = document.createElement("div");
    top.className = "preset-top";

    const title = document.createElement("span");
    title.className = "preset-title";
    title.textContent = preset.label;

    const badge = document.createElement("span");
    badge.className = badgeClass(preset.expected_verdict);
    badge.textContent = preset.expected_verdict;

    top.append(title, badge);

    const desc = document.createElement("span");
    desc.className = "preset-desc";
    desc.textContent = preset.description;

    btn.append(top, desc);
    btn.addEventListener("click", () => runPreset(preset.id));
    els.presetGrid.appendChild(btn);
  });
}

function highlightActivePreset(presetId) {
  document.querySelectorAll(".preset-btn").forEach((el) => {
    el.classList.toggle("active", el.dataset.presetId === presetId);
  });
}

async function runPreset(presetId) {
  clearError();
  state.mode = "preset";
  state.presetId = presetId;
  state.uploadedFile = null;
  highlightActivePreset(presetId);

  const powerlineHz = encodeURIComponent(els.powerlineSelect.value);
  const autoRemediate = els.remediateCheckbox.checked ? "true" : "false";
  try {
    const data = await fetchJson(
      `/v1/demo/preset/${encodeURIComponent(presetId)}?powerline_hz=${powerlineHz}&auto_remediate=${autoRemediate}`,
      { method: "POST" }
    );
    renderAnalysis(data);
    await refreshTelemetry();
  } catch (err) {
    showError(err.message);
  }
}

async function runUploadedFile(file) {
  clearError();
  if (!file) return;
  if (file.size > state.maxUploadBytes) {
    showError(`File exceeds maximum allowed size of ${formatBytes(state.maxUploadBytes)}.`);
    return;
  }

  state.mode = "upload";
  state.presetId = null;
  state.uploadedFile = file;
  highlightActivePreset(null);

  const powerlineHz = encodeURIComponent(els.powerlineSelect.value);
  const autoRemediate = els.remediateCheckbox.checked ? "true" : "false";
  const form = new FormData();
  form.append("file", file, file.name);

  try {
    const data = await fetchJson(
      `/v1/demo/analyze-upload?powerline_hz=${powerlineHz}&auto_remediate=${autoRemediate}`,
      { method: "POST", body: form }
    );
    renderAnalysis(data);
    await refreshTelemetry();
  } catch (err) {
    showError(err.message);
  }
}

function renderAnalysis(data) {
  state.analysis = data;
  els.resultsSection.classList.remove("hidden");

  const status = data.quality_report.overall_status;
  els.verdictBadge.textContent = status;
  els.verdictBadge.className = `verdict-badge ${status}`;

  const titleMap = {
    VERIFIED_AND_READY: "Verified & Ready for Export",
    REMEDIATED_AND_READY: "Auto-Remediated & Ready for Export",
    BLOCKED: "Export Blocked by Biomedical Safety Gate",
  };
  els.verdictTitle.textContent = titleMap[data.workflow_status] || data.workflow_status;
  els.verdictSummary.textContent = data.quality_report.summary;

  els.btnCsv.disabled = !data.export_allowed;
  els.btnParquet.disabled = !data.export_allowed;

  renderRemediationStrip(data);
  populateChannelSelector(data);
  renderQcTable(data);
  renderCharts();
}

function renderRemediationStrip(data) {
  els.remediationStrip.textContent = "";
  const items = [
    `Duration: ${data.header.duration_sec}s`,
    `Channels: ${data.header.num_channels}`,
    `Patient ID: ${data.header.patient_id}`,
  ];
  const rem = data.remediation_applied;
  if (rem && rem.applied) {
    const steps = [];
    if (rem.remove_dc) steps.push("DC Removal");
    if (rem.notch_hz) steps.push(`${rem.notch_hz} Hz Zero-Phase Notch`);
    if (rem.bandpass) steps.push("20-450 Hz Butterworth Bandpass");
    items.push(`DSP Applied: ${steps.join(" + ")}`);
  } else if (!data.export_allowed) {
    items.push("Safety Gate: Unrecoverable artifact — export disabled");
  } else {
    items.push("DSP Applied: None needed (clean signal)");
  }

  items.forEach((txt) => {
    const span = document.createElement("span");
    span.className = "pill pill-muted";
    span.textContent = txt;
    els.remediationStrip.appendChild(span);
  });
}

function populateChannelSelector(data) {
  const channels = Object.keys(data.visualizations || {});
  els.channelSelect.textContent = "";
  channels.forEach((ch) => {
    const opt = document.createElement("option");
    opt.value = ch;
    opt.textContent = ch;
    els.channelSelect.appendChild(opt);
  });

  // Prefer the first WARN/FAIL channel so the most interesting artifact is immediately shown!
  const interesting = (data.quality_report.channels || []).find((c) => c.status !== "PASS");
  state.selectedChannel = interesting ? interesting.channel : channels[0] || null;
  if (state.selectedChannel) {
    els.channelSelect.value = state.selectedChannel;
  }
}

function renderQcTable(data) {
  els.qcTableBody.textContent = "";
  const postMap = {};
  if (data.post_remediation_quality && data.post_remediation_quality.channels) {
    data.post_remediation_quality.channels.forEach((c) => {
      postMap[c.channel] = c;
    });
  }

  (data.quality_report.channels || []).forEach((ch) => {
    const post = postMap[ch.channel];
    const tr = document.createElement("tr");

    const tdName = document.createElement("td");
    const code = document.createElement("code");
    code.textContent = ch.channel;
    tdName.appendChild(code);

    const tdStatus = document.createElement("td");
    const badge = document.createElement("span");
    badge.className = badgeClass(ch.status);
    badge.textContent = ch.status;
    tdStatus.appendChild(badge);
    if (post && post.status !== ch.status) {
      const afterBadge = document.createElement("span");
      afterBadge.className = "delta-after";
      afterBadge.textContent = `→ ${post.status}`;
      tdStatus.appendChild(afterBadge);
    }

    const mkMetric = (beforeVal, afterVal, suffix = "") => {
      const td = document.createElement("td");
      td.textContent = `${beforeVal}${suffix}`;
      if (post && afterVal !== undefined && Math.abs(afterVal - beforeVal) >= 0.05) {
        const delta = document.createElement("span");
        delta.className = "delta-after";
        delta.textContent = `→ ${afterVal}${suffix}`;
        td.appendChild(delta);
      }
      return td;
    };

    const tdNotes = document.createElement("td");
    if (ch.issues && ch.issues.length > 0) {
      tdNotes.textContent = [...ch.issues, ...(ch.recommended_actions || [])].join(" ");
    } else {
      tdNotes.textContent = "All biomedical signal quality thresholds passed.";
    }

    tr.append(
      tdName,
      tdStatus,
      mkMetric(ch.rms_uv, post ? post.rms_uv : undefined),
      mkMetric(ch.dc_offset_uv, post ? post.dc_offset_uv : undefined),
      mkMetric(ch.powerline_noise_ratio_pct, post ? post.powerline_noise_ratio_pct : undefined, "%"),
      mkMetric(ch.flatline_ratio_pct, post ? post.flatline_ratio_pct : undefined, "%"),
      mkMetric(ch.clipping_ratio_pct, post ? post.clipping_ratio_pct : undefined, "%"),
      mkMetric(ch.estimated_snr_db, post ? post.estimated_snr_db : undefined),
      tdNotes
    );
    els.qcTableBody.appendChild(tr);
  });
}

function renderCharts() {
  if (!state.analysis || !state.selectedChannel) return;
  const viz = state.analysis.visualizations[state.selectedChannel];
  const act = state.analysis.activations[state.selectedChannel];
  if (!viz) return;

  const bursts = (act && act.activations) || [];
  els.burstChip.textContent = `${bursts.length} contraction burst${bursts.length === 1 ? "" : "s"}`;
  els.psdChip.textContent = `Mains marker: ${state.analysis.quality_report.powerline_hz} Hz`;

  drawWaveformCanvas(els.waveformCanvas, viz, bursts);
  drawPsdCanvas(els.psdCanvas, viz, state.analysis.quality_report.powerline_hz);
}

function drawWaveformCanvas(canvas, viz, bursts) {
  const ctx = canvas.getContext("2d");
  const W = canvas.width;
  const H = canvas.height;
  const pad = { top: 18, right: 20, bottom: 32, left: 62 };
  const plotW = W - pad.left - pad.right;
  const plotH = H - pad.top - pad.bottom;

  ctx.clearRect(0, 0, W, H);
  ctx.fillStyle = "#090e16";
  ctx.fillRect(0, 0, W, H);

  const raw = viz.raw_waveform;
  const proc = viz.processed_waveform;
  const showRaw = els.showRaw.checked;
  const showFiltered = els.showFiltered.checked && Boolean(proc);
  const showBursts = els.showBursts.checked;

  const times = raw.time_s || [];
  if (times.length === 0) return;

  const maxT = Math.max(times[times.length - 1], 0.001);
  const allVals = [];
  if (showRaw) allVals.push(...raw.min_uv, ...raw.max_uv);
  if (showFiltered && proc) allVals.push(...proc.min_uv, ...proc.max_uv);
  if (allVals.length === 0) allVals.push(-100, 100);

  let minY = Math.min(...allVals);
  let maxY = Math.max(...allVals);
  if (Math.abs(maxY - minY) < 1e-3) {
    minY -= 50;
    maxY += 50;
  } else {
    const margin = (maxY - minY) * 0.08;
    minY -= margin;
    maxY += margin;
  }

  const xOf = (t) => pad.left + (t / maxT) * plotW;
  const yOf = (v) => pad.top + plotH - ((v - minY) / (maxY - minY)) * plotH;

  // Grid lines & axes
  ctx.strokeStyle = "#1d2a3f";
  ctx.lineWidth = 1;
  ctx.font = "11px ui-monospace, monospace";
  ctx.fillStyle = "#93a4be";

  for (let i = 0; i <= 4; i++) {
    const val = minY + ((maxY - minY) * i) / 4;
    const y = yOf(val);
    ctx.beginPath();
    ctx.moveTo(pad.left, y);
    ctx.lineTo(W - pad.right, y);
    ctx.stroke();
    ctx.textAlign = "right";
    ctx.fillText(`${val.toFixed(0)}`, pad.left - 8, y + 4);
  }

  for (let i = 0; i <= 6; i++) {
    const tVal = (maxT * i) / 6;
    const x = xOf(tVal);
    ctx.beginPath();
    ctx.moveTo(x, pad.top);
    ctx.lineTo(x, H - pad.bottom);
    ctx.stroke();
    ctx.textAlign = "center";
    ctx.fillText(`${tVal.toFixed(1)}s`, x, H - 10);
  }

  // Zero line if in range
  if (minY < 0 && maxY > 0) {
    ctx.strokeStyle = "#334766";
    ctx.beginPath();
    ctx.moveTo(pad.left, yOf(0));
    ctx.lineTo(W - pad.right, yOf(0));
    ctx.stroke();
  }

  // Shaded muscle contraction bursts
  if (showBursts && bursts.length > 0) {
    ctx.fillStyle = "rgba(34, 197, 94, 0.16)";
    ctx.strokeStyle = "rgba(34, 197, 94, 0.45)";
    bursts.forEach((b) => {
      const x0 = xOf(b.onset_sec);
      const x1 = xOf(b.offset_sec);
      ctx.fillRect(x0, pad.top, Math.max(2, x1 - x0), plotH);
      ctx.strokeRect(x0, pad.top, Math.max(2, x1 - x0), plotH);
    });
  }

  const drawEnvelope = (wf, strokeColor, fillColor) => {
    const n = wf.time_s.length;
    if (n === 0) return;
    ctx.beginPath();
    for (let i = 0; i < n; i++) {
      const x = xOf(wf.time_s[i]);
      const y = yOf(wf.max_uv[i]);
      if (i === 0) ctx.moveTo(x, y);
      else ctx.lineTo(x, y);
    }
    for (let i = n - 1; i >= 0; i--) {
      ctx.lineTo(xOf(wf.time_s[i]), yOf(wf.min_uv[i]));
    }
    ctx.closePath();
    ctx.fillStyle = fillColor;
    ctx.fill();

    ctx.beginPath();
    for (let i = 0; i < n; i++) {
      const x = xOf(wf.time_s[i]);
      const y = yOf(wf.mean_uv[i]);
      if (i === 0) ctx.moveTo(x, y);
      else ctx.lineTo(x, y);
    }
    ctx.strokeStyle = strokeColor;
    ctx.lineWidth = 1.4;
    ctx.stroke();
  };

  if (showRaw) {
    drawEnvelope(raw, "rgba(249, 115, 22, 0.9)", "rgba(249, 115, 22, 0.32)");
  }
  if (showFiltered && proc) {
    drawEnvelope(proc, "rgba(56, 189, 248, 0.95)", "rgba(56, 189, 248, 0.35)");
  }
}

function drawPsdCanvas(canvas, viz, powerlineHz) {
  const ctx = canvas.getContext("2d");
  const W = canvas.width;
  const H = canvas.height;
  const pad = { top: 18, right: 20, bottom: 32, left: 62 };
  const plotW = W - pad.left - pad.right;
  const plotH = H - pad.top - pad.bottom;

  ctx.clearRect(0, 0, W, H);
  ctx.fillStyle = "#090e16";
  ctx.fillRect(0, 0, W, H);

  const rawPsd = viz.raw_psd;
  const procPsd = viz.processed_psd;
  const freqs = rawPsd.freqs_hz || [];
  if (freqs.length === 0) return;

  const maxF = Math.max(freqs[freqs.length - 1], 100);
  const xOf = (f) => pad.left + (f / maxF) * plotW;
  const yOf = (p) => pad.top + plotH - (Math.min(100, Math.max(0, p)) / 100) * plotH;

  ctx.strokeStyle = "#1d2a3f";
  ctx.lineWidth = 1;
  ctx.font = "11px ui-monospace, monospace";
  ctx.fillStyle = "#93a4be";

  for (let p = 0; p <= 100; p += 25) {
    const y = yOf(p);
    ctx.beginPath();
    ctx.moveTo(pad.left, y);
    ctx.lineTo(W - pad.right, y);
    ctx.stroke();
    ctx.textAlign = "right";
    ctx.fillText(`${p}%`, pad.left - 8, y + 4);
  }

  for (let f = 0; f <= maxF; f += 50) {
    const x = xOf(f);
    ctx.beginPath();
    ctx.moveTo(x, pad.top);
    ctx.lineTo(x, H - pad.bottom);
    ctx.stroke();
    ctx.textAlign = "center";
    ctx.fillText(`${f} Hz`, x, H - 10);
  }

  // Highlight 50/60 Hz mains frequency marker
  if (powerlineHz <= maxF) {
    const mx = xOf(powerlineHz);
    ctx.save();
    ctx.setLineDash([4, 4]);
    ctx.strokeStyle = "rgba(245, 158, 11, 0.75)";
    ctx.beginPath();
    ctx.moveTo(mx, pad.top);
    ctx.lineTo(mx, H - pad.bottom);
    ctx.stroke();
    ctx.fillStyle = "#f59e0b";
    ctx.textAlign = "left";
    ctx.fillText(`${powerlineHz} Hz`, mx + 4, pad.top + 12);
    ctx.restore();
  }

  const drawCurve = (psd, strokeColor, fillColor) => {
    if (!psd || !psd.freqs_hz || psd.freqs_hz.length === 0) return;
    ctx.beginPath();
    psd.freqs_hz.forEach((f, idx) => {
      const x = xOf(f);
      const y = yOf(psd.power_norm[idx]);
      if (idx === 0) ctx.moveTo(x, y);
      else ctx.lineTo(x, y);
    });
    ctx.strokeStyle = strokeColor;
    ctx.lineWidth = 1.8;
    ctx.stroke();

    ctx.lineTo(xOf(psd.freqs_hz[psd.freqs_hz.length - 1]), H - pad.bottom);
    ctx.lineTo(xOf(psd.freqs_hz[0]), H - pad.bottom);
    ctx.closePath();
    ctx.fillStyle = fillColor;
    ctx.fill();
  };

  if (els.showRaw.checked) {
    drawCurve(rawPsd, "rgba(249, 115, 22, 0.92)", "rgba(249, 115, 22, 0.16)");
  }
  if (els.showFiltered.checked && procPsd) {
    drawCurve(procPsd, "rgba(56, 189, 248, 0.95)", "rgba(56, 189, 248, 0.2)");
  }
}

async function triggerDownload(format) {
  clearError();
  const powerlineHz = encodeURIComponent(els.powerlineSelect.value);
  const autoRemediate = els.remediateCheckbox.checked ? "true" : "false";
  const fmt = encodeURIComponent(format);

  let resp;
  try {
    if (state.mode === "preset" && state.presetId) {
      resp = await fetch(
        `/v1/demo/export-preset/${encodeURIComponent(state.presetId)}?output_format=${fmt}&powerline_hz=${powerlineHz}&auto_remediate=${autoRemediate}`,
        { method: "POST" }
      );
    } else if (state.mode === "upload" && state.uploadedFile) {
      const form = new FormData();
      form.append("file", state.uploadedFile, state.uploadedFile.name);
      resp = await fetch(
        `/v1/demo/export-upload?output_format=${fmt}&powerline_hz=${powerlineHz}&auto_remediate=${autoRemediate}`,
        { method: "POST", body: form }
      );
    } else {
      return;
    }

    if (!resp.ok) {
      let detail = `Export failed (${resp.status})`;
      try {
        const err = await resp.json();
        if (err && err.detail) detail = String(err.detail);
      } catch {
        // ignore
      }
      throw new Error(detail);
    }

    const blob = await resp.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = format === "parquet" ? "emg_verified.parquet" : "emg_verified.csv";
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
    await refreshTelemetry();
  } catch (err) {
    showError(err.message);
  }
}

async function refreshTelemetry() {
  try {
    const summary = await fetchJson("/v1/telemetry/summary");
    els.telemetryStats.textContent = "";
    const verdicts = summary.qc_verdicts || {};
    const kpis = [
      { label: "Total Spans", value: summary.total_spans ?? 0 },
      { label: "QC PASS", value: verdicts.PASS ?? 0 },
      { label: "QC WARN", value: verdicts.WARN ?? 0 },
      { label: "QC FAIL", value: verdicts.FAIL ?? 0 },
    ];
    kpis.forEach((k) => {
      const box = document.createElement("div");
      box.className = "kpi-box";
      const val = document.createElement("div");
      val.className = "kpi-value";
      val.textContent = String(k.value);
      const lbl = document.createElement("div");
      lbl.className = "kpi-label";
      lbl.textContent = k.label;
      box.append(val, lbl);
      els.telemetryStats.appendChild(box);
    });

    els.telemetryTools.textContent = "";
    const latencies = summary.latency_by_tool_ms || {};
    const toolNames = Object.keys(latencies);
    if (toolNames.length === 0) {
      const empty = document.createElement("div");
      empty.className = "muted small";
      empty.textContent = "Run any preset or upload to populate live tool latency spans.";
      els.telemetryTools.appendChild(empty);
    } else {
      toolNames.forEach((name) => {
        const row = document.createElement("div");
        row.className = "tool-row";
        const left = document.createElement("span");
        left.textContent = name;
        const right = document.createElement("span");
        right.textContent = `avg ${latencies[name].avg_ms} ms · p95 ${latencies[name].p95_ms} ms`;
        row.append(left, right);
        els.telemetryTools.appendChild(row);
      });
    }
  } catch {
    // non-fatal
  }
}

// Event bindings
els.channelSelect.addEventListener("change", () => {
  state.selectedChannel = els.channelSelect.value;
  renderCharts();
});
[els.showRaw, els.showFiltered, els.showBursts].forEach((cb) =>
  cb.addEventListener("change", renderCharts)
);
[els.powerlineSelect, els.remediateCheckbox].forEach((ctrl) =>
  ctrl.addEventListener("change", () => {
    if (state.mode === "preset" && state.presetId) runPreset(state.presetId);
    else if (state.mode === "upload" && state.uploadedFile) runUploadedFile(state.uploadedFile);
  })
);
els.btnCsv.addEventListener("click", () => triggerDownload("csv"));
els.btnParquet.addEventListener("click", () => triggerDownload("parquet"));
els.btnRefreshTelemetry.addEventListener("click", refreshTelemetry);

els.dropzone.addEventListener("click", () => els.fileInput.click());
els.dropzone.addEventListener("keydown", (e) => {
  if (e.key === "Enter" || e.key === " ") {
    e.preventDefault();
    els.fileInput.click();
  }
});
els.fileInput.addEventListener("change", () => {
  if (els.fileInput.files && els.fileInput.files[0]) {
    runUploadedFile(els.fileInput.files[0]);
  }
});
els.dropzone.addEventListener("dragover", (e) => {
  e.preventDefault();
  els.dropzone.classList.add("dragover");
});
els.dropzone.addEventListener("dragleave", () => els.dropzone.classList.remove("dragover"));
els.dropzone.addEventListener("drop", (e) => {
  e.preventDefault();
  els.dropzone.classList.remove("dragover");
  if (e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files[0]) {
    runUploadedFile(e.dataTransfer.files[0]);
  }
});

init();
