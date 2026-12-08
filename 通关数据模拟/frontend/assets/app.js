"use strict";

const byId = id => document.getElementById(id);
const form = byId("simulation-form");
const runButton = byId("run-simulation");
const repoDialog = byId("repository-dialog");
const repositoryField = byId("repository");
const svgNamespace = "http://www.w3.org/2000/svg";
const number = new Intl.NumberFormat("zh-CN", { maximumFractionDigits: 2 });
const percentage = new Intl.NumberFormat("zh-CN", { style: "percent", maximumFractionDigits: 2 });
const state = {
  configurationFile: null,
  templateFiles: new Map(),
  repository: "",
  configDirectory: "",
  busy: false,
  jobId: null,
  hasJob: false,
  connectionErrors: 0,
  costHoldoutWarning: "",
  profileCount: 0,
  importRevision: 0,
  importRequest: 0,
  importPayload: null,
  preview: null,
  rowEdits: {},
  fuuuTimer: null,
  pendingFuuu: false,
  renderedRows: 0,
};

function icon(name) {
  const node = document.createElementNS(svgNamespace, "svg");
  node.setAttribute("aria-hidden", "true");
  const use = document.createElementNS(svgNamespace, "use");
  use.setAttribute("href", "#i-" + name);
  node.append(use);
  return node;
}

function element(tag, text) {
  const node = document.createElement(tag);
  if (text != null) node.textContent = text;
  return node;
}

function note(id, message) {
  const output = byId(id);
  output.textContent = message;
  output.hidden = !message;
}

async function request(path, payload) {
  const response = await fetch(path, payload === undefined ? { cache: "no-store" } : {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  const result = await response.json().catch(() => null);
  if (!response.ok || !result) {
    const message = result?.message || result?.error?.message || result?.error || result?.detail;
    const error = new Error(typeof message === "string" ? message : "本地服务响应异常（HTTP " + response.status + "）。");
    error.status = response.status;
    throw error;
  }
  return result;
}

function displayRepository(path) {
  state.repository = path;
  const summary = byId("repository-summary");
  summary.textContent = path || "未设置模板仓库";
  summary.title = path;
}

function serviceStatus(online) {
  const status = byId("service-status");
  status.dataset.state = online ? "online" : "offline";
  status.lastElementChild.textContent = online ? "本地服务" : "本地服务未连接";
}

async function loadSettings() {
  try {
    const settings = await request("/api/settings");
    displayRepository(settings.repository || "");
    state.configDirectory = settings.config_directory || "";
    serviceStatus(true);
    if (typeof settings.cost_holdout_warning === "string") state.costHoldoutWarning = settings.cost_holdout_warning;
    const status = byId("model-status");
    status.dataset.state = settings.model_available ? "ready" : "unavailable";
    status.hidden = Boolean(settings.model_available);
    state.profileCount = settings.model_available ? settings.profile_count : 0;
    renderTrialCoverage();
    status.lastElementChild.textContent = settings.model_error || "未找到可用的线上玩家行为模型";
  } catch {
    serviceStatus(false);
    byId("model-status").lastElementChild.textContent = "无法读取玩家行为模型状态";
    if (!state.repository) displayRepository("");
  }
}

function openRepository() {
  repositoryField.value = state.repository;
  byId("config-directory").value = state.configDirectory;
  note("repository-error", "");
  repoDialog.showModal();
}

function updateRepositoryMode() {
  const manual = repoDialog.querySelector('input[name="repo-mode"]:checked').value === "manual";
  repositoryField.readOnly = !manual;
  byId("choose-directory").hidden = manual;
  byId("config-directory").readOnly = !manual;
  byId("choose-config-directory").hidden = manual;
  note("repository-error", "");
}

byId("open-repository").addEventListener("click", openRepository);
byId("change-repository").addEventListener("click", openRepository);
byId("close-repository").addEventListener("click", () => repoDialog.close());
repoDialog.querySelector(".repo-mode-select").addEventListener("change", updateRepositoryMode);
byId("open-help").addEventListener("click", () => byId("help-dialog").showModal());
byId("open-cost-help").addEventListener("click", () => byId("cost-help-dialog").showModal());

byId("choose-directory").addEventListener("click", async event => {
  const button = event.currentTarget;
  button.disabled = true;
  note("repository-error", "");
  try {
    const response = await request("/api/choose-directory", {});
    if (response.repository) repositoryField.value = response.repository;
  } catch (error) {
    note("repository-error", error.message + " 可切换到「手动输入路径」。");
  } finally {
    button.disabled = false;
  }
});

byId("choose-config-directory").addEventListener("click", async event => {
  const button = event.currentTarget;
  button.disabled = true;
  note("repository-error", "");
  try {
    const response = await request("/api/choose-directory", { kind: "config" });
    if (!response.cancelled && response.repository) byId("config-directory").value = response.repository;
  } catch (error) {
    note("repository-error", error.message + " 可切换到「手动输入路径」。");
  } finally { button.disabled = false; }
});

byId("repository-form").addEventListener("submit", async event => {
  event.preventDefault();
  const button = event.currentTarget.querySelector('[type="submit"]');
  if (button.disabled) return;
  button.disabled = true;
  note("repository-error", "");
  try {
    const settings = await request("/api/settings", {
      repository: repositoryField.value.trim(),
      config_directory: byId("config-directory").value.trim(),
    });
    displayRepository(settings.repository || "");
    state.configDirectory = settings.config_directory || "";
    invalidateImport(false);
    if (!byId("settings").hidden) showStep(0);
    repoDialog.close();
  } catch (error) { note("repository-error", error.message); }
  finally { button.disabled = false; }
});

function renderFiles() {
  const list = byId("file-list");
  list.replaceChildren();
  const allFiles = state.configurationFile ? [state.configurationFile] : [];
  allFiles.push(...state.templateFiles.values());

  for (const file of allFiles) {
    const entry = element("li");
    const name = element("span", file.name);
    name.title = file.name;
    const remove = element("button");
    remove.className = "button button-quiet icon-button";
    remove.type = "button";
    remove.setAttribute("aria-label", "移除 " + file.name);
    remove.append(icon("close"));
    remove.addEventListener("click", () => {
      const isConfiguration = file === state.configurationFile;
      if (isConfiguration) state.configurationFile = null;
      else state.templateFiles.delete(file.name);
      invalidateImport();
      renderFiles();
      (list.querySelector("button") || byId(isConfiguration ? "config-file" : "template-files")).focus();
    });
    entry.append(name, remove);
    list.append(entry);
  }
  list.hidden = !allFiles.length;
}

function acceptFiles(files, configuration) {
  const selected = Array.from(files);
  if (!selected.length) return;
  const pattern = configuration ? /\.(?:csv|tsv|txt)$/i : /\.bytes$/i;
  if (selected.some(file => !pattern.test(file.name))) {
    note("import-error", configuration ? "请上传 CSV、TSV 或纯文本配置文件。" : "请上传 .bytes 模板文件。");
    return;
  }
  if (configuration && selected.length !== 1) {
    note("import-error", "请一次上传一个关卡配置文件。");
    return;
  }
  if (configuration) state.configurationFile = selected[0];
  else for (const file of selected) state.templateFiles.set(file.name, file);
  invalidateImport();
  note("import-error", "");
  renderFiles();
}

function bindUploads(inputId, dropId, configuration) {
  const input = byId(inputId);
  const drop = byId(dropId);
  input.addEventListener("change", () => {
    acceptFiles(input.files, configuration);
    input.value = "";
  });
  drop.addEventListener("dragover", event => {
    if (!event.dataTransfer.types.includes("Files")) return;
    event.preventDefault();
    drop.classList.add("is-over");
  });
  drop.addEventListener("dragleave", () => drop.classList.remove("is-over"));
  drop.addEventListener("drop", event => {
    event.preventDefault();
    drop.classList.remove("is-over");
    acceptFiles(event.dataTransfer.files, configuration);
  });
}

bindUploads("config-file", "configuration-upload", true);
bindUploads("template-files", "template-upload", false);

byId("fill-example").addEventListener("click", () => {
  const paste = byId("paste");
  const example = "xkd141\nxkd141\nmxd0069\nmxd0069\n\n15|3|100|4\n16|3|100|4\n12|2|100|4\n13|2|100|4";
  if (paste.value.trim()) {
    paste.focus();
    paste.setSelectionRange(paste.value.length, paste.value.length);
    return;
  }
  paste.value = example;
  paste.dispatchEvent(new Event("input"));
  paste.focus();
});

function markStep(index) {
  const steps = document.querySelectorAll(".workflow a");
  steps.forEach((step, stepIndex) => {
    if (stepIndex === index) step.setAttribute("aria-current", "step");
    else step.removeAttribute("aria-current");
    const completed = stepIndex < index;
    step.classList.toggle("is-complete", completed);
    const marker = step.firstElementChild;
    if (completed && !marker.firstElementChild) marker.replaceChildren(icon("check"));
    if (!completed) marker.textContent = stepIndex + 1;
  });
}

function showStep(index) {
  byId("configuration").hidden = index === 2;
  byId("import").hidden = index !== 0;
  byId("settings").hidden = index !== 1;
  byId("results").hidden = index !== 2;
  byId("page-title").parentElement.hidden = index !== 0;
  document.querySelector(".workspace").classList.toggle("is-results-view", index === 2);
  for (const id of ["configuration", "results"]) {
    const nav = byId("nav-" + id);
    const active = (id === "results") === (index === 2);
    nav.classList.toggle("is-active", active);
    if (active) nav.setAttribute("aria-current", "location");
    else nav.removeAttribute("aria-current");
  }
  markStep(index);
  const heading = byId(["import-title", "settings-title", "results-title"][index]);
  heading.tabIndex = -1;
  heading.focus({ preventScroll: true });
  window.scrollTo(0, 0);
}

function invalidateImport(clearEdits = true) {
  state.importRevision++;
  state.importRequest++;
  state.importPayload = null;
  state.preview = null;
  state.pendingFuuu = false;
  runButton.disabled = state.busy;
  if (clearEdits) state.rowEdits = {};
  byId("import-preview").hidden = true;
  byId("confirm-import").hidden = true;
  byId("next-settings").hidden = false;
  byId("next-settings").disabled = false;
  note("import-error", "");
}

async function readImportPayload() {
  const revision = state.importRevision;
  if (state.importPayload) return state.importPayload;
  const payload = {
    paste: byId("paste").value,
    file_text: state.configurationFile ? await state.configurationFile.text() : "",
    template_files: await Promise.all([...state.templateFiles.values()].map(readTemplateFile)),
    repository: state.repository,
  };
  if (payload.file_text.includes("\uFFFD")) throw new Error("关卡配置编码无法识别，请以 UTF-8 编码保存后重新上传。");
  if (revision === state.importRevision) state.importPayload = payload;
  return payload;
}

function renderFuuu(entries) {
  const matched = entries.filter(entry => entry.status === "matched").length;
  const defaults = entries.filter(entry => entry.status === "default" && entry.profile === 1).length;
  const otherDefaults = entries.filter(entry => entry.status === "default" && entry.profile !== 1).length;
  const unavailable = entries.length - matched - defaults - otherDefaults;
  const summary = ["已确定 " + matched + " 个关卡的档位"];
  if (defaults) summary.push(defaults + " 个使用第 1 档");
  if (otherDefaults) summary.push(otherDefaults + " 个使用首个可用档位");
  if (unavailable) summary.push(unavailable + " 个使用客户端默认值");
  byId("fuuu-summary").textContent = summary.join(" · ");
  byId("fuuu-list").replaceChildren(...entries.map(entry => {
    const position = entry.position == null ? "" : " · 第 " + entry.position + " 关";
    const result = entry.profile == null ? "客户端默认值" : "第 " + entry.profile + " 档";
    const item = element("li");
    const detail = element("span", result);
    if (entry.warning) detail.title = entry.warning;
    item.append(element("strong", entry.id + position), detail);
    return item;
  }));
  byId("fuuu-preview").hidden = !entries.length;
}

function renderImportPreview() {
  const rows = state.preview.rows;
  const errors = rows.filter(row => row.error).length;
  const body = byId("preview-table").tBodies[0];
  body.replaceChildren(...rows.map((entry, index) => {
    const row = element("tr");
    row.dataset.index = index;
    for (const value of [entry.input_id, entry.level_id || "—", entry.template_id,
      entry.duplicate, entry.parameters || "待设置", entry.source]) row.append(element("td", value));
    const status = element("td", entry.error || entry.status);
    status.className = entry.error ? "preview-row-error" : "preview-row-status";
    const edit = element("button", "修改");
    edit.className = "text-button";
    edit.type = "button";
    edit.setAttribute("aria-label", "修改 " + entry.input_id + " 副本 " + entry.duplicate);
    edit.addEventListener("click", () => editImportRow(row, entry, index));
    const actions = element("td");
    actions.append(edit);
    row.append(status, actions);
    return row;
  }));
  byId("preview-count").textContent = rows.length + " 个副本" + (errors ? " · " + errors + " 项待修正" : "");
  byId("import-preview").hidden = false;
  byId("confirm-import").hidden = false;
  byId("confirm-import").disabled = Boolean(errors);
  byId("next-settings").hidden = true;
}

function editImportRow(row, entry, index) {
  if (byId("preview-table").querySelector("tr.is-editing")) return;
  row.classList.add("is-editing");
  byId("confirm-import").disabled = true;
  const id = element("input");
  id.value = state.rowEdits[index]?.id || entry.level_id || entry.input_id;
  id.setAttribute("aria-label", "关卡或模板 ID");
  const params = element("input");
  params.value = entry.parameters;
  params.placeholder = "A|Seed|幸运值|B";
  params.setAttribute("aria-label", "最终副本参数");
  for (const input of [id, params]) {
    input.addEventListener("keydown", event => {
      if (event.key === "Enter") {
        event.preventDefault();
        save.click();
      }
    });
  }
  const save = element("button", "保存");
  const cancel = element("button", "取消");
  for (const button of [save, cancel]) {
    button.type = "button";
    button.className = "text-button";
  }
  function finishEditing() {
    renderImportPreview();
    byId("preview-table").tBodies[0].rows[index]?.querySelector("button")?.focus({ preventScroll: true });
  }
  save.addEventListener("click", async () => {
    const revision = state.importRevision;
    save.disabled = cancel.disabled = true;
    const edits = { ...state.rowEdits, [index]: { id: id.value.trim(), parameters: params.value.trim() } };
    try {
      const preview = await request("/api/preview", { ...state.importPayload, row_edits: edits });
      if (revision !== state.importRevision) return;
      state.rowEdits = edits;
      state.preview = preview;
      renderFuuu(preview.fuuu);
      note("import-error", "");
      finishEditing();
    } catch (error) {
      if (revision === state.importRevision) {
        row.cells[6].textContent = error.message;
        row.cells[6].className = "preview-row-error";
      }
    } finally { save.disabled = cancel.disabled = false; }
  });
  cancel.addEventListener("click", finishEditing);
  row.cells[0].replaceChildren(id);
  row.cells[4].replaceChildren(params);
  row.cells[7].replaceChildren(save, cancel);
  id.focus();
}

async function previewImport() {
  if (!byId("paste").value.trim() && !state.configurationFile && !state.templateFiles.size) {
    note("import-error", "请粘贴模板 ID 或副本配置，或上传关卡配置或模板。");
    byId("paste").focus();
    return;
  }
  const revision = state.importRevision;
  const next = byId("next-settings");
  if (next.disabled) return;
  next.disabled = true;
  note("import-error", "");
  try {
    const payload = await readImportPayload();
    if (revision !== state.importRevision) return;
    const preview = await request("/api/preview", { ...payload, row_edits: state.rowEdits });
    if (revision !== state.importRevision) return;
    state.preview = preview;
    renderImportPreview();
    byId("preview-title").focus();
  } catch (error) {
    if (revision === state.importRevision) note("import-error", error.message);
  } finally {
    if (revision === state.importRevision) next.disabled = false;
  }
}

function advanceToSettings() {
  if (!state.preview) {
    showStep(0);
    return previewImport();
  }
  if (byId("confirm-import").disabled) return;
  showStep(1);
  refreshFuuu();
}

byId("next-settings").addEventListener("click", previewImport);
byId("confirm-import").addEventListener("click", advanceToSettings);
byId("back-import").addEventListener("click", () => showStep(0));
byId("back-settings").addEventListener("click", advanceToSettings);
document.querySelectorAll('a[href="#configuration"],a[href="#import"],a[href="#settings"],a[href="#results"]').forEach(anchor => {
  anchor.addEventListener("click", event => {
    event.preventDefault();
    const href = anchor.getAttribute("href");
    if (href === "#settings") advanceToSettings();
    else if (href === "#results") {
      if (state.hasJob) showStep(2);
    } else showStep(0);
  });
});
byId("paste").addEventListener("input", () => {
  byId("fill-example").disabled = Boolean(byId("paste").value.trim());
  invalidateImport();
});

const metric = byId("target-metric");
const target = byId("target-value");
metric.addEventListener("change", () => {
  byId("target-value-group").hidden = !metric.value;
  target.required = Boolean(metric.value);
  const isWinRate = metric.value === "naked_win_rate";
  byId("target-unit").textContent = isWinRate ? "%" : "";
  target.value = "";
  if (isWinRate) target.max = 100;
  else target.removeAttribute("max");
});
form.addEventListener("invalid", event => {
  if (event.target.closest("details")) byId("advanced").open = true;
}, true);

function readRanges() {
  const ranges = {};
  for (const [prefix, label] of [["a", "A 单图案组数"], ["b", "B 单图案组数"], ["luck", "Lucky"], ["seed", "随机种子"]]) {
    const min = byId(prefix + "_min");
    const max = byId(prefix + "_max");
    if (min.value && max.value && min.valueAsNumber > max.valueAsNumber) {
      byId("advanced").open = true;
      max.focus();
      throw new Error(label + "的最大值不能小于最小值。");
    }
    for (const field of [min, max]) if (field.value) ranges[field.id] = field.valueAsNumber;
  }
  return ranges;
}

function readTemplateFile(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.addEventListener("load", () => resolve({ name: file.name, data: reader.result.split(",")[1] }));
    reader.addEventListener("error", () => reject(new Error("无法读取模板文件 " + file.name + "。")));
    reader.readAsDataURL(file);
  });
}

function readLevelRange() {
  const start = byId("level-start");
  const end = byId("level-end");
  if (!start.value && !end.value) return null;
  if (!start.validity.valid || !end.validity.valid) {
    throw new Error("关卡位置须为 1–1,000,000 的整数。");
  }
  if (start.value && end.value && start.valueAsNumber > end.valueAsNumber) {
    throw new Error("起始关卡不能大于结束关卡。");
  }
  return { start: start.value || null, end: end.value || null };
}

function setBusy(busy) {
  state.busy = busy;
  runButton.disabled = busy || state.pendingFuuu;
  runButton.replaceChildren(document.createTextNode(busy ? "正在模拟" : "开始模拟"), icon("arrow"));
}

function formatMetric(value, formatter = number) {
  return value != null && value !== "" && Number.isFinite(Number(value)) ? formatter.format(Number(value)) : "—";
}

const minutes = new Intl.NumberFormat("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });

function renderTrialCoverage() {
  const trials = byId("trials");
  if (!trials.validity.valid || !state.profileCount) {
    note("trials-hint", "");
    return;
  }
  const count = trials.valueAsNumber;
  note("trials-hint", "每套参数跑 " + number.format(count) + " 局，覆盖 " +
    number.format(Math.min(count, state.profileCount)) + " 个不同画像。");
}

byId("trials").addEventListener("input", renderTrialCoverage);

function refreshFuuu(delay = 0) {
  if (!state.preview) return;
  const requestId = ++state.importRequest;
  window.clearTimeout(state.fuuuTimer);
  state.pendingFuuu = true;
  runButton.disabled = true;
  byId("fuuu-preview").hidden = true;
  note("form-error", "");
  state.fuuuTimer = window.setTimeout(async () => {
    if (requestId !== state.importRequest) return;
    try {
      const range = readLevelRange();
      const { fuuu } = range
        ? await request("/api/preview", { ...state.importPayload, row_edits: state.rowEdits, level_range: range })
        : state.preview;
      if (requestId !== state.importRequest) return;
      renderFuuu(fuuu);
    } catch (error) {
      if (requestId === state.importRequest) note("form-error", error.message);
    } finally {
      if (requestId === state.importRequest) {
        state.pendingFuuu = false;
        runButton.disabled = state.busy;
      }
    }
  }, delay);
}

for (const id of ["level-start", "level-end"]) {
  byId(id).addEventListener("input", () => refreshFuuu(300));
}

function comparisonDelta(value, isWinRate) {
  const magnitude = formatMetric(Math.abs(isWinRate ? value * 100 : value));
  const unit = isWinRate ? " 个百分点" : "";
  return value === 0 ? magnitude + unit : (value > 0 ? "+" : "−") + magnitude + unit;
}

function renderResults(rows, reset = false) {
  const body = document.querySelector("#results-table tbody");
  if (reset) {
    body.replaceChildren();
    state.renderedRows = 0;
  }
  if (!reset && rows.length === state.renderedRows) return;
  const fragment = document.createDocumentFragment();
  function resultRow(row, rank) {
    const tr = element("tr");
    const level = element("th", row.level_id || "—");
    level.scope = "row";
    const template = element("td", row.template_id || "—");
    if (Number.isInteger(row.fuuu_profile)) {
      const profile = element("small", "FUUU 档位 " + number.format(row.fuuu_profile));
      profile.className = "fuuu-profile";
      template.append(" ", profile);
    }
    const parameters = element("td", row.parameters || "—");
    if (row.recommended) {
      const badge = element("span", rank === 1 ? "最接近目标" : "方案 " + rank);
      badge.className = "recommendation";
      parameters.append(badge);
      if (Number.isFinite(row.target_value) && Number.isFinite(row.target_delta)) {
        const win = row.target_metric === "naked_win_rate";
        const goal = win ? formatMetric(row.target_value, percentage) : formatMetric(row.target_value);
        const gap = comparisonDelta(row.target_delta, win);
        const detail = element("small", "目标 " + goal + " · 差 " + gap);
        detail.className = "recommendation-detail";
        parameters.append(detail);
      }
    }
    tr.append(level, template, element("td", row.duplicate ?? "—"), parameters);

    const metrics = [
      [formatMetric(row.mean_cost, minutes)],
      [formatMetric(row.naked_win_rate, percentage), "metric-win"],
      [formatMetric(row.mean_duration_seconds == null ? null : row.mean_duration_seconds / 60, minutes)],
      [formatMetric(row.failure_fuuu, percentage)],
      [formatMetric(row.failure_dead_end_progress_percent ?? (row.failure_dead_end_progress == null ? null : row.failure_dead_end_progress * 100), minutes)],
      [formatMetric(row.win_fuuu, percentage)],
      [formatMetric(row.high_pressure_count, minutes)],
      [formatMetric(row.trials)],
      [formatMetric(row.player_styles)],
    ];
    for (const [value, className] of metrics) {
      const cell = element("td", value);
      cell.classList.add("numeric");
      if (className) cell.classList.add(className);
      tr.append(cell);
    }
    return { tr, parameters };
  }
  for (let index = state.renderedRows; index < rows.length; index++) {
    const row = rows[index];
    const { tr, parameters } = resultRow(row, 1);
    if (row.error) {
      const error = element("small", row.error);
      error.className = "recommendation-detail preview-row-error";
      parameters.append(error);
    }
    fragment.append(tr);
    const alternatives = Array.isArray(row.alternatives) ? row.alternatives : [];
    const win = row.target_metric === "naked_win_rate";
    const threshold = win ? 0.01 : Math.max(1, row.target_value * 0.01);
    const metricName = row.target_metric;
    const original = Number.isFinite(row.original_result?.[metricName]) ? row.original_result : null;
    if (original) {
      const change = element("small", "较原参数 " + original.parameters + " " +
        comparisonDelta(row[metricName] - original[metricName], win));
      change.className = "recommendation-detail";
      parameters.append(change);
    }
    if (row.original_error) {
      const error = element("small", row.original_error);
      error.className = "recommendation-detail";
      parameters.append(error);
    }
    if (!alternatives.length) continue;
    let closeCount = 0;
    const extraRows = alternatives.map((alternative, i) => {
      const { tr: extra, parameters: detail } = resultRow({ ...row, ...alternative }, i + 2);
      extra.id = "alternative-" + index + "-" + i;
      const close = Math.abs(alternative.target_delta) - Math.abs(row.target_delta) <= threshold;
      if (close) closeCount++;
      extra.hidden = !close;
      const reference = original || row;
      const prefix = original ? "较原参数 " : "较方案 1 ";
      const change = element("small", prefix + comparisonDelta(alternative[metricName] - reference[metricName], win));
      change.className = "recommendation-detail";
      detail.append(change);
      fragment.append(extra);
      return extra;
    });
    if (closeCount) {
      const comparable = element("small", "当前模拟难以区分 · " + (closeCount + 1) + " 套");
      comparable.className = "recommendation-detail";
      parameters.append(comparable);
    }
    const hiddenRows = extraRows.filter(extra => extra.hidden);
    if (!hiddenRows.length) continue;
    const expandLabel = "展开其余 " + hiddenRows.length + " 套";
    const toggle = element("button", expandLabel);
    toggle.type = "button";
    toggle.className = "text-button alternative-toggle";
    toggle.setAttribute("aria-expanded", "false");
    toggle.setAttribute("aria-controls", hiddenRows.map(extra => extra.id).join(" "));
    toggle.addEventListener("click", () => {
      const expand = toggle.getAttribute("aria-expanded") === "false";
      for (const extra of hiddenRows) extra.hidden = !expand;
      toggle.setAttribute("aria-expanded", String(expand));
      toggle.textContent = expand ? "收起备选" : expandLabel;
    });
    parameters.append(toggle);
  }
  body.append(fragment);
  state.renderedRows = rows.length;
  byId("results-empty").hidden = rows.length > 0 || state.busy;
  byId("results-table-wrap").hidden = rows.length === 0;
  byId("results-count").textContent = rows.length ? number.format(rows.length) + " 项模拟结果" : "";
}

function renderWarnings(warnings, rows = [], costWarning = "") {
  const notice = byId("result-notice");
  const messages = new Set((Array.isArray(warnings) ? warnings : [warnings]).filter(Boolean));
  const methods = new Set();
  for (const row of rows) {
    const notes = Array.isArray(row.notes) ? row.notes : [row.notes];
    for (const message of notes) {
      if (typeof message === "string" && message.trim() && !messages.has(message)) methods.add(message);
    }
  }
  const open = notice.querySelector("details")?.open ?? false;
  const listOf = items => {
    const list = element("ul");
    for (const message of items) {
      list.append(element("li", typeof message === "string" ? message : message.message || JSON.stringify(message)));
    }
    return list;
  };
  notice.replaceChildren();
  if (messages.size || methods.size || costWarning) {
    const details = element("details");
    details.open = open;
    details.append(element("summary", "模拟口径与结果说明"));
    if (messages.size) details.append(listOf(messages));
    if (methods.size) details.append(listOf(methods));
    if (costWarning) {
      const heading = element("strong", "历史回测平均误差");
      const detail = element("p", costWarning);
      detail.className = "hint";
      details.append(heading, detail);
    }
    notice.append(details);
  }
  notice.hidden = messages.size === 0 && methods.size === 0 && !costWarning;
}

function renderProgress(label, message, value) {
  byId("job-status").hidden = false;
  for (const [id, content] of [["progress-label", label], ["progress-detail", message || ""]]) {
    if (byId(id).textContent !== content) byId(id).textContent = content;
  }
  const bar = byId("job-progress");
  bar.hidden = false;
  byId("progress-percent").hidden = false;
  if (Number.isFinite(value)) {
    bar.value = Math.round(Math.max(0, Math.min(100, value)));
    byId("progress-percent").textContent = bar.value + "%";
  } else {
    bar.removeAttribute("value");
    byId("progress-percent").textContent = "";
  }
}

function handleJob(job) {
  const rows = Array.isArray(job.rows) ? job.rows : [];
  if (Array.isArray(job.rows)) renderResults(rows);
  const completed = Number.isInteger(job.levels_total)
    ? " · 已完成 " + job.levels_done + "/" + job.levels_total + " 关" : "";
  const failed = job.levels_failed ? " · " + job.levels_failed + " 关有副本失败" : "";
  if (job.status === "done" || job.status === "error") {
    setBusy(false);
    state.jobId = null;
    byId("results-empty").hidden = true;
    const costWarning = job.cost_holdout_warning || (rows.length ? state.costHoldoutWarning : "");
    renderWarnings(job.warnings || [], rows, costWarning);
    const label = job.status === "error" ? "模拟失败" : failed ? "模拟部分完成" : "模拟完成";
    renderProgress(label + completed + failed, job.message, job.status === "done" ? 100 : job.progress);
    byId("job-progress").hidden = job.status === "done";
    byId("progress-percent").hidden = job.status === "done";
    if (job.status === "done" && !rows.length && !job.message) {
      byId("progress-detail").textContent = "没有可展示的副本结果，请检查关卡配置。";
    }
    return;
  }
  renderProgress("正在模拟" + completed + failed, job.message, job.progress);
  window.setTimeout(pollJob, 900);
}

async function pollJob() {
  const jobId = state.jobId;
  if (!jobId) return;
  byId("retry-job").hidden = true;
  try {
    const job = await request("/api/jobs/" + encodeURIComponent(jobId));
    if (state.jobId !== jobId) return;
    state.connectionErrors = 0;
    serviceStatus(true);
    handleJob(job);
  } catch (error) {
    if (state.jobId !== jobId) return;
    if (error.status === 404) {
      serviceStatus(true);
      handleJob({ status: "error", message: error.message + " 可返回设置重新模拟。" });
      return;
    }
    const current = byId("job-progress").getAttribute("value");
    serviceStatus(false);
    state.connectionErrors++;
    const retry = state.connectionErrors < 4;
    renderProgress("无法读取进度", retry ? "正在尝试重新连接本地服务。" : error.message + " 可继续检查同一任务。", current === null ? undefined : Number(current));
    if (retry) window.setTimeout(pollJob, 2000);
    else byId("retry-job").hidden = false;
  }
}

byId("retry-job").addEventListener("click", () => {
  state.connectionErrors = 0;
  pollJob();
});

form.addEventListener("submit", async event => {
  event.preventDefault();
  if (state.busy || state.pendingFuuu || byId("settings").hidden || !form.reportValidity()) return;
  if (!state.preview || !state.importPayload) {
    showStep(0);
    return;
  }
  note("form-error", "");
  let ranges, levelRange;
  try {
    ranges = readRanges();
    levelRange = readLevelRange();
  } catch (error) {
    note("form-error", error.message);
    return;
  }
  const payload = {
    ...state.importPayload,
    row_edits: state.rowEdits,
    trials: byId("trials").valueAsNumber,
    target_metric: metric.value,
    target_value: metric.value ? target.valueAsNumber : null,
    ranges,
    level_range: levelRange,
  };
  setBusy(true);
  try {
    const job = await request("/api/simulate", payload);
    if (!job.job_id) throw new Error(job.message || "本地服务未返回任务编号。");
    state.jobId = job.job_id;
    state.connectionErrors = 0;
    renderResults([], true);
    renderWarnings([]);
    renderProgress("正在启动模拟", "已创建任务，等待本地服务返回进度。");
    state.hasJob = true;
    for (const link of document.querySelectorAll('a[href="#results"]')) link.removeAttribute("aria-disabled");
    showStep(2);
    await pollJob();
  } catch (error) {
    setBusy(false);
    note("form-error", error.message);
    byId("form-error").scrollIntoView({ block: "nearest" });
  }
});

loadSettings();
