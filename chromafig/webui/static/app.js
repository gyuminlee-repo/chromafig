"use strict";

const $ = (selector) => document.querySelector(selector);

const ACQUISITION_LABELS = [
  ["wavelength", "Wavelength"],
  ["flow", "Flow"],
  ["column_temperature", "Column"],
  ["injection_volume", "Injection"],
  ["stoptime", "Stop time"],
];
const MISSING_TEXT = {
  no_peak_in_window: "not detected",
  no_signal_file: "no signal file",
  corrupt_signal_file: "unreadable signal",
};

const app = {
  snap: null,
  tableShape: "",
  rows: new Map(),
  view: { peak: null, kind: "chromatogram", error: "sd" },
  figureTicket: 0,
  figureTimer: null,
  outDirFor: null,
  outDirShown: null,
  ignoredOffer: null,
  // Change requests sent and not answered yet: counted as not saved until the server keeps them.
  changesInFlight: 0,
  // Queued and running requests, mapped to the part of the session they write.
  pendingChanges: new Map(),
  definitionTargets: new Map(),
  sessionBusy: false,
  // The user said OK to replacing the autosave on offer: later refusals of change requests sent
  // before that answer are resent with discard, not asked again. Cleared on open.
  offerDiscarded: false,
  // The Data folders panel picks the step 06 output folder instead of opening sequences.
  pickOutput: false,
  browsePath: "",
  // Only the newest folder request fills the panel, so a click while Choose folder still looks
  // for its start folder is not undone.
  browseTicket: 0,
  // Step 02: the condition picked in the overview (null shows every row) and the column sort.
  table: { condition: null, sort: { column: null, direction: 1 } },
  results: {
    data: null,
    filter: "",
    // Exact column filters (column -> choice key) and the peak shown in Peaks and Summary.
    filters: {},
    peak: "",
    hidden: new Set(["vial", "wavelength", "window_lo_min", "window_hi_min", "n_candidates"]),
    filterShape: "",
    tab: "peaks",
    sort: { column: null, direction: 1 },
    ticket: 0,
    timer: null,
  },
};

class ApiFailure extends Error {
  constructor(message, status, data) {
    super(message);
    this.status = status;
    this.data = data || {};
  }
}

// Requests that change what a session holds; the server autosaves each one before it answers.
const CHANGE_URLS = new Set([
  "/api/edit",
  "/api/undo",
  "/api/peaks",
  "/api/calibration",
  "/api/figure-options",
  "/api/statistics",
  "/api/unit",
  "/api/levels",
  "/api/map-apply",
]);

async function api(method, url, body) {
  if (method !== "POST" || !CHANGE_URLS.has(url.split("?")[0])) return fetchApi(method, url, body);
  const scope = url === "/api/edit" && !body.edits ? `row:${body.injection_id}`
    : url === "/api/figure-options" ? "figure" : null;
  return enqueueChange(scope, () => sendChange(method, url, body));
}

async function enqueueChange(scope, task) {
  if (app.sessionBusy) throw new Error("Wait for the session operation to finish before editing.");
  // Distinct rows can overlap. Bulk edits, Undo and changes spanning rows wait for
  // everything. Only wait on predecessors: a later request may itself depend on us.
  const prior = [];
  for (const [request, other] of app.pendingChanges) {
    if (!scope || !other || scope === other) prior.push(request);
  }
  app.changesInFlight += 1;
  renderUnsaved(app.snap || {});
  const change = Promise.allSettled(prior).then(task);
  app.pendingChanges.set(change, scope);
  try {
    return await change;
  } finally {
    app.pendingChanges.delete(change);
    app.changesInFlight -= 1;
    renderUnsaved(app.snap || {});
  }
}

/* A refused edit must not silently turn into a save of the previous value. */
async function changesSettled() {
  const replies = await Promise.allSettled(app.pendingChanges.keys());
  const failed = replies.find((reply) => reply.status === "rejected");
  if (failed) throw failed.reason;
}

// Keep the whole operation (including confirmation, retries and refresh) exclusive.
// Native modal dialogs remain interactive even when the surrounding page is inert.
async function withSession(task, button) {
  if (app.sessionBusy) return;
  await run(async () => {
    document.activeElement?.blur();
    if (!$("#error").hidden) return;
    app.sessionBusy = true;
    document.body.inert = true;
    let snap;
    try {
      await changesSettled();
      snap = await task();
    } finally {
      document.body.inert = false;
      app.sessionBusy = false;
    }
    if (snap) render(snap);
  }, button);
}

async function sendChange(method, url, body) {
  let result;
  try {
    result = await fetchApi(method, url, body);
  } catch (error) {
    // The server undid the change and asks before replacing an offered autosave.
    if (error.status !== 409 || error.data.confirm !== "discard") throw error;
    if (!app.offerDiscarded && !window.confirm(error.message)) {
      render(await fetchApi("GET", "/api/injections"));
      throw new ApiFailure("Not changed. Your changes not saved are still offered: choose Restore to keep them.", 409, error.data);
    }
    app.offerDiscarded = true;
    result = await fetchApi(method, url, { ...(body || {}), discard: true });
  }
  // Calibration returns the fit, not a session snapshot. Refresh inside the
  // write barrier even if a newer preview ticket superseded this fit.
  if (url === "/api/calibration") render(await fetchApi("GET", "/api/injections"));
  return result;
}

async function fetchApi(method, url, body) {
  let response;
  try {
    response = await fetch(url, {
      method,
      headers: body ? { "Content-Type": "application/json" } : {},
      body: body ? JSON.stringify(body) : undefined,
    });
  } catch (_) {
    throw new ApiFailure("Cannot reach the chromafig server. Check that the chromafig command is still running.", 0);
  }
  const type = response.headers.get("Content-Type") || "";
  if (type.startsWith("application/json")) {
    const data = await response.json();
    if (!response.ok) throw new ApiFailure(data.error || `Request failed (${response.status}).`, response.status, data);
    return data;
  }
  if (!response.ok) throw new ApiFailure(`Request failed (${response.status}).`, response.status);
  return response.text();
}

function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (key === "className") node.className = value;
    else if (key === "dataset") Object.assign(node.dataset, value);
    else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else if (key in node) node[key] = value;
    else node.setAttribute(key, value);
  }
  for (const child of children) {
    if (child !== null && child !== undefined) node.append(child);
  }
  return node;
}

/* source names the form that raised the error, so typing in that form can clear it again. A
   peak-form error shows under that form, so the page does not jump away from step 04. */
function showError(message, source = "") {
  if (source === "peak-form") {
    $("#peak-form-error").textContent = message;
    $("#peak-form-error").hidden = false;
    return;
  }
  const box = $("#error");
  box.textContent = message;
  box.dataset.source = source;
  box.hidden = false;
  box.scrollIntoView({ block: "nearest", behavior: "smooth" });
}

function clearError() {
  $("#error").hidden = true;
  $("#error").textContent = "";
  $("#error").dataset.source = "";
}

async function run(task, button, source = "") {
  if (button) button.disabled = true;
  try {
    clearError();
    return await task();
  } catch (error) {
    showError(error.message, source);
    return undefined;
  } finally {
    if (button) button.disabled = false;
  }
}

function formatNumber(value, digits) {
  return value === null || value === undefined ? "" : Number(value).toFixed(digits);
}

function formatArea(value) {
  if (value === null || value === undefined) return "";
  return Math.abs(value) >= 1000 ? value.toFixed(0) : value.toPrecision(4);
}

function setLocked(locked) {
  for (const id of ["#step-table", "#step-signal", "#step-peaks", "#step-results", "#step-save"]) {
    if (locked) $(id).setAttribute("data-locked", "");
    else $(id).removeAttribute("data-locked");
  }
}

function render(snap) {
  // A reply the server answered before the snapshot on show is older (overlapping change
  // requests can be answered in either order): drawing it would show changes the server
  // holds as not made.
  if (app.snap && snap.revision < app.snap.revision) return;
  app.snap = snap;
  renderMenu(snap);
  if (!snap.open) {
    setLocked(true);
    if (snap.error) showError(snap.error);
    return;
  }
  setLocked(false);
  if (document.activeElement !== $("#seq-path")) $("#seq-path").value = snap.seq_dir;
  if (app.seqDir !== snap.seq_dir) {
    app.seqDir = snap.seq_dir;
    browseTo("");
  }
  if (app.outDirFor !== snap.seq_dir) {
    app.outDirFor = snap.seq_dir;
    $("#saved").hidden = true;
    $("#window-note").textContent = "";
    resetSignal(snap);
  }
  // The server's folder for this sequence changes on open, restore and save; typing in the
  // field does not change it, so a render after an edit keeps what the user typed.
  if (app.outDirShown !== snap.output_dir) {
    $("#out-dir").value = snap.output_dir;
    app.outDirShown = snap.output_dir;
  }
  renderSaveTarget();
  renderUnsaved(snap);
  // The error bar is a figure option the server keeps, so a reload shows the choice made.
  app.view.error = snap.error_bar;
  if (document.activeElement !== $("#view-error")) $("#view-error").value = snap.error_bar;
  renderSession(snap);
  renderAcquisition(snap);
  renderWarnings(snap.warnings);
  renderUnassigned(snap);
  renderOverview(snap);
  renderTable(snap);
  renderUndo(snap);
  renderDefinitions(snap.definitions);
  renderFigureOptions(snap);
  renderStatistics(snap);
  renderViewer(snap.definitions);
  renderSignal();
  scheduleResults();
}

function resultRaw(value) {
  return value === null || value === undefined ? "" : String(value);
}

function resultNumericColumn(column) {
  return (
    /^(n_|^area$|.*_area$|.*_percent$|.*_min$|.*concentration|.*error|.*back_calculated|^p_value$|^statistic$|^mean_|^anova_|^r2$|^lod$|^loq$|^slope$|^intercept$|^a$|^b$|^n$|^replicate$|^wavelength$|^height$|^width$|^symmetry$|^purity_(up|down)$)/i.test(
      column,
    )
  );
}

/* Four significant figures, written out without an exponent so a copied value pastes as a number. */
function significant(value) {
  const text = value.toPrecision(4);
  return text.includes("e") ? String(Number(text)) : text;
}

function formatResultValue(column, value) {
  if (value === null || value === undefined) return "";
  if (typeof value !== "number" || !Number.isFinite(value)) return String(value);
  if (/area/i.test(column)) return formatArea(value);
  if (/rt|_min$/i.test(column)) return value.toFixed(3);
  if (/^n_|^replicate$|^used$|^include$|^detected$/i.test(column)) return String(value);
  return significant(value);
}

function resultTables(data) {
  const tables = [
    { id: "peaks", label: "Peaks", table: data.peaks },
    { id: "summary", label: "Summary", table: data.summary },
  ];
  for (const [peak, table] of Object.entries(data.concentrations || {})) {
    tables.push({ id: `concentrations:${peak}`, label: `${peak} concentrations`, table });
  }
  for (const [peak, table] of Object.entries(data.concentration_summary || {})) {
    tables.push({ id: `concentration-summary:${peak}`, label: `${peak} by condition`, table });
  }
  for (const [peak, table] of Object.entries(data.statistics || {})) {
    tables.push({ id: `statistics:${peak}`, label: `${peak} stats`, table });
  }
  for (const [peak, table] of Object.entries(data.concentration_statistics || {})) {
    tables.push({ id: `concentration-statistics:${peak}`, label: `${peak} concentration stats`, table });
  }
  return tables;
}

/* Rows worth a second look: summary rows with a suggestion (CV above 20 % or a Grubbs
   outlier) and the Peaks rows of those outliers. Nothing is excluded until the user
   unticks Include. */
function resultRowFlag(entry, row, outliers) {
  const at = (column) => entry.table.columns.indexOf(column);
  if (entry.id === "summary") return row[at("suggestion")] || "";
  if (entry.id !== "peaks") return "";
  const key = `${row[at("injection_id")]}|${row[at("peak_name")]}`;
  return outliers.has(key) ? "Possible outlier (Grubbs, alpha 0.05). Untick Include to leave it out of every peak." : "";
}

function renderResultFlags(data) {
  const box = $("#results-flags");
  const flagged = (data?.summary?.rows || []).filter((row) => row[data.summary.columns.indexOf("suggestion")]);
  box.hidden = flagged.length === 0;
  box.textContent = flagged.length
    ? `${plural(flagged.length, "summary row")} flagged (high CV or a possible outlier), highlighted in Summary and Peaks. These are suggestions only: untick Include on a Peaks row to leave an injection out of every peak.`
    : "";
}

/* Header text of a result column: words and units instead of the CSV name, which stays in the
   files, in the tooltip and in Copy table. */
const RESULT_LABELS = {
  injection_id: "Injection",
  sample_name: "Sample name",
  replicate: "Rep.",
  peak_name: "Peak",
  rt_min: "RT (min)",
  area: "Area (mAU·s)",
  height: "Height (mAU)",
  width_min: "Width (min)",
  window_lo_min: "Window from (min)",
  window_hi_min: "Window to (min)",
  n_candidates: "Peaks in window",
  missing_reason: "Why not detected",
  purity_up: "Purity up (×1000)",
  purity_down: "Purity down (×1000)",
  purity_note: "Purity note",
  n_total: "n",
  cv_percent: "CV (%)",
  p_value: "p",
  anova_f: "ANOVA F",
  anova_p: "ANOVA p",
  group_a: "Group A",
  group_b: "Group B",
  n_a: "n A",
  n_b: "n B",
  mean_a: "Mean A",
  mean_b: "Mean B",
  n_below_zero: "n < 0",
  not_detected_as: "Not detected counts as",
};

function resultLabel(column) {
  if (RESULT_LABELS[column]) return RESULT_LABELS[column];
  let text = column
    .replace(/_percent$/, " (%)")
    .replace(/_min$/, " (min)")
    .replace(/_/g, " ")
    .replace(/^(sd|sem|cv|lod|loq) /, (abbreviation) => abbreviation.toUpperCase());
  if (/(^|_)area$/.test(column)) text += " (mAU·s)";
  return /^n /.test(text) ? text : text.charAt(0).toUpperCase() + text.slice(1);
}

/* Columns with an exact-match filter. A choice key is the cell text; an empty cell has its own key
   so it does not read as "All". */
const RESULT_CHOICE_FILTERS = [
  ["condition", "Condition"],
  ["role", "Role"],
  ["include", "Include"],
  ["detected", "Detected"],
];
const EMPTY_CHOICE = "(empty)";

function choiceKey(value) {
  const raw = resultRaw(value);
  return raw === "" ? EMPTY_CHOICE : raw;
}

function choiceText(key) {
  return key === "true" ? "Yes" : key === "false" ? "No" : key;
}

function resultFiltered() {
  return Boolean(app.results.filter.trim() || app.results.peak || Object.values(app.results.filters).some(Boolean));
}

/* The peak picked above the tabs narrows Peaks and Summary only; the other tables are already per peak. */
function resultTableView(table, id) {
  if (!table) return { rows: [], column: null };
  const query = app.results.filter.trim().toLocaleLowerCase();
  const peakAt = id === "peaks" || id === "summary" ? table.columns.indexOf("peak_name") : -1;
  const exact = RESULT_CHOICE_FILTERS.map(([column]) => [table.columns.indexOf(column), app.results.filters[column]]).filter(
    ([index, key]) => index >= 0 && key,
  );
  let rows = table.rows.filter(
    (row) =>
      (!app.results.peak || peakAt < 0 || row[peakAt] === app.results.peak) &&
      exact.every(([index, key]) => choiceKey(row[index]) === key) &&
      (!query || row.some((value) => resultRaw(value).toLocaleLowerCase().includes(query))),
  );
  const column = app.results.sort.column;
  if (column && table.columns.includes(column)) {
    const index = table.columns.indexOf(column);
    const direction = app.results.sort.direction;
    rows = [...rows].sort((left, right) => {
      const a = left[index];
      const b = right[index];
      if (a === null || a === undefined || a === "") return b === null || b === undefined || b === "" ? 0 : 1;
      if (b === null || b === undefined || b === "") return -1;
      const compared =
        typeof a === "number" && typeof b === "number"
          ? a - b
          : resultRaw(a).localeCompare(resultRaw(b), undefined, { numeric: true, sensitivity: "base" });
      return compared * direction;
    });
  }
  return { rows, column };
}

function resultRowExcluded(table, row) {
  const injectionIndex = table.columns.indexOf("injection_id");
  if (injectionIndex < 0) return false;
  const source = rowOf(row[injectionIndex]);
  return Boolean(source && !source.include);
}

function currentResultTable() {
  if (!app.results.data) return null;
  const tables = resultTables(app.results.data);
  return tables.find((entry) => entry.id === app.results.tab) || tables[0] || null;
}

/* Columns shown in the table and in Copy table; at least one always stays. */
function resultColumns(table) {
  const shown = table.columns.map((_, index) => index).filter((index) => !app.results.hidden.has(table.columns[index]));
  return shown.length ? shown : [0];
}

function renderResultPeaks() {
  const names = (app.snap?.definitions ?? []).map((d) => d.name);
  if (!names.includes(app.results.peak)) app.results.peak = "";
  const field = $("#results-peaks-field");
  field.hidden = names.length < 2;
  $("#results-peaks").replaceChildren(
    ...["", ...names].map((name) =>
      el(
        "button",
        {
          type: "button",
          className: "seg__item",
          "aria-pressed": String(app.results.peak === name),
          onclick: () => {
            app.results.peak = name;
            // Copy for Prism follows the peak in view.
            if (name) $("#prism-peak").value = name;
            renderResults(app.results.data);
          },
        },
        name || "All peaks",
      ),
    ),
  );
}

/* Rebuilt only when the table or its choices change, so a menu keeps focus across live updates. */
function renderResultFilters(entry) {
  const { columns, rows } = entry.table;
  const menus = RESULT_CHOICE_FILTERS.filter(([column]) => columns.includes(column)).map(([column, label]) => {
    const index = columns.indexOf(column);
    const current = app.results.filters[column] || "";
    const keys = [...new Set(rows.map((row) => choiceKey(row[index])))];
    if (current && !keys.includes(current)) keys.push(current);
    keys.sort((a, b) => a.localeCompare(b, undefined, { numeric: true, sensitivity: "base" }));
    return { column, label, current, keys };
  });
  const shape = JSON.stringify([entry.id, menus]);
  if (shape === app.results.filterShape) return;
  app.results.filterShape = shape;
  $("#results-filters").replaceChildren(
    ...menus.map(({ column, label, current, keys }) => {
      const select = el(
        "select",
        {
          className: "input",
          dataset: { filter: column },
          onchange: (event) => {
            app.results.filters[column] = event.target.value;
            renderResults(app.results.data);
          },
        },
        el("option", { value: "" }, "All"),
        ...keys.map((key) => el("option", { value: key }, choiceText(key))),
      );
      select.value = current;
      return el("label", { className: "field" }, el("span", { className: "field__label" }, label), select);
    }),
  );
}

function renderResultColumns(entry) {
  const { columns } = entry.table;
  const hidden = columns.filter((column) => app.results.hidden.has(column)).length;
  $("#results-columns-label").textContent = hidden ? `Columns (${hidden} hidden)` : "Columns";
  $("#results-columns-list").replaceChildren(
    ...columns.map((column) =>
      el(
        "label",
        { className: "toggle", title: `${column} in the CSV` },
        el("input", {
          type: "checkbox",
          checked: !app.results.hidden.has(column),
          dataset: { column },
          onchange: (event) => {
            if (event.target.checked) app.results.hidden.delete(column);
            else app.results.hidden.add(column);
            renderResults(app.results.data);
          },
        }),
        resultLabel(column),
      ),
    ),
  );
}

function renderResults(data) {
  const hasDefinitions = Boolean(app.snap?.definitions?.length);
  const empty = $("#results-empty");
  const wrap = $("#results-table-wrap");
  const filter = $("#results-filter");
  const copy = $("#results-copy");
  renderPrismControls(hasDefinitions && Boolean(data));
  renderResultFlags(hasDefinitions ? data : null);
  renderResultPeaks();
  if (!hasDefinitions || !data) {
    $("#results-tabs").replaceChildren();
    $("#results-filters").replaceChildren();
    app.results.filterShape = "";
    $("#results-meta").hidden = true;
    $("#results-peaks-field").hidden = true;
    wrap.hidden = true;
    filter.disabled = true;
    copy.disabled = true;
    empty.hidden = false;
    empty.textContent = hasDefinitions ? "Results are loading." : "Add a peak definition in step 04 to see results.";
    return;
  }

  const tables = resultTables(data);
  if (!tables.some((entry) => entry.id === app.results.tab)) app.results.tab = tables[0].id;
  const active = currentResultTable();
  const view = resultTableView(active.table, active.id);
  if (view.column && !active.table.columns.includes(view.column)) {
    app.results.sort = { column: null, direction: 1 };
  }
  $("#results-tabs").replaceChildren(
    ...tables.map((entry) =>
      el(
        "button",
        {
          type: "button",
          className: "seg__item",
          role: "tab",
          "aria-selected": String(entry.id === app.results.tab),
          "aria-pressed": String(entry.id === app.results.tab),
          onclick: () => {
            app.results.tab = entry.id;
            app.results.sort = { column: null, direction: 1 };
            renderResults(app.results.data);
          },
        },
        entry.label,
      ),
    ),
  );
  const table = active.table;
  const rows = view.rows;
  const shown = resultColumns(table);
  renderResultFilters(active);
  renderResultColumns(active);
  const outliers = new Set((data.outliers || []).map((o) => `${o.injection_id}|${o.peak_name}`));
  const injectionAt = table.columns.indexOf("injection_id");
  const header = el(
    "tr",
    {},
    ...shown.map((index) => {
      const column = table.columns[index];
      const activeSort = app.results.sort.column === column;
      const direction = activeSort && app.results.sort.direction < 0 ? "descending" : "ascending";
      return el(
        "th",
        {
          className: resultNumericColumn(column) ? "num" : "",
          "aria-sort": activeSort ? direction : "none",
          title: `${column} in the CSV`,
          dataset: { column },
        },
        el(
          "button",
          {
            type: "button",
            className: "result-sort",
            "aria-label": `Sort by ${resultLabel(column)}`,
            onclick: () => {
              app.results.sort = {
                column,
                direction: activeSort ? app.results.sort.direction * -1 : 1,
              };
              renderResults(app.results.data);
            },
          },
          resultLabel(column),
          activeSort ? (app.results.sort.direction > 0 ? " ↑" : " ↓") : "",
        ),
      );
    }),
  );
  $("#results-table thead").replaceChildren(header);
  $("#results-table tbody").replaceChildren(
    ...rows.map((row) => {
      const flag = resultRowFlag(active, row, outliers);
      return el(
        "tr",
        {
          className: [resultRowExcluded(table, row) ? "is-excluded" : "", flag ? "is-flagged" : ""].join(" ").trim(),
          title: flag,
        },
        ...shown.map((index) => {
          const value = row[index];
          const column = table.columns[index];
          // Include on the Peaks tab is the same switch as Include in step 02.
          if (active.id === "peaks" && column === "include" && injectionAt >= 0) {
            const id = row[injectionAt];
            return el(
              "td",
              { className: "cell-include" },
              el("input", {
                type: "checkbox",
                checked: value === true,
                "aria-label": `Include ${id}`,
                title: "Untick to leave this injection out of the summary, figures and statistics of every peak",
                onchange: (event) => {
                  renderIncludeNote(event.target.checked ? null : id, row[table.columns.indexOf("peak_name")]);
                  sendEdit(id, "include", event.target.checked);
                },
              }),
            );
          }
          return el(
            "td",
            { className: resultNumericColumn(column) ? "num" : "" },
            formatResultValue(column, value),
          );
        }),
      );
    }),
  );
  wrap.hidden = false;
  filter.disabled = false;
  copy.disabled = false;
  $("#results-meta").hidden = false;
  $("#results-count").textContent =
    rows.length === table.rows.length ? plural(table.rows.length, "row") : `${plural(table.rows.length, "row")} (${rows.length} shown)`;
  empty.hidden = rows.length !== 0;
  empty.textContent = resultFiltered() ? "No rows match this filter." : "No rows are available for this table.";
  if (document.activeElement !== filter) filter.value = app.results.filter;
  copy.textContent = "Copy table";
}

/* Include is one switch per injection, so unticking a Peaks row for one peak also takes the
   injection out of every other peak. Name those peaks and the value there, with Undo. */
function includeNoteText(id, peak, data) {
  const table = data?.peaks;
  if (!table || (app.snap?.definitions?.length ?? 0) < 2) return "";
  const at = (column) => table.columns.indexOf(column);
  const outliers = new Set((data.outliers || []).map((o) => `${o.injection_id}|${o.peak_name}`));
  const others = table.rows
    .filter((row) => row[at("injection_id")] === id && row[at("peak_name")] !== peak)
    .map((row) => {
      const other = row[at("peak_name")];
      const area = row[at("area")];
      if (area === null || area === undefined) return `${other} (not detected)`;
      const flagged = outliers.has(`${id}|${other}`) ? "flagged" : "not flagged";
      return `${other} (${formatArea(area)}, ${flagged})`;
    });
  if (!others.length) return "";
  const listed = others.length > 1 ? `${others.slice(0, -1).join(", ")} and ${others.at(-1)}` : others[0];
  return `Include is one switch for every peak: ${id} is also left out of ${listed}.`;
}

function renderIncludeNote(id, peak) {
  const box = $("#results-include-note");
  const text = id ? includeNoteText(id, peak, app.results.data) : "";
  box.hidden = !text;
  box.replaceChildren(
    ...(text
      ? [
          el("span", {}, `${text} `),
          el(
            "button",
            {
              type: "button",
              className: "btn",
              id: "results-include-undo",
              onclick: () => {
                renderIncludeNote(null);
                sendEdit(id, "include", true);
              },
            },
            "Undo",
          ),
        ]
      : []),
  );
}

function scheduleResults() {
  clearTimeout(app.results.timer);
  app.results.timer = setTimeout(loadResults, 180);
}

async function loadResults() {
  // A load now supersedes one scheduled for later; that one would take a newer ticket while
  // this load is in flight and leave its caller with the results from before.
  clearTimeout(app.results.timer);
  if (!app.snap?.open) {
    renderResults(null);
    return;
  }
  const ticket = ++app.results.ticket;
  try {
    const data = await api("GET", "/api/results");
    if (ticket !== app.results.ticket) return;
    app.results.data = data;
    renderResults(data);
    renderUnitNote();
    renderStatUntested();
  } catch (error) {
    if (ticket === app.results.ticket) showError(error.message);
  }
}

/* The copied text holds the values as the table shows them (four significant figures, RT to
   0.001 min); peaks.csv and the other saved CSVs keep full precision. */
function resultsTableText(entry) {
  const { columns } = entry.table;
  const shown = resultColumns(entry.table);
  const rows = resultTableView(entry.table, entry.id).rows;
  return [
    shown.map((index) => columns[index]),
    ...rows.map((row) => shown.map((index) => formatResultValue(columns[index], row[index]))),
  ]
    .map((row) => row.join("\t"))
    .join("\n");
}

async function copyResultsTable(button) {
  const entry = currentResultTable();
  if (!entry) return;
  await writeClipboard(resultsTableText(entry));
  button.textContent = "Copied";
}

function renderPrismControls(enabled) {
  const select = $("#prism-peak");
  const names = enabled ? app.snap.definitions.map((d) => d.name) : [];
  const separate = $("#window-peak");
  const chosen = separate.value;
  separate.replaceChildren(...names.map((name) => el("option", { value: name }, name)));
  if (names.includes(chosen)) separate.value = chosen;
  const keep = names.includes(select.value) ? select.value : app.view.peak;
  select.replaceChildren(...names.map((name) => el("option", { value: name }, name)));
  if (names.length) select.value = names.includes(keep) ? keep : names[0];
  for (const control of [select, $("#prism-layout"), $("#prism-copy")]) control.disabled = !enabled;
  $("#prism-copy").textContent = "Copy for Prism";
  renderPrismQuantity();
}

/* Area or Concentration, offered when the chosen peak has a calibration. Until the user picks
   one it follows the figure: Concentration while the preview draws the concentration figure. */
function renderPrismQuantity() {
  const peak = $("#prism-peak").value;
  const calibrated = Boolean(app.results.data?.prism?.[peak]?.concentration);
  $("#prism-quantity-field").hidden = !calibrated;
  const drawn = app.view.kind === "concentration" && app.view.peak === peak ? "concentration" : "area";
  $("#prism-quantity").value = calibrated ? app.prismQuantity || drawn : "area";
}

/* "Copy for Prism": the values of one peak laid out for a Prism Column table. The server builds
   the columns from the figure condition list (its order and display names, hidden conditions
   left out, a fully excluded condition kept as an empty column) with the values the figure
   draws; Save writes the same table as <peak>_prism.csv. Rows are the replicates, or Mean, SD
   and N for Prism's "enter mean, SD and N" format. */
function prismTable(prism, layout, quantity = "area") {
  const names = prism.names;
  const areas = prism.values;
  const column = quantity === "concentration" ? "concentration" : "area";
  let table;
  if (layout === "mean") {
    const stats = areas.map((values) => {
      const n = values.length;
      const mean = n ? values.reduce((sum, v) => sum + v, 0) / n : null;
      const sd = n >= 2 ? Math.sqrt(values.reduce((sum, v) => sum + (v - mean) ** 2, 0) / (n - 1)) : null;
      return { n, mean, sd };
    });
    table = [
      ["", ...names],
      ["Mean", ...stats.map((s) => formatResultValue(`mean_${column}`, s.mean))],
      ["SD", ...stats.map((s) => formatResultValue(`sd_${column}`, s.sd))],
      ["N", ...stats.map((s) => String(s.n))],
    ];
  } else {
    const depth = Math.max(0, ...areas.map((values) => values.length));
    table = [
      names,
      ...Array.from({ length: depth }, (_, i) => areas.map((values) => formatResultValue(column, values[i]))),
    ];
  }
  return {
    text: table.map((row) => row.join("\t")).join("\n"),
    counts: areas.map((values) => values.length),
    left: prism.left,
    quantity: column === "area" ? "areas" : "concentrations",
    fillText: prism.fill_text,
    flagNote: prism.flag_note || "",
  };
}

function prismNote(peak, result) {
  const { counts, left } = result;
  const parts = [];
  const filled = counts.filter((n) => n > 0);
  if (counts.length) {
    const lo = Math.min(...filled);
    const hi = Math.max(...filled);
    parts.push(`Copied ${peak} ${result.quantity}: ${counts.length} condition${counts.length === 1 ? "" : "s"} in the figure order`);
    if (filled.length) parts[0] += `, ${lo === hi ? lo : `${lo} to ${hi}`} replicate${hi === 1 ? "" : "s"} each`;
    parts[0] += ".";
    const empty = counts.length - filled.length;
    if (empty) parts.push(`${empty} condition${empty === 1 ? " has" : "s have"} no value and stay${empty === 1 ? "s" : ""} empty.`);
  } else {
    parts.push(`${peak}: no sample condition is shown in the figure, so nothing was copied.`);
  }
  if (left.filled) {
    const what = result.quantity === "concentrations" ? "without a value to report (not detected, < LOD or < 0)" : "not detected";
    parts.push(`${left.filled} ${what} counted as ${result.fillText}.`);
  }
  // Limits, range and fit status: the copied numbers alone do not show them.
  if (result.flagNote) parts.push(result.flagNote);
  const skipped = [
    [left.excluded, "excluded"],
    [left.not_detected, "not detected"],
    [left.no_signal, "without a signal file"],
    [left.below_zero, "below 0"],
    [left.unassigned, "without a condition"],
    [left.other_roles, "standards and blanks"],
  ]
    .filter(([count]) => count)
    .map(([count, why]) => `${count} ${why}`);
  if (left.hidden.length) skipped.push(`hidden ${left.hidden.join(", ")}`);
  if (skipped.length) parts.push(`Left out: ${skipped.join(", ")}.`);
  return parts.join(" ");
}

async function copyForPrism(button) {
  const peak = $("#prism-peak").value;
  const tables = app.results.data?.prism?.[peak];
  if (!tables) return;
  const quantity = $("#prism-quantity").value === "concentration" && tables.concentration ? "concentration" : "area";
  const result = prismTable(tables[quantity], $("#prism-layout").value, quantity);
  if (result.counts.length) {
    await writeClipboard(result.text);
    button.textContent = "Copied";
  }
  $("#prism-note").textContent = prismNote(peak, result);
  $("#prism-note").hidden = false;
}

async function writeClipboard(text) {
  if (navigator.clipboard?.writeText) {
    await navigator.clipboard.writeText(text);
  } else {
    const textarea = el("textarea", { value: text, "aria-hidden": "true" });
    document.body.append(textarea);
    textarea.select();
    if (!document.execCommand("copy")) throw new Error("Clipboard access is unavailable.");
    textarea.remove();
  }
}

function renderAcquisition(snap) {
  const box = $("#acquisition");
  box.replaceChildren();
  for (const [key, label] of ACQUISITION_LABELS) {
    const value = snap.acquisition[key];
    if (value) box.append(el("div", { className: "chip" }, el("dt", {}, label), el("dd", {}, value)));
  }
  box.append(
    el("div", { className: "chip" }, el("dt", {}, "Injections"), el("dd", {}, String(snap.injections.length))),
  );
  box.hidden = false;
}

function formatWhen(iso) {
  const when = new Date(iso);
  return Number.isNaN(when.getTime()) ? iso : when.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
}

function plural(count, word) {
  return `${count} ${word}${count === 1 ? "" : "s"}`;
}

/* A saved chromafig.json for this sequence: offer to restore it, or say what a restore applied. */
function renderSession(snap) {
  const offer = snap.session_offer;
  const box = $("#session-offer");
  box.hidden = !offer || app.ignoredOffer === offer.path;
  if (offer) {
    const stale = offer.stale_inputs.length
      ? ` ${plural(offer.stale_inputs.length, "input file")} changed since then; peaks will come from the current files.`
      : "";
    // An autosave counts its changes like the note next to Save; one from before that count
    // names its edits.
    const kept = offer.changes ? plural(offer.changes, "change") : plural(offer.edits, "edit");
    $("#session-offer-text").textContent = offer.autosave
      ? `Restore ${kept} from your last session? They were kept automatically up to ${formatWhen(offer.saved_at)} and not saved to an output folder yet.${stale}`
      : `Restore ${plural(offer.edits, "edit")} saved ${formatWhen(offer.saved_at)} in ${offer.path}?${stale}`;
    $("#session-offer-text").title = offer.path;
    $("#session-restore").onclick = (event) => restoreSession(offer.path, event.currentTarget);
    $("#session-ignore").onclick = () => {
      app.ignoredOffer = offer.path;
      box.hidden = true;
    };
  }
  const done = snap.restored;
  $("#session-restored").hidden = !done;
  if (done) {
    $("#session-restored").textContent = done.autosave
      ? `Restored ${done.changes ? plural(done.changes, "change") : plural(done.edits, "edit")} kept automatically up to ${formatWhen(done.saved_at)}. Save in step 06 writes them with the figures.`
      : `Restored ${plural(done.edits, "edit")} saved ${formatWhen(done.saved_at)} from ${done.path}.`;
  }
}

/* Changes since the last Save, next to Save and above the table. The server keeps them in an
   autosave for the next start; Save writes them into the output folder with the figures. */
function renderUnsaved(snap) {
  const count = snap.unsaved_changes || 0;
  const pending = app.changesInFlight;
  const when = snap.last_saved_at ? formatWhen(snap.last_saved_at) : null;
  let text = "";
  if (pending) {
    text = pending === 1 ? "Saving change ..." : `Saving ${pending} changes ...`;
  } else if (count) {
    text = when
      ? `${plural(count, "change")} since the last save (${when}), kept for the next start until you Save.`
      : `${plural(count, "change")} not saved to an output folder yet, kept for the next start until you Save.`;
  } else if (when) {
    text = `Every change is saved (${when}).`;
  }
  for (const id of ["#unsaved-note", "#table-unsaved"]) {
    $(id).textContent = text;
    $(id).hidden = !text;
    $(id).classList.toggle("is-unsaved", count > 0 || pending > 0);
    $(id).setAttribute("aria-busy", pending ? "true" : "false");
  }
}

// Closing or reloading the page keeps the edits (the server holds them and autosaves them),
// but figures and CSVs of changes not saved yet are not written: the browser asks first.
window.addEventListener("beforeunload", (event) => {
  if (!app.snap?.unsaved_changes && !app.changesInFlight) return;
  event.preventDefault();
  event.returnValue = "";
});

function renderWarnings(warnings) {
  const list = $("#warnings");
  list.replaceChildren(...warnings.map((text) => el("li", {}, text)));
  list.hidden = warnings.length === 0;
}

// The banner names this many injections without a condition and counts the rest.
const UNASSIGNED_LISTED = 20;

/* Unassigned injections can still be overlaid, but never form a group together. */
function renderUnassigned(snap) {
  const box = $("#unassigned");
  const ids = snap.injections.filter((row) => !row.condition).map((row) => row.injection_id);
  box.hidden = ids.length === 0;
  if (!ids.length) {
    box.replaceChildren();
    return;
  }
  const one = ids.length === 1;
  const listed = ids.slice(0, UNASSIGNED_LISTED);
  const more = ids.length - listed.length;
  box.replaceChildren(
    `${plural(ids.length, "injection")} ${one ? "has" : "have"} no condition. Overlays show individual traces. Group means, bars, summary.csv, statistics and Prism tables omit ${one ? "this row" : "these rows"}: `,
    ...listed.flatMap((id, i) => [
      i ? ", " : "",
      el("button", { type: "button", className: "inj-link", title: "Go to this row and type its condition", onclick: () => goToRow(id) }, id),
    ]),
    more ? `, and ${more} more.` : ".",
  );
}

/* Scroll to a row and put the cursor in its condition, showing every row first if the overview hides it. */
function goToRow(id) {
  const tr = app.rows.get(id);
  if (!tr) return;
  if (tr.hidden) {
    app.table.condition = null;
    renderOverview(app.snap);
    applyTableView(app.snap);
  }
  tr.scrollIntoView({ block: "center" });
  tr.querySelector('[data-field="condition"]').focus({ preventScroll: true });
}

function renderTable(snap) {
  const names = snap.definitions.map((d) => d.name);
  const shape = JSON.stringify([snap.seq_dir, snap.injections.map((r) => r.injection_id), names]);
  if (shape !== app.tableShape) {
    buildTable(snap, names);
    app.tableShape = shape;
  }
  for (const row of snap.injections) fillRow(app.rows.get(row.injection_id), row, names);
  applyTableView(snap);
}

/* Step 02 columns that sort on a header click, and the injection field each one reads. */
const TABLE_SORT_FIELDS = {
  order: "#",
  injection_id: "Injection",
  vial: "Vial",
  sample_name: "Sample name",
  condition: "Condition",
  role: "Role",
  concentration: "Conc.",
  include: "Include",
};

/* # and Injection stay at the left edge while the table scrolls sideways, so the row of a Role,
   Conc. or Include cell stays named; Vial gives way first in a narrow window. */
const TABLE_CELL_CLASS = {
  order: "num cell-order cell-sticky",
  injection_id: "cell-name cell-sticky",
  vial: "col-vial",
  concentration: "num",
};

function tableSortValue(row, field) {
  const value = row[field];
  return typeof value === "boolean" ? Number(value) : value;
}

/* Rows in the order the table shows them: run order, or the header sort. Empty cells go last. */
function tableOrder(snap) {
  const { column, direction } = app.table.sort;
  const rows = [...snap.injections];
  if (!column) return rows;
  const empty = (v) => v === null || v === undefined || v === "";
  return rows.sort((left, right) => {
    const [a, b] = [tableSortValue(left, column), tableSortValue(right, column)];
    if (empty(a)) return empty(b) ? left.order - right.order : 1;
    if (empty(b)) return -1;
    const compared =
      typeof a === "number" && typeof b === "number"
        ? a - b
        : String(a).localeCompare(String(b), undefined, { numeric: true, sensitivity: "base" });
    return compared * direction || left.order - right.order;
  });
}

/* Sort and the overview's condition filter. Rows move only while no cell of the table has the
   cursor, so a row being typed in does not jump away. */
function applyTableView(snap) {
  const ordered = tableOrder(snap);
  const body = $("#injections tbody");
  const current = [...body.rows].map((tr) => tr.dataset.id);
  if (!body.contains(document.activeElement) && ordered.some((row, i) => row.injection_id !== current[i])) {
    body.append(...ordered.map((row) => app.rows.get(row.injection_id)));
  }
  for (const row of snap.injections) {
    app.rows.get(row.injection_id).hidden = app.table.condition !== null && (row.condition || "") !== app.table.condition;
  }
  for (const button of $("#injections thead").querySelectorAll("[data-sort]")) {
    const on = app.table.sort.column === button.dataset.sort;
    button.closest("th").setAttribute("aria-sort", on ? (app.table.sort.direction > 0 ? "ascending" : "descending") : "none");
    button.querySelector(".sort-mark").textContent = on ? (app.table.sort.direction > 0 ? " ↑" : " ↓") : "";
  }
}

function tableSortButton(field) {
  return el(
    "button",
    {
      type: "button",
      className: "result-sort",
      dataset: { sort: field },
      "aria-label": `Sort by ${TABLE_SORT_FIELDS[field]}`,
      title: "Sort by this column; click again to reverse, a third time for run order",
      onclick: () => {
        const { column, direction } = app.table.sort;
        app.table.sort =
          column !== field ? { column: field, direction: 1 } : direction > 0 ? { column, direction: -1 } : { column: null, direction: 1 };
        applyTableView(app.snap);
      },
    },
    TABLE_SORT_FIELDS[field],
    el("span", { className: "sort-mark" }),
  );
}

function standardWithoutLevel(row) {
  const own = Object.values(row.peak_concentrations || {}).some((value) => value !== null);
  return row.role === "standard" && row.include && (row.concentration === null || row.concentration === undefined) && !own;
}

/* One line per condition: included and excluded counts, roles, and standards that have no Conc.
   Clicking a condition shows only its rows. */
function renderOverview(snap) {
  const groups = new Map();
  for (const row of snap.injections) {
    const key = row.condition || "";
    const group = groups.get(key) ?? { included: 0, excluded: 0, roles: new Map(), missing: 0 };
    group[row.include ? "included" : "excluded"] += 1;
    group.roles.set(row.role, (group.roles.get(row.role) ?? 0) + 1);
    if (standardWithoutLevel(row)) group.missing += 1;
    groups.set(key, group);
  }
  if (app.table.condition !== null && !groups.has(app.table.condition)) app.table.condition = null;
  const keys = [...groups.keys()].sort((a, b) =>
    !a ? 1 : !b ? -1 : a.localeCompare(b, undefined, { numeric: true, sensitivity: "base" }),
  );
  $("#overview").hidden = snap.injections.length === 0;
  $("#overview-sub").textContent = `${plural(keys.filter(Boolean).length, "condition")}, ${plural(snap.injections.length, "injection")}`;
  $("#overview-all").hidden = app.table.condition === null;
  $("#overview-table tbody").replaceChildren(
    ...keys.map((key) => {
      const group = groups.get(key);
      const picked = app.table.condition === key;
      return el(
        "tr",
        { className: [picked ? "is-focused" : "", key ? "" : "is-unassigned"].join(" ").trim(), dataset: { condition: key } },
        el(
          "td",
          {},
          el(
            "button",
            {
              type: "button",
              className: "inj-link",
              "aria-pressed": String(picked),
              title: picked ? "Show every row again" : "Show only the rows of this condition",
              onclick: () => {
                app.table.condition = picked ? null : key;
                renderOverview(app.snap);
                applyTableView(app.snap);
              },
            },
            key || "(no condition)",
          ),
          key ? "" : el("span", { className: "badge badge--tiny" }, "ungrouped"),
        ),
        el("td", { className: "num" }, String(group.included)),
        el("td", { className: `num${group.excluded ? " count--miss" : ""}` }, String(group.excluded)),
        el(
          "td",
          {},
          snap.roles
            .filter((role) => group.roles.has(role))
            .map((role) => `${role} ${group.roles.get(role)}`)
            .join(", "),
        ),
        el("td", { className: `num${group.missing ? " count--miss" : ""}` }, String(group.missing)),
      );
    }),
  );
}

function buildTable(snap, names) {
  const head = el(
    "tr",
    {},
    el(
      "th",
      { className: "cell-overlay" },
      el(
        "label",
        { className: "overlay-head" },
        el("input", {
          type: "checkbox",
          id: "overlay-all",
          "aria-label": "Overlay every injection",
          onchange: (event) => setOverlayAll(event.target.checked),
        }),
        // A narrow window keeps the checkbox and drops the word; the title still says it.
        el("span", { className: "overlay-head__text" }, "Overlay"),
      ),
    ),
    ...Object.keys(TABLE_SORT_FIELDS).map((field) =>
      el("th", { className: TABLE_CELL_CLASS[field] || "" }, tableSortButton(field)),
    ),
    ...names.map((name) => el("th", {}, name)),
  );
  $("#injections thead").replaceChildren(head);
  app.rows.clear();
  const body = snap.injections.map((row) => {
    const id = row.injection_id;
    const textCell = (field, label, ...extra) =>
      el(
        "td",
        { className: "col-text" },
        el(
          "div",
          { className: "cell-line" },
          el("input", {
            className: "input input--cell",
            type: "text",
            value: row[field],
            dataset: { field },
            "aria-label": `${label} of ${id}`,
            onchange: (event) => sendEdit(id, field, event.target.value.trim()),
          }),
          ...extra,
        ),
      );
    const role = el(
      "select",
      {
        className: "input input--cell",
        dataset: { field: "role" },
        "aria-label": `Role of ${id}`,
        onchange: (event) => sendEdit(id, "role", event.target.value),
      },
      ...snap.roles.map((r) => el("option", { value: r }, r)),
    );
    const include = el("input", {
      type: "checkbox",
      dataset: { field: "include" },
      "aria-label": `Include ${id}`,
      onchange: (event) => sendEdit(id, "include", event.target.checked),
    });
    const overlay = el("input", {
      type: "checkbox",
      dataset: { overlay: id },
      "aria-label": `Overlay ${id}`,
      onchange: (event) => setOverlay(id, event.target.checked),
    });
    const name = el(
      "button",
      {
        type: "button",
        className: "inj-link",
        title: "Focus this injection in the Signal plot. Ctrl+click toggles it in the overlay; Shift+click adds the rows since the last click.",
        onclick: (event) => selectRow(id, event),
      },
      id,
    );
    const tr = el(
      "tr",
      { dataset: { id } },
      el("td", { className: "cell-overlay", title: "Overlay: tick to compare this injection in step 03" }, overlay),
      el("td", { className: `mono ${TABLE_CELL_CLASS.order}` }, String(row.order)),
      el(
        "td",
        { className: `mono ${TABLE_CELL_CLASS.injection_id}`, title: row.vial ? `Vial ${row.vial}` : "" },
        name,
        el("span", { className: "cell-description" }),
      ),
      el("td", { className: `mono ${TABLE_CELL_CLASS.vial}` }, row.vial),
      textCell("sample_name", "Sample name"),
      textCell(
        "condition",
        "Condition",
        el(
          "span",
          { className: "badge badge--tiny unassigned-mark", title: "Leave blank for an individual trace or enter a condition to group replicates.", hidden: true },
          "ungrouped",
        ),
      ),
      el("td", {}, role),
      el(
        "td",
        { className: "num" },
        el("input", {
          className: "input input--cell input--num",
          type: "text",
          inputMode: "decimal",
          autocomplete: "off",
          value: row.concentration ?? "",
          dataset: { field: "concentration" },
          "aria-label": `Concentration of ${id}`,
          onchange: (event) => editConcentration(id, event.target),
        }),
        el("span", { className: "own-levels", hidden: true }),
      ),
      el("td", { className: "cell-include" }, include),
      ...names.map((name) => el("td", { dataset: { peak: name } })),
    );
    app.rows.set(id, tr);
    return tr;
  });
  $("#injections tbody").replaceChildren(...body);
}

/* force also refills the cell that has the cursor, which a refused edit must put back. */
function fillRow(tr, row, names, force = false) {
  tr.classList.toggle("is-excluded", !row.include);
  tr.classList.toggle("is-unassigned", !row.condition);
  tr.querySelector(".cell-description").textContent = row.description ? `Description: ${row.description}` : "";
  tr.querySelector(".unassigned-mark").hidden = Boolean(row.condition);
  for (const control of tr.querySelectorAll("[data-field]")) {
    if (control === document.activeElement && !force) continue;
    const field = control.dataset.field;
    if (field === "include") control.checked = row.include;
    else control.value = row[field] ?? "";
  }
  for (const name of names) {
    const cell = tr.querySelector(`td[data-peak="${CSS.escape(name)}"]`);
    cell.replaceChildren(hitBadge(row.hits[name], row.has_signal));
  }
  // A row whose level differs per peak says so next to its Conc., so the shared value is
  // not read as the level of every peak.
  const own = Object.entries(row.peak_concentrations || {});
  const mark = tr.querySelector(".own-levels");
  mark.hidden = !own.length;
  mark.textContent = own.length ? `+${own.length} peak` : "";
  mark.title = own.map(([peak, value]) => `${peak}: ${value === null ? "no level" : value}`).join(", ");
  if (own.length) mark.title = `Set in Calibration for one peak only. ${mark.title}`;
}

function hitBadge(hit, hasSignal) {
  if (!hit) return "";
  if (!hit.detected) {
    const reason = hasSignal ? MISSING_TEXT[hit.missing_reason] : MISSING_TEXT.no_signal_file;
    return el("span", { className: "hit hit--no" }, reason || "not detected");
  }
  const badge = el(
    "span",
    { className: "hit hit--yes" },
    `${formatNumber(hit.rt, 3)} min, ${formatArea(hit.area)}`,
  );
  if (hit.n_candidates > 1) {
    badge.classList.add("hit--multi");
    badge.title = `${hit.n_candidates} peaks in the window; the largest area is used.`;
    badge.append(` (${hit.n_candidates})`);
  }
  return badge;
}

/* Name, From and To are edited in place. The shape key keeps a field the user is typing in:
   a render from another edit only refreshes the counts. */
/* Windows past the end of the run, windows that find nothing and windows that share a
   ChemStation peak with another one, which then counts twice in peaks.csv and summary.csv. */
function renderDefinitionWarnings(definitions) {
  const list = $("#definitions-warnings");
  const items = definitions.flatMap((d) => (d.warnings || []).map((w) => el("li", {}, `${d.name}: ${w}`)));
  list.hidden = items.length === 0;
  list.replaceChildren(...items);
}

function renderDefinitions(definitions, force = false) {
  const table = $("#definitions");
  $("#definitions-wrap").hidden = definitions.length === 0;
  renderDefinitionWarnings(definitions);
  const shape = JSON.stringify(definitions.map(({ name, lo, hi }) => [name, lo, hi]));
  if (!force && shape === app.definitionShape) {
    for (const d of definitions) {
      const tr = table.querySelector(`tr[data-def="${CSS.escape(d.name)}"]`);
      if (!tr) continue;
      tr.querySelector("[data-count=detected]").textContent = String(d.detected);
      const miss = tr.querySelector("[data-count=not_detected]");
      miss.textContent = String(d.not_detected);
      miss.classList.toggle("count--miss", d.not_detected > 0);
      tr.querySelector("[data-count=included]").textContent = String(d.included);
    }
    return;
  }
  // Replacing a focused input drops its uncommitted value before change can fire.
  if (table.contains(document.activeElement) && document.activeElement.matches("[data-def-field]")) {
    table.addEventListener("focusout", finishDefinitionEdit);
    return;
  }
  table.removeEventListener("focusout", finishDefinitionEdit);
  app.definitionShape = shape;
  // Keep the same target through redraws so queued actions follow a successful rename.
  app.definitionTargets = new Map(definitions.map(({ name }) =>
    [name, app.definitionTargets.get(name) || { name }]));
  const field = (d, key, label, props, target) =>
    el("input", {
      className: `input input--cell${key === "name" ? "" : " input--num"}`,
      value: key === "name" ? d.name : String(d[key]),
      autocomplete: "off",
      dataset: { defField: key },
      "aria-label": `${label} of ${d.name}`,
      onchange: (event) => editDefinition(target.name, key, event.target),
      ...props,
    });
  const rows = definitions.map((d) => {
    const target = app.definitionTargets.get(d.name);
    return el(
      "tr",
      { dataset: { def: d.name } },
      el("td", { className: "col-text" }, field(d, "name", "Name", { type: "text" }, target)),
      el("td", { className: "num" }, field(d, "lo", "From (min)", { type: "number", step: "any", min: "0" }, target)),
      el("td", { className: "num" }, field(d, "hi", "To (min)", { type: "number", step: "any", min: "0" }, target)),
      el("td", { className: "num count--ok", dataset: { count: "detected" } }, String(d.detected)),
      el("td", { className: `num ${d.not_detected ? "count--miss" : ""}`, dataset: { count: "not_detected" } }, String(d.not_detected)),
      el("td", { className: "num", dataset: { count: "included" } }, String(d.included)),
      el(
        "td",
        {},
        el(
          "button",
          {
            type: "button",
            className: "btn btn--ghost",
            "aria-label": `Remove ${d.name}`,
            onclick: (event) => removeDefinition(target.name, event.currentTarget),
          },
          "Remove",
        ),
      ),
    );
  });
  table.tBodies[0].replaceChildren(...rows);
}

function finishDefinitionEdit(event) {
  if (event.currentTarget.contains(event.relatedTarget)) return;
  queueMicrotask(() => renderDefinitions(app.snap.definitions, true));
}

function renderViewer(definitions) {
  const viewer = $("#viewer");
  viewer.hidden = definitions.length === 0;
  const names = definitions.map((d) => d.name);
  if (!names.includes(app.view.peak)) app.view.peak = names[names.length - 1] || null;
  const select = $("#view-peak");
  select.replaceChildren(...names.map((name) => el("option", { value: name }, name)));
  if (app.view.peak) select.value = app.view.peak;
  renderAxisFields();
  scheduleFigure();
}

function scheduleFigure() {
  clearTimeout(app.figureTimer);
  app.figureTimer = setTimeout(loadFigure, 120);
  if (calib.changing) calib.deferred = true;
  else scheduleCalibration();
}

async function fetchSvg(kind, peak) {
  const query = new URLSearchParams({ kind, peak });
  if (kind === "quant" || kind === "concentration") query.set("error", app.view.error);
  const text = await api("GET", `/api/figure?${query}`);
  const svg = new DOMParser().parseFromString(text, "image/svg+xml").documentElement;
  if (svg.nodeName !== "svg") throw new Error("The server returned a figure that is not SVG.");
  svg.setAttribute("role", "img");
  svg.setAttribute("aria-label", `${kind} for ${peak}`);
  return document.importNode(svg, true);
}

// A fixed-width figure whose labels had to stand upright says so in its SVG description.
function showFitNote(text) {
  $("#fig-fit-note").textContent = text;
  $("#fig-fit-note").hidden = !text;
}

async function loadFigure() {
  const canvas = $("#figure");
  if (!app.view.peak) {
    canvas.replaceChildren();
    showFitNote("");
    return;
  }
  const ticket = ++app.figureTicket;
  canvas.classList.add("is-loading");
  try {
    const svg = await fetchSvg(app.view.kind, app.view.peak);
    if (ticket !== app.figureTicket) return;
    canvas.replaceChildren(svg);
    const description = svg.getElementsByTagNameNS("http://purl.org/dc/elements/1.1/", "description")[0];
    showFitNote(description ? description.textContent.trim() : "");
  } catch (error) {
    if (ticket !== app.figureTicket) return;
    showFitNote("");
    canvas.replaceChildren(el("p", { className: "viewer__empty" }, error.message));
  } finally {
    if (ticket === app.figureTicket) canvas.classList.remove("is-loading");
  }
}

/* Figure condition list and width. Every change goes to the server, which keeps it in the
   session and returns the snapshot; the list is rebuilt only when its content changes. */
async function postFigureOptions(body) {
  await run(async () => render(await api("POST", "/api/figure-options", body)));
}

function moveCondition(conditions, from, to) {
  if (to < 0 || to >= conditions.length || from === to) return;
  const order = conditions.map((c) => c.condition);
  const [moved] = order.splice(from, 1);
  order.splice(to, 0, moved);
  postFigureOptions({ order });
}

function renderFigureOptions(snap) {
  const options = snap.figure_options;
  if (document.activeElement !== $("#fig-size")) $("#fig-size").value = options.size;
  $("#fig-custom-field").hidden = options.size !== "custom";
  if (document.activeElement !== $("#fig-custom")) $("#fig-custom").value = String(options.custom_mm);
  $("#cond-show-n").checked = options.show_n;
  if (document.activeElement !== $("#view-nd")) $("#view-nd").value = options.not_detected;
  if (document.activeElement !== $("#view-below-loq")) $("#view-below-loq").value = options.below_loq;
  $("#fig-annotate").checked = options.annotate;
  for (const box of document.querySelectorAll("#fig-formats [data-format]")) {
    box.checked = options.formats.includes(box.dataset.format);
  }
  const fontShape = JSON.stringify(options.fonts);
  if (app.fontShape !== fontShape) {
    app.fontShape = fontShape;
    $("#fig-font").replaceChildren(
      ...options.fonts.map((f) =>
        el("option", { value: f.name }, f.name ? `${f.name}${f.installed ? "" : " (not installed)"}` : "Default (DejaVu Sans)"),
      ),
    );
  }
  $("#fig-font").value = options.font;
  const font = options.fonts.find((f) => f.name === options.font);
  $("#fig-font-note").hidden = !font || font.installed;
  $("#fig-font-note").textContent = font && !font.installed
    ? `${font.name} is not installed on this computer: SVG and PDF name ${font.name}, so they show it where it is installed; this preview, PNG and TIFF use DejaVu Sans.`
    : "";
  $("#fig-overlay").value = options.overlay;
  $("#fig-legend").value = options.chromatogram_legend;
  renderAxisFields();
  $("#fig-size-note").textContent =
    options.width_mm === null
      ? "Auto: each figure is sized to its content, so its print width varies."
      : `Saved figures are ${options.width_mm} mm (${(options.width_mm / 25.4).toFixed(2)} in) wide; text stays at the style size in points. Long labels wrap at spaces; labels too wide for their bar stand upright.`;
  const conditions = snap.figure_conditions;
  const shape = JSON.stringify(conditions);
  if (shape === app.conditionShape) return;
  app.conditionShape = shape;
  const list = $("#cond-list");
  if (conditions.length === 0) {
    list.replaceChildren(el("li", { className: "viewer__empty" }, "No sample groups. Overlays show individual traces. Set Condition in step 02 for group means and bars."));
    return;
  }
  const items = conditions.map((c, index) => {
    const name = c.label || c.condition;
    return el(
      "li",
      {
        className: `cond${c.hidden ? " is-hidden" : ""}`,
        draggable: true,
        dataset: { condition: c.condition },
        ondragstart: (event) => {
          event.dataTransfer.setData("text/plain", String(index));
          event.dataTransfer.effectAllowed = "move";
        },
        ondragover: (event) => event.preventDefault(),
        ondrop: (event) => {
          event.preventDefault();
          moveCondition(conditions, Number(event.dataTransfer.getData("text/plain")), index);
        },
      },
      el("span", { className: "cond__grip", "aria-hidden": "true" }, "\u2807"),
      el("input", {
        type: "color",
        className: "cond__color",
        value: c.color,
        title: c.hidden ? `Colour of ${name}, kept while it is hidden` : `Colour of ${name}`,
        "aria-label": `Colour of ${c.condition}`,
        onchange: (event) => postFigureOptions({ colors: { ...options.colors, [c.condition]: event.target.value } }),
      }),
      el("input", {
        type: "text",
        className: "input input--cell cond__label",
        value: c.label,
        placeholder: c.condition,
        maxLength: 60,
        title: `Display name of ${c.condition} in figures; empty uses the condition`,
        "aria-label": `Display name of ${c.condition}`,
        onchange: (event) => postFigureOptions({ labels: { ...options.labels, [c.condition]: event.target.value.trim() } }),
      }),
      el(
        "label",
        { className: "toggle cond__hide" },
        el("input", {
          type: "checkbox",
          checked: c.hidden,
          "aria-label": `Hide ${c.condition}`,
          onchange: (event) => {
            const hidden = options.hidden.filter((h) => h !== c.condition);
            if (event.target.checked) hidden.push(c.condition);
            postFigureOptions({ hidden });
          },
        }),
        "Hide",
      ),
      el(
        "span",
        { className: "cond__moves" },
        el("button", { type: "button", className: "btn btn--ghost cond__move", disabled: index === 0, "aria-label": `Move ${c.condition} up`, onclick: () => moveCondition(conditions, index, index - 1) }, "\u2191"),
        el("button", { type: "button", className: "btn btn--ghost cond__move", disabled: index === conditions.length - 1, "aria-label": `Move ${c.condition} down`, onclick: () => moveCondition(conditions, index, index + 1) }, "\u2193"),
        c.custom_color
          ? el("button", { type: "button", className: "btn btn--ghost cond__move", title: "Back to the default colour", "aria-label": `Default colour for ${c.condition}`, onclick: () => postFigureOptions({ colors: { ...options.colors, [c.condition]: null } }) }, "\u21ba")
          : null,
      ),
    );
  });
  list.replaceChildren(...items);
}

$("#fig-size").addEventListener("change", (event) => postFigureOptions({ size: event.target.value }));
$("#fig-custom").addEventListener("change", (event) =>
  postFigureOptions({ size: "custom", custom_mm: Number(event.target.value) }),
);
$("#cond-show-n").addEventListener("change", (event) => postFigureOptions({ show_n: event.target.checked }));
$("#fig-font").addEventListener("change", (event) => postFigureOptions({ font: event.target.value }));
$("#fig-overlay").addEventListener("change", (event) => postFigureOptions({ overlay: event.target.value }));
$("#fig-legend").addEventListener("change", (event) =>
  postFigureOptions({ chromatogram_legend: event.target.value }),
);
for (const box of document.querySelectorAll("#fig-formats [data-format]")) {
  box.addEventListener("change", () => {
    const formats = [...document.querySelectorAll("#fig-formats [data-format]")]
      .filter((b) => b.checked)
      .map((b) => b.dataset.format);
    if (formats.length === 0) {
      box.checked = true;
      showError("Keep at least one figure format.");
      return;
    }
    postFigureOptions({ formats });
  });
}

/* X and Y axis label of the figure on show (peak and kind). Empty fields use the default,
   which the placeholder shows. */
function renderAxisFields() {
  const options = app.snap?.figure_options;
  const { peak, kind } = app.view;
  if (!options || !peak) return;
  const typed = options.axis_labels[peak]?.[kind] ?? {};
  const defaults = options.axis_defaults[peak]?.[kind] ?? { x: "", y: "" };
  for (const axis of ["x", "y"]) {
    const input = $(`#fig-${axis}label`);
    input.placeholder = defaults[axis] ? `Default: ${defaults[axis]}` : "Default: none";
    if (document.activeElement !== input) input.value = typed[axis] ?? "";
  }
  $("#fig-overlay-field").hidden = kind !== "chromatogram";
  $("#fig-legend-field").hidden = kind !== "chromatogram";
}

function postAxisLabel(axis, text) {
  const { peak, kind } = app.view;
  const labels = structuredClone(app.snap.figure_options.axis_labels);
  const axes = { ...(labels[peak]?.[kind] ?? {}), [axis]: text.trim() };
  labels[peak] = { ...(labels[peak] ?? {}), [kind]: axes };
  postFigureOptions({ axis_labels: labels });
}

for (const axis of ["x", "y"]) {
  $(`#fig-${axis}label`).addEventListener("change", (event) => postAxisLabel(axis, event.target.value));
}

const STAT_METHODS = {
  "welch reference": "Welch t-test of each condition against the reference, uncorrected.",
  "welch all": "Welch t-test of every pair, uncorrected.",
  "anova reference": "One-way ANOVA, then Dunnett against the reference.",
  "anova all": "One-way ANOVA, then Tukey HSD over every pair.",
};

async function postStatistics(body) {
  await run(async () => render(await api("POST", "/api/statistics", body)));
}

/* Significance test of the Quantification and Concentration figures. The test uses the
   points the figure draws; the Results tab shows the table and Save writes <peak>_stats.csv. */
function renderStatistics(snap) {
  const options = snap.statistics;
  const shown = snap.figure_conditions.filter((c) => !c.hidden);
  const reference = $("#stat-reference");
  reference.replaceChildren(
    el("option", { value: "" }, shown.length ? `First (${shown[0].label || shown[0].condition})` : "First condition"),
    ...shown.map((c) => el("option", { value: c.condition }, c.label || c.condition)),
  );
  reference.value = shown.some((c) => c.condition === options.reference) ? options.reference : "";
  $("#stat-enabled").checked = options.enabled;
  $("#stat-test").value = options.test;
  $("#stat-comparison").value = options.comparison;
  $("#stat-marks").value = options.marks;
  $("#stat-show-ns").checked = options.show_ns;
  $("#stat-reference-field").hidden = options.comparison !== "reference";
  for (const id of ["#stat-test", "#stat-comparison", "#stat-reference", "#stat-marks", "#stat-show-ns"]) {
    $(id).disabled = !options.enabled;
  }
  $("#stat-note").textContent = options.enabled
    ? `${STAT_METHODS[`${options.test} ${options.comparison}`]} Conditions with fewer than two values are not tested. ${options.show_ns ? "Every tested pair gets" : "Only pairs with p < 0.05 get"} a bracket; see the stats tab in step 05 for every p value.`
    : "Off: figures have no significance marks.";
  renderStatUntested();
}

/* With no pair tested the figure has no bracket at all; say why, so "not tested" never reads
   as "no difference". The reason comes with the stats table of the peak and kind on show. */
function renderStatUntested() {
  const data = app.results.data;
  const kind = app.view.kind;
  const tables = kind === "quant" ? data?.statistics : kind === "concentration" ? data?.concentration_statistics : null;
  const note = (app.snap?.statistics?.enabled && tables?.[app.view.peak]?.note) || "";
  $("#stat-untested").hidden = !note;
  $("#stat-untested").textContent = note;
}

$("#stat-enabled").addEventListener("change", (event) => postStatistics({ enabled: event.target.checked }));
$("#stat-test").addEventListener("change", (event) => postStatistics({ test: event.target.value }));
$("#stat-comparison").addEventListener("change", (event) => postStatistics({ comparison: event.target.value }));
$("#stat-reference").addEventListener("change", (event) => postStatistics({ reference: event.target.value }));
$("#stat-marks").addEventListener("change", (event) => postStatistics({ marks: event.target.value }));
$("#stat-show-ns").addEventListener("change", (event) => postStatistics({ show_ns: event.target.checked }));

/* The Calibration and Concentration figures need a fit of the previewed peak; without one
   they fall back to the area figure. */
const CALIBRATED_KINDS = ["calibration", "concentration"];

const CALIBRATED_KIND_NEEDS =
  "Needs a calibration of this peak: at least three included standards with the peak detected, at two or more concentrations.";

/* error is the calibration's reason when there is no fit; the disabled buttons then say it. */
function setConcentrationAvailable(available, error) {
  for (const kind of CALIBRATED_KINDS) {
    const button = $(`#viewer [data-kind=${kind}]`);
    button.disabled = !available;
    button.title = available ? "" : error ? `${CALIBRATED_KIND_NEEDS} ${error}` : CALIBRATED_KIND_NEEDS;
  }
  if (!available && CALIBRATED_KINDS.includes(app.view.kind)) selectKind("quant");
}

function selectKind(kind) {
  app.view.kind = kind;
  for (const other of document.querySelectorAll("#viewer [data-kind]")) {
    other.setAttribute("aria-pressed", String(other.dataset.kind === kind));
  }
  $("#view-error").disabled = kind === "chromatogram" || kind === "calibration";
  $("#fig-annotate-field").hidden = kind !== "calibration";
  renderUnitNote();
  renderStatUntested();
  renderPrismQuantity();
  renderAxisFields();
  scheduleFigure();
}

/* Calibration of the peak chosen in the figure preview: standards, model comparison,
   fitted curve and sample concentrations. */
/* changing counts calibration changes in flight. A plain reload asked for meanwhile waits for
   them (deferred), because the server handles requests on parallel threads and a reload could
   read the state from before the change and then win over it on the newer ticket. */
const calib = { ticket: 0, timer: null, standards: [], changing: 0, deferred: false };
const MODEL_TEXT = { linear: "Linear", origin: "Linear through origin", power: "Power (log-log)" };

function scheduleCalibration() {
  clearTimeout(calib.timer);
  calib.timer = setTimeout(() => loadCalibration(), 150);
}

async function loadCalibration(change) {
  const peak = app.view.peak;
  $("#calib").hidden = !peak;
  if (!peak) {
    calib.ticket += 1;
    return;
  }
  if (!change && calib.changing) {
    calib.deferred = true;
    return;
  }
  if (change) {
    clearTimeout(calib.timer);
    calib.changing += 1;
  }
  const ticket = ++calib.ticket;
  try {
    const data = change
      ? await api("POST", "/api/calibration", { peak, ...change })
      : await api("GET", `/api/calibration?${new URLSearchParams({ peak })}`);
    if (ticket !== calib.ticket || peak !== app.view.peak) return;
    renderCalibration(data);
    setConcentrationAvailable(Boolean(data.fit), data.error);
    scheduleResults();
    // A changed fit also changes a Calibration or Concentration figure in the preview.
    if (change && CALIBRATED_KINDS.includes(app.view.kind)) {
      clearTimeout(app.figureTimer);
      app.figureTimer = setTimeout(loadFigure, 0);
    }
    const svg = data.fit ? await fetchSvg("calibration", peak) : "";
    if (ticket !== calib.ticket || peak !== app.view.peak) return;
    $("#calib-figure").replaceChildren(svg);
  } catch (error) {
    if (ticket === calib.ticket) showError(error.message);
  } finally {
    if (change) {
      calib.changing -= 1;
      if (!calib.changing && calib.deferred) {
        calib.deferred = false;
        scheduleCalibration();
      }
    }
  }
}

function pct(value) {
  return value === null || value === undefined ? "--" : `${value > 0 ? "+" : ""}${value.toFixed(1)}`;
}

/* Standards grouped by level, lowest first, with one level row each (n, mean area, %RSD,
   mean back-calculated error). Standards without a level come last in table order; Paste
   levels follows this order. */
function orderedStandards(standards) {
  const key = (s) => (s.concentration === null ? Number.POSITIVE_INFINITY : s.concentration);
  return [...standards].sort((a, b) => (key(a) === key(b) ? 0 : key(a) - key(b)));
}

function levelRow(level, unit) {
  const fitted = level.n_used < level.n ? ` (${level.n_used} in fit)` : "";
  const rsd = level.rsd_pct === null ? "" : `, area RSD ${level.rsd_pct.toFixed(1)} %`;
  return el(
    "tr",
    { className: "calib__level" },
    el("td", { colSpan: 4 }, `Level ${level.concentration}${unit}: n ${level.n}${fitted}${rsd}`),
    el("td", { className: "num", title: "Mean area of the level" }, level.mean_area === null ? "--" : formatArea(level.mean_area)),
    el("td", { className: "num" }, ""),
    el("td", { className: "num", title: "Mean back-calculated error of the standards in the fit" }, pct(level.mean_error_pct)),
    el("td", {}, "level mean"),
  );
}

function standardRow(d, s) {
  const who = s.sample_name || s.injection_id;
  return el(
    "tr",
    { className: s.used ? "" : "is-excluded" },
    el(
      "td",
      { className: "cell-include" },
      el("input", {
        type: "checkbox",
        checked: s.use_in_fit,
        disabled: s.reason === "excluded",
        title: s.reason === "excluded" ? "Include is unticked in step 02" : `Use ${who} in the fit of ${d.peak}`,
        "aria-label": `Use ${who} in the fit of ${d.peak}`,
        onchange: (event) => loadCalibration({ use_in_fit: { injection_id: s.injection_id, use: event.target.checked } }),
      }),
    ),
    el("td", {}, who),
    el(
      "td",
      { className: "num" },
      el("input", {
        className: `input input--cell input--num${s.source === "peak" ? " input--own" : ""}`,
        type: "text",
        inputMode: "decimal",
        autocomplete: "off",
        value: s.concentration ?? "",
        "aria-label": `Concentration of ${d.peak} in ${who}`,
        onchange: (event) => editLevel(d.peak, s, event.target),
      }),
    ),
    el(
      "td",
      {},
      s.source === "peak"
        ? el(
            "span",
            {},
            "this peak ",
            el(
              "button",
              {
                type: "button",
                className: "btn btn--ghost btn--tiny",
                title: `Use the table's Conc. (${s.row_concentration ?? "empty"}) for ${d.peak} again`,
                onclick: (event) => postLevels(d.peak, [{ injection_id: s.injection_id, reset: true }], event.currentTarget),
              },
              "Use Conc.",
            ),
          )
        : "Conc. column",
    ),
    el("td", { className: "num" }, s.area === null ? "--" : formatArea(s.area)),
    el("td", { className: "num" }, s.back === undefined || s.back === null ? "--" : formatNumber(s.back, 3)),
    el("td", { className: "num" }, pct(s.error_pct)),
    el("td", {}, s.reason),
  );
}

function renderCalibration(d) {
  calib.standards = orderedStandards(d.standards);
  $("#calib-peak").textContent = d.peak;
  $("#calib-unit").placeholder = d.default_unit || "e.g. µM";
  if (document.activeElement !== $("#calib-unit")) $("#calib-unit").value = d.unit;
  // A level read from the shared Conc. column is the same for every peak; say so when more
  // than one peak reads it, which is how a second peak used to inherit the first one's levels.
  const shared = d.standards.filter((s) => s.source === "row" && s.concentration !== null).length;
  const note = $("#calib-levels-note");
  note.hidden = !(shared && d.other_peaks.length);
  note.textContent = note.hidden
    ? ""
    : `${shared} of ${d.standards.length} standard levels come from the table's Conc. column, which ${d.other_peaks.join(", ")} also ${d.other_peaks.length === 1 ? "reads" : "read"}. For a mixed standard, type or paste the levels of ${d.peak} here; they apply to ${d.peak} only.`;
  $("#calib-model").value = d.model;
  $("#calib-weight").value = d.weight;
  $("#calib-weight").disabled = d.model === "power";
  $("#calib-skip-zero-field").hidden = !d.has_zero_level;
  $("#calib-skip-zero").checked = d.skip_zero;
  // No standard at all is the usual run, not a fault: one line, and the rest of the panel stays closed.
  const none = d.standards.length === 0;
  $("#calib-none").hidden = !none;
  $("#calib-body").hidden = none;
  $("#calib-error").hidden = none || !d.error;
  $("#calib-error").textContent = d.error ?? "";
  const unit = d.unit ? ` ${d.unit}` : "";
  // A model row that only repeats the error above says nothing new.
  const compare = none ? [] : d.compare.filter((c) => !(c.error && c.error === d.error));
  $("#calib-compare").hidden = compare.length === 0;
  $("#calib-compare tbody").replaceChildren(
    ...compare.map((c) =>
      el(
        "tr",
        { className: c.model === d.model ? "is-focused" : "" },
        el("td", {}, MODEL_TEXT[c.model]),
        c.error
          ? el("td", { colSpan: 2 }, c.error)
          : el("td", { className: "num" }, c.r2 === null ? "--" : c.r2.toFixed(4)),
        c.error ? "" : el("td", { className: "num" }, c.max_error_pct === null ? "--" : `${c.max_error_pct.toFixed(1)} %`),
      ),
    ),
  );
  const f = d.fit;
  let params = "";
  if (f) {
    const p = f.params;
    params =
      f.model === "linear"
        ? `area = ${p.slope.toPrecision(4)} × c ${p.intercept < 0 ? "−" : "+"} ${Math.abs(p.intercept).toPrecision(4)}`
        : f.model === "origin"
          ? `area = ${p.slope.toPrecision(4)} × c`
          : `area = ${p.a.toPrecision(4)} × c^${p.b.toFixed(3)}`;
    params += `; range ${formatNumber(f.lo, 3)} to ${formatNumber(f.hi, 3)}${unit}`;
    if (f.lod !== null) params += `; LOD ${formatNumber(f.lod, 3)}${unit}, LOQ ${formatNumber(f.loq, 3)}${unit}`;
  }
  $("#calib-params").textContent = params;
  // A poor fit still converts, so its warnings stay next to the numbers it produces.
  const status = $("#calib-status");
  status.hidden = !f;
  status.replaceChildren(
    ...(!f
      ? []
      : f.warnings.length
        ? f.warnings.map((w) => el("span", { className: "badge badge--warn" }, `Check fit: ${w}`))
        : [el("span", { className: "badge badge--ok" }, "Fit OK: R² ≥ 0.99, back-calculated standards within ±15 % (±20 % at the lowest)")]),
  );
  const levelOf = new Map(d.levels.map((level) => [level.concentration, level]));
  const rows = [];
  for (const s of calib.standards) {
    const level = levelOf.get(s.concentration);
    if (level) {
      rows.push(levelRow(level, unit));
      levelOf.delete(s.concentration);
    }
    rows.push(standardRow(d, s));
  }
  $("#calib-standards tbody").replaceChildren(...rows);
  $("#calib-samples tbody").replaceChildren(
    ...d.samples.map((s) =>
      el(
        "tr",
        {},
        el("td", {}, s.sample_name || s.injection_id),
        el("td", {}, s.condition),
        el("td", { className: "num" }, s.area === null ? "--" : formatArea(s.area)),
        el("td", { className: "num" }, sampleConcentrationText(s)),
        el("td", {}, [s.flag, s.limit].filter(Boolean).join("; ")),
      ),
    ),
  );
}

/* The Concentration cell of a calibrated sample; with Below LOQ shown as < LOQ text a value
   under the LOD or LOQ gives way to that flag, as in <peak>_concentrations.csv. */
function sampleConcentrationText(s) {
  if (s.flag === "< 0 (below range)") return "< 0";
  if (s.limit && app.snap?.figure_options?.below_loq === "text") return s.limit;
  return s.concentration === null || s.concentration === undefined ? "--" : formatNumber(s.concentration, 3);
}

/* Fitted peaks without a unit draw "concentration units" on their axes and CSVs; say so next
   to the figure kinds and before Save. */
function renderUnitNote() {
  const unitless = app.results.data?.unitless_calibrated ?? [];
  const names = unitless.join(", ");
  const verb = unitless.length === 1 ? "has" : "have";
  const text = unitless.length
    ? `${names} ${verb} a calibration but no unit, so the Calibration and Concentration figures and the CSVs say "concentration units". Type the unit in the Calibration panel.`
    : "";
  const shown = CALIBRATED_KINDS.includes(app.view.kind) ? unitless.includes(app.view.peak) : false;
  $("#fig-unit-note").hidden = !shown;
  $("#fig-unit-note").textContent = shown ? text : "";
  $("#save-unit-note").hidden = !unitless.length;
  $("#save-unit-note").textContent = text;
  renderCalibrationNotes();
}

/* Save writes calibration and concentration files for every fitted peak. Before Save, list
   the fits marked Check fit and the peaks fitted only from the shared Conc. column while
   another peak has levels of its own, each with a way to its Calibration panel. */
function calibrationNoteText(note) {
  const parts = [];
  if (note.check) {
    // Three significant figures, as the fit warnings and the Prism note print R².
    const r2 = note.r2 === null || note.r2 === undefined ? "" : ` (R² ${Number(note.r2.toPrecision(3))})`;
    parts.push(`Check fit${r2}${note.warning ? `: ${note.warning.replace(/\.$/, "")}` : ""}`);
  }
  if (note.shared) {
    const verb = note.owners.length === 1 ? "has" : "have";
    parts.push(`every standard level comes from the shared Conc. column, while ${note.owners.join(", ")} ${verb} levels of its own`);
  }
  return `${note.peak}: ${parts.join("; ")}.`;
}

function renderCalibrationNotes() {
  const notes = app.results.data?.calibration_notes ?? [];
  const box = $("#save-calib-note");
  box.hidden = !notes.length;
  box.replaceChildren(
    ...(notes.length
      ? [
          el("span", {}, "Save also writes the calibration and concentration figures and CSVs of these peaks; check them first:"),
          el(
            "ul",
            { className: "save__calib-list" },
            ...notes.map((note) =>
              el(
                "li",
                {},
                `${calibrationNoteText(note)} `,
                el("button", { type: "button", className: "btn", onclick: () => openCalibrationOf(note.peak) }, "Open calibration"),
              ),
            ),
          ),
        ]
      : []),
  );
}

async function openCalibrationOf(peak) {
  const select = $("#view-peak");
  select.value = peak;
  select.dispatchEvent(new Event("change"));
  await loadCalibration();
  $("#calib").scrollIntoView({ block: "start" });
}

$("#calib-model").addEventListener("change", (event) => loadCalibration({ model: event.target.value }));
$("#calib-weight").addEventListener("change", (event) => loadCalibration({ weight: event.target.value }));
$("#calib-skip-zero").addEventListener("change", (event) => loadCalibration({ skip_zero: event.target.checked }));
$("#calib-unit").addEventListener("change", async (event) => {
  await run(async () => {
    render(await api("POST", "/api/unit", { unit: event.target.value, peak: app.view.peak }));
  });
});

/* Levels of one peak, set in the Calibration panel: they override the table's Conc. for that
   peak only. The server takes every level or none. */
async function postLevels(peak, levels, button) {
  return run(async () => {
    render(await api("POST", "/api/levels", { peak, levels }));
    return true;
  }, button);
}

async function editLevel(peak, standard, input) {
  const parsed = parseConcentration(input.value);
  if (parsed.error) {
    input.value = standard.concentration ?? "";
    showError(`${peak} level of ${standard.sample_name || standard.injection_id}: ${parsed.error} The level is unchanged.`);
    return;
  }
  await postLevels(peak, [{ injection_id: standard.injection_id, value: parsed.value }]);
}

/* Pasted levels, one line per standard in table order (an Excel column pastes this way).
   A blank line uses the table's Conc. again and "-" means no level of this peak. */
function parseLevels(text, standards) {
  if (!standards.length) return { error: "This peak has no standards. Set Role to standard in the table first." };
  if (!text.trim()) return { error: "Paste one concentration per standard first." };
  const lines = text.replace(/\r/g, "").replace(/\n+$/, "").split("\n");
  if (lines.length !== standards.length) {
    return {
      error: `Pasted ${lines.length} line${lines.length === 1 ? "" : "s"} for ${standards.length} standards. Paste one value per standard, in the order of the Standards table. No level was changed.`,
    };
  }
  const levels = [];
  for (const [i, line] of lines.entries()) {
    const s = standards[i];
    const value = line.trim();
    const who = `Line ${i + 1} (${s.sample_name || s.injection_id})`;
    if (/\t/.test(value)) return { error: `${who} has more than one cell. Copy a single column. No level was changed.` };
    if (value === "") levels.push({ injection_id: s.injection_id, reset: true });
    else if (value === "-") levels.push({ injection_id: s.injection_id, value: null });
    else {
      const parsed = parseConcentration(value);
      if (parsed.error) return { error: `${who}: ${parsed.error} No level was changed.` };
      levels.push({ injection_id: s.injection_id, value: parsed.value });
    }
  }
  return { levels };
}

$("#calib-paste").addEventListener("click", () => {
  const box = $("#calib-paste-box");
  box.hidden = !box.hidden;
  if (!box.hidden) $("#calib-paste-text").focus();
});
$("#calib-paste-cancel").addEventListener("click", () => {
  $("#calib-paste-box").hidden = true;
});
$("#calib-paste-apply").addEventListener("click", async (event) => {
  const parsed = parseLevels($("#calib-paste-text").value, calib.standards);
  if (parsed.error) {
    showError(parsed.error);
    return;
  }
  if (await postLevels(app.view.peak, parsed.levels, event.currentTarget)) {
    $("#calib-paste-text").value = "";
    $("#calib-paste-box").hidden = true;
  }
});

/* Marks the cell whose value was refused; typing in it again takes the mark off. */
function markInvalid(id, field) {
  const control = app.rows.get(id)?.querySelector(`[data-field="${CSS.escape(field)}"]`);
  if (!control) return;
  control.classList.add("is-invalid");
  control.setAttribute("aria-invalid", "true");
}

function clearInvalid(control) {
  control.classList.remove("is-invalid");
  control.removeAttribute("aria-invalid");
}

/* The server kept its values, so the rows show them again, and the refused cell is marked. */
function refuseEdit(ids, field, error) {
  const names = (app.snap?.definitions || []).map((d) => d.name);
  for (const id of ids) {
    const row = rowOf(id);
    if (row && app.rows.has(id)) fillRow(app.rows.get(id), row, names, true);
  }
  const bad = error.data?.injection_id;
  if (bad && error.data.field) markInvalid(bad, error.data.field);
  else if (ids.length === 1 && field) markInvalid(ids[0], field);
}

/* POST /api/edit; on a refusal the rows go back to the stored values. Returns true when stored. */
async function postEdit(body, ids, field, button) {
  return run(async () => {
    try {
      render(await api("POST", "/api/edit", body));
    } catch (error) {
      refuseEdit(ids, field, error);
      throw error;
    }
    return true;
  }, button);
}

async function sendEdit(injectionId, field, value) {
  return postEdit({ injection_id: injectionId, field, value }, [injectionId], field);
}

/* Conc. is a text box so the typed text reaches this parser unchanged: a number box drops a comma
   keystroke ("2,5" became 25) and reports letters as an empty value, which cleared the cell.
   A comma is never guessed at, because "1,000" and "2,5" mean different things in different
   locales. Returns {value} (null for an empty cell) or {error}. */
function parseConcentration(text) {
  const value = text.trim();
  if (value === "") return { value: null };
  if (value.includes(",")) {
    const single = /^\d*,\d+$/.test(value);
    const thousands = /^\d{1,3},\d{3}$/.test(value);
    const hint = !single
      ? "Type one number with a dot as the decimal mark."
      : thousands
        ? `Type ${value.replace(",", ".")} for a decimal or ${value.replace(",", "")} for a whole number.`
        : `Type ${value.replace(",", ".")} with a dot as the decimal mark.`;
    return { error: `"${value}" has a comma. ${hint}` };
  }
  if (/^-/.test(value)) return { error: `"${value}" is negative; a concentration must be 0 or more.` };
  if (!/^\+?(\d+\.?\d*|\.\d+)(e[+-]?\d+)?$/i.test(value)) return { error: `"${value}" is not a number.` };
  const number = Number(value);
  if (!Number.isFinite(number)) return { error: `"${value}" is too large.` };
  return { value: number };
}

async function editConcentration(id, input) {
  const parsed = parseConcentration(input.value);
  if (parsed.error) {
    const row = rowOf(id);
    const previous = row?.concentration ?? null;
    input.value = previous ?? "";
    markInvalid(id, "concentration");
    const kept = previous === null ? "The cell stays empty." : `The previous value ${previous} is kept.`;
    showError(`Conc. of ${id} (${row?.sample_name || "no sample name"}): ${parsed.error} ${kept}`);
    return;
  }
  await sendEdit(id, "concentration", parsed.value);
}

function currentDefinitions() {
  return (app.snap?.definitions || []).map(({ name, lo, hi }) => ({ name, lo, hi }));
}

async function postDefinitions(update, button, source = "") {
  return run(
    () => enqueueChange(null, async () => {
      // Build and apply the full replacement inside one barrier entry. Calling
      // api here would queue the request behind its own unfinished entry.
      const definitions = typeof update === "function" ? update(currentDefinitions()) : update;
      const snap = await sendChange("POST", "/api/peaks", { definitions });
      const renamed = definitions.find((d) => d.was && d.was !== d.name);
      if (renamed) {
        const target = app.definitionTargets.get(renamed.was);
        app.definitionTargets.delete(renamed.was);
        target.name = renamed.name;
        app.definitionTargets.set(target.name, target);
        if (app.view.peak === renamed.was) app.view.peak = target.name;
      }
      render(snap);
      return true;
    }),
    button,
    source,
  );
}

async function removeDefinition(name, button) {
  const target = app.definitionTargets.get(name);
  await postDefinitions(
    (definitions) => definitions.filter((d) => d.name !== target.name),
    button,
  );
}

/* One field of one definition changed: send the whole list with the old name as `was`,
   so the server moves the calibration choice of a renamed peak. A refused value is put back. */
async function editDefinition(name, key, input) {
  const text = input.value.trim();
  const target = app.definitionTargets.get(name);
  const ok = await postDefinitions((definitions) => {
    const edited = definitions.find((d) => d.name === target.name);
    if (!edited) throw new Error(`${target.name} no longer exists.`);
    edited.was = edited.name;
    edited[key] = key === "name" ? text : text === "" ? NaN : Number(text);
    if (key !== "name" && !Number.isFinite(edited[key])) {
      throw new Error(`${target.name}: ${key === "lo" ? "From" : "To"} must be a number in minutes.`);
    }
    if (!(edited.hi > edited.lo)) {
      throw new Error(`${target.name}: To must be greater than From (got ${edited.lo} and ${edited.hi}).`);
    }
    return definitions;
  });
  if (!ok) renderDefinitions(app.snap.definitions, true);
}

/* Bulk edit: the rows ticked in Overlay plus the focused row are the selection, the same set
   Ctrl+click and Shift+click on an injection name build. */
function selectedIds() {
  if (!app.snap?.open) return [];
  return app.snap.injections
    .map((row) => row.injection_id)
    .filter((id) => sig.checked.has(id) || id === sig.focus);
}

function renderBulk() {
  if (!app.snap?.open) return;
  const ids = selectedIds();
  $("#bulk-count").textContent = ids.length === 0 ? "No rows selected" : `${plural(ids.length, "row")} selected`;
  for (const button of document.querySelectorAll("#bulk [data-needs-selection]")) button.disabled = ids.length === 0;
  for (const select of [$("#bulk-role"), $("#fill-role")]) {
    const have = [...select.options].filter((o) => o.value).map((o) => o.value);
    if (JSON.stringify(have) !== JSON.stringify(app.snap.roles)) {
      const keep = select.value;
      for (const o of [...select.options]) if (o.value) o.remove();
      select.append(...app.snap.roles.map((r) => el("option", { value: r }, r)));
      select.value = keep;
    }
  }
  const counts = new Map();
  for (const row of app.snap.injections) if (row.condition) counts.set(row.condition, (counts.get(row.condition) ?? 0) + 1);
  const pick = $("#bulk-pick");
  const options = [...counts].map(([condition, n]) => [condition, `${condition} (${n})`]);
  const shape = JSON.stringify(options);
  if (pick.dataset.shape !== shape) {
    pick.dataset.shape = shape;
    pick.replaceChildren(
      el("option", { value: "" }, "Select rows with condition"),
      ...options.map(([value, text]) => el("option", { value }, text)),
    );
  }
  pick.disabled = counts.size === 0;
  if (!$("#fill-panel").hidden) renderFillPreview();
}

function selectCondition(condition) {
  const ids = app.snap.injections.filter((row) => row.condition === condition).map((row) => row.injection_id);
  sig.checked = new Set(ids);
  if (sig.focus && !sig.checked.has(sig.focus)) sig.focus = null;
  renderSignal();
}

async function sendEdits(edits, button) {
  if (edits.length === 0) return true;
  const ids = [...new Set(edits.map((e) => e.injection_id))];
  return postEdit({ edits }, ids, null, button);
}

/* Table cells that take pasted text, in the order of the table's columns. */
const PASTE_FIELDS = ["sample_name", "condition", "role", "concentration", "include"];

function parseInclude(text) {
  const value = text.trim().toLowerCase();
  if (["true", "yes", "y", "1", "x", "include", "included"].includes(value)) return { value: true };
  if (["false", "no", "n", "0", "", "exclude", "excluded"].includes(value)) return { value: false };
  return { error: `"${text.trim()}" is not yes or no.` };
}

/* Rows the table shows now, top to bottom (sort and condition filter applied). */
function shownRows() {
  return [...$("#injections tbody").rows].filter((tr) => !tr.hidden);
}

/* A pasted cell reduced to letters and digits, to compare it with column names. */
function headerKey(text) {
  return text.trim().toLowerCase().replace(/[^a-z0-9]+/g, "");
}

// Names a pasted header cell may carry for a column: its label and field name, then other
// names Excel sheets often use, which only ask before the line is skipped.
const PASTE_HEADER_NAMES = {
  sample_name: { exact: ["Sample name", "sample_name"], likely: ["sample", "name", "samplename", "sample id"] },
  condition: { exact: ["Condition", "condition"], likely: ["group", "treatment", "conditions", "cond"] },
  role: { exact: ["Role", "role"], likely: ["type", "sample type"] },
  concentration: { exact: ["Conc.", "concentration"], likely: ["conc", "level", "amount"] },
  include: { exact: ["Include", "include"], likely: ["included", "use"] },
};

/* The first pasted line when it reads as the header Excel copies with a column: {line, exact}.
   exact: every cell names its own column, so the line is skipped and reported. Otherwise the
   line names another column, or a typed column (Conc., Include, Role) refuses it while the next
   line fits; then the user is asked. null when the line is data. */
function pastedHeader(text, field) {
  const lines = text.replace(/\r\n?/g, "\n").replace(/\n$/, "").split("\n");
  const cells = lines[0].split("\t");
  const first = PASTE_FIELDS.indexOf(field);
  const targets = cells.map((_, j) => PASTE_FIELDS[first + j]);
  if (targets.some((t) => !t) || cells.every((c) => !c.trim())) return null;
  const keys = (names) => names.map(headerKey);
  const named = cells.map((cell, j) => keys(PASTE_HEADER_NAMES[targets[j]].exact).includes(headerKey(cell)));
  if (cells.every((cell, j) => named[j] || !cell.trim())) return { line: lines[0], exact: true };
  const anyName = Object.values(PASTE_HEADER_NAMES).flatMap((n) => keys([...n.exact, ...n.likely]));
  anyName.push(...keys(Object.values(TABLE_SORT_FIELDS)).filter(Boolean)); // "#" has no letters
  const refused = (cell, target) =>
    (target === "concentration" && Boolean(parseConcentration(cell).error)) ||
    (target === "include" && Boolean(parseInclude(cell).error)) ||
    (target === "role" && !app.snap.roles.includes(cell.trim().toLowerCase()));
  const next = lines[1]?.split("\t") ?? [];
  const looks = cells.some((cell, j) => {
    if (!cell.trim()) return false;
    const target = targets[j];
    // A value a typed column takes (role sample, Conc. 2.5) is data, whatever it is called.
    if (!["concentration", "include", "role"].includes(target)) return anyName.includes(headerKey(cell));
    return (
      refused(cell, target) &&
      (anyName.includes(headerKey(cell)) || (next[j] !== undefined && !refused(next[j], target)))
    );
  });
  return looks ? { line: lines[0], exact: false } : null;
}

/* Cells pasted from Excel: one line per row from the cell down, tabs to the next columns.
   Returns the edits, or {error} naming the line and the row; nothing is sent then. */
function pastedEdits(text, id, field) {
  const lines = text.replace(/\r\n?/g, "\n").replace(/\n$/, "").split("\n");
  const grid = lines.map((line) => line.split("\t"));
  const first = PASTE_FIELDS.indexOf(field);
  const width = Math.max(...grid.map((cells) => cells.length));
  if (first + width > PASTE_FIELDS.length) {
    const room = PASTE_FIELDS.length - first;
    return { error: `The pasted block is ${plural(width, "column")} wide, but only ${plural(room, "column")} from this cell to Include take text. Nothing was changed.` };
  }
  const rows = shownRows();
  const start = rows.findIndex((tr) => tr.dataset.id === id);
  const below = rows.slice(start, start + grid.length);
  if (below.length < grid.length) {
    return { error: `${plural(grid.length, "line")} pasted, but the table shows only ${plural(below.length, "row")} from this row down. Nothing was changed.` };
  }
  const edits = [];
  for (const [i, cells] of grid.entries()) {
    const rowId = below[i].dataset.id;
    for (const [j, cell] of cells.entries()) {
      const target = PASTE_FIELDS[first + j];
      let parsed = { value: cell.trim() };
      if (target === "concentration") parsed = parseConcentration(cell);
      else if (target === "include") parsed = parseInclude(cell);
      else if (target === "role" && !app.snap.roles.includes(parsed.value.toLowerCase())) {
        parsed = { error: `"${parsed.value}" is not a role; use ${app.snap.roles.join(", ")}.` };
      } else if (target === "role") parsed = { value: parsed.value.toLowerCase() };
      if (parsed.error) {
        markInvalid(rowId, target);
        const name = rowOf(rowId)?.sample_name || "no sample name";
        return { error: `Line ${i + 1} of the paste, ${rowId} (${name}): ${TABLE_SORT_FIELDS[target]} ${parsed.error} Nothing was changed.` };
      }
      edits.push({ injection_id: rowId, field: target, value: parsed.value });
    }
  }
  return { edits };
}

/* Enter and Shift+Enter go to the same cell of the next or previous shown row, as in Excel. */
function moveInTable(event) {
  if (event.key !== "Enter" || event.isComposing || event.altKey || event.ctrlKey || event.metaKey) return;
  const control = event.target.closest("[data-field]");
  if (!control || control.type === "checkbox") return;
  const rows = shownRows();
  const next = rows[rows.indexOf(control.closest("tr")) + (event.shiftKey ? -1 : 1)];
  const cell = next?.querySelector(`[data-field="${CSS.escape(control.dataset.field)}"]`);
  if (!cell) return; // first or last row: Enter stores the value and the cursor stays
  event.preventDefault();
  cell.focus(); // leaving the cell stores what was typed
  if (cell.select) cell.select();
}

async function pasteInTable(event) {
  const control = event.target.closest("input[data-field]");
  if (!control || control.type === "checkbox") return;
  const text = event.clipboardData?.getData("text/plain") ?? "";
  if (!/[\t\n\r]/.test(text.replace(/\r?\n$/, ""))) return; // one value: the browser pastes it
  event.preventDefault();
  const id = control.closest("tr").dataset.id;
  // Excel often copies the header cell with the column; pasted as a value it would become a
  // condition of its own and move every value one row down.
  const header = pastedHeader(text, control.dataset.field);
  const skip =
    header &&
    (header.exact ||
      window.confirm(`The first pasted line "${header.line.replace(/\t/g, " | ")}" looks like a column header. Skip it?\n\nOK skips it; Cancel pastes it as a value.`));
  const values = skip ? text.replace(/\r\n?/g, "\n").split("\n").slice(1).join("\n") : text;
  const skipped = skip ? `Header line "${header.line.replace(/\t/g, " | ")}" skipped` : "";
  if (skip && !values.replace(/\n/g, "").trim()) {
    $("#map-report").textContent = `${skipped}; nothing else was pasted.`;
    $("#map-report").hidden = false;
    return;
  }
  const planned = pastedEdits(values, id, control.dataset.field);
  if (planned.error) {
    showError(planned.error);
    return;
  }
  // The cell with the cursor is skipped by render, so it shows its pasted value now; a refused
  // paste puts the stored value back.
  const own = planned.edits.find((e) => e.injection_id === id && e.field === control.dataset.field);
  control.value = own.value ?? "";
  const stored = await sendEdits(planned.edits);
  if (stored && skipped) {
    const rows = new Set(planned.edits.map((e) => e.injection_id)).size;
    $("#map-report").textContent = `${skipped}; ${plural(rows, "row")} pasted from ${id} down.`;
    $("#map-report").hidden = false;
  }
}

$("#injections").addEventListener("keydown", moveInTable);
$("#injections").addEventListener("paste", pasteInTable);
$("#injections").addEventListener("input", (event) => {
  if (event.target.matches?.(".is-invalid")) clearInvalid(event.target);
});

function renderUndo(snap) {
  const button = $("#table-undo");
  button.disabled = !snap.undo;
  button.title = snap.undo ? `Put the table back as it was before: ${snap.undo}` : "No table change to undo yet";
  $("#undo-note").textContent = snap.undo ? `Last change: ${snap.undo}` : "";
}

$("#table-undo").addEventListener("click", async (event) => {
  await run(async () => {
    // Undo is queued behind all earlier edits, including the one sent on blur.
    const res = await api("POST", "/api/undo", {});
    for (const control of $("#injections").querySelectorAll(".is-invalid")) clearInvalid(control);
    $("#map-report").textContent = `Undone: ${res.undone}.`;
    $("#map-report").hidden = false;
    render(res.snapshot);
  }, event.currentTarget);
});

async function bulkSet(field, value, button) {
  const ids = selectedIds();
  return sendEdits(
    ids.map((id) => ({ injection_id: id, field, value })),
    button,
  );
}

// Numbers written in a condition, in order.
function conditionNumbers(condition) {
  return (condition.match(/\d+(?:\.\d+)?|\.\d+/g) || []).map(Number);
}

function fillScope() {
  const ids = selectedIds();
  const rows = app.snap.injections;
  return ids.length ? rows.filter((row) => ids.includes(row.injection_id)) : rows;
}

/* Rows of the preview: the number picked from each condition, or null when it has none. */
function fillPlan() {
  const which = Number($("#fill-which").value);
  return fillScope().map((row) => {
    const numbers = conditionNumbers(row.condition || "");
    const value = which < 0 ? numbers[numbers.length - 1] : numbers[which];
    return { row, value: value === undefined ? null : value };
  });
}

function renderFillPreview() {
  const plan = fillPlan();
  const selected = selectedIds().length;
  $("#fill-scope").textContent = selected ? `${plural(selected, "selected row")}` : "every row";
  const filled = plan.filter((p) => p.value !== null);
  const changed = filled.filter((p) => p.value !== p.row.concentration);
  const skipped = plan.length - filled.length;
  $("#fill-summary").textContent =
    `${plural(changed.length, "row")} will change` +
    (skipped ? `; ${plural(skipped, "row")} without that number ${skipped === 1 ? "keeps its" : "keep their"} Conc.` : ".");
  $("#fill-preview").tBodies[0].replaceChildren(
    ...plan.map(({ row, value }) =>
      el(
        "tr",
        { className: value === null ? "is-excluded" : value !== row.concentration ? "fill__changed" : "" },
        el("td", { className: "mono" }, row.injection_id),
        el("td", {}, row.condition || "(none)"),
        el("td", { className: "num" }, row.concentration ?? ""),
        el("td", { className: "num" }, value === null ? "no number, unchanged" : String(value)),
      ),
    ),
  );
  $("#fill-apply").disabled = changed.length === 0 && !$("#fill-role").value;
}

async function applyFill(button) {
  const role = $("#fill-role").value;
  const edits = [];
  for (const { row, value } of fillPlan()) {
    if (value === null) continue;
    if (value !== row.concentration) edits.push({ injection_id: row.injection_id, field: "concentration", value });
    if (role && row.role !== role) edits.push({ injection_id: row.injection_id, field: "role", value: role });
  }
  if (await sendEdits(edits, button)) $("#fill-panel").hidden = true;
}

// The overwrite dialog lists this many existing files and counts the rest.
const OVERWRITE_LISTED = 12;
// Save to a new folder tries <folder>_2, <folder>_3 and so on up to this suffix.
const NEW_FOLDER_TRIES = 99;

function withSuffix(folder, n) {
  return `${folder.replace(/[\\/]+$/, "")}_${n}`;
}

function folderName(path) {
  return path.replace(/[\\/]+$/, "").split(/[\\/]/).pop();
}

/* The in-page question on HTTP 409: Overwrite, Save to a new folder or Cancel (also Escape). */
function askOverwrite(message, existing, folder) {
  const dialog = $("#overwrite");
  $("#overwrite-text").textContent = message;
  const listed = existing.slice(0, OVERWRITE_LISTED);
  const more = existing.length - listed.length;
  $("#overwrite-files").replaceChildren(
    ...listed.map((path) => el("li", {}, path)),
    more ? el("li", { className: "files__more" }, `and ${more} more`) : null,
  );
  const next = $("#overwrite-new");
  next.textContent = `Save to ${folderName(withSuffix(folder, 2))}`;
  next.title = `Keep these files and save into ${withSuffix(folder, 2)} (or the next free number)`;
  dialog.returnValue = "";
  dialog.showModal();
  return new Promise((resolve) => {
    dialog.addEventListener("close", () => resolve(dialog.returnValue || "cancel"), { once: true });
  });
}

/* POST that asks before overwriting: on HTTP 409 show the file list, then overwrite, save into the
   first free <folder>_N (which becomes the output folder), or stop with null. */
async function postWithOverwrite(url, body) {
  try {
    return await api("POST", url, body);
  } catch (error) {
    // A 409 that asks about the autosave on offer is the caller's question (see postSave).
    if (error.status !== 409 || error.data.confirm === "discard") throw error;
    const folder = body.output_dir || app.snap.output_dir;
    const choice = await askOverwrite(error.message, error.data.existing || [], folder);
    if (choice === "overwrite") return api("POST", url, { ...body, overwrite: true });
    if (choice !== "new") return null;
    for (let n = 2; n <= NEW_FOLDER_TRIES; n += 1) {
      const output = withSuffix(folder, n);
      try {
        const result = await api("POST", url, { ...body, output_dir: output });
        $("#out-dir").value = output;
        return result;
      } catch (again) {
        if (again.status !== 409) throw again;
      }
    }
    throw new Error(`${withSuffix(folder, 2)} to ${withSuffix(folder, NEW_FOLDER_TRIES)} all hold these files already. Type a new output folder in step 06.`);
  }
}

// Signal viewer ------------------------------------------------------------

const PLOT_CLICK_SLOP_PX = 4;
// A box zoom whose height (or width) stays under this zooms the other axis only, so a nearly
// horizontal drag zooms time and leaves the y axis alone.
const PLOT_UNI_PX = 24;
const DBLCLICK_WINDOW_MS = 250;
const WHEEL_ZOOM_IN = 0.8;
// The arrow keys pan by this fraction of the time window.
const PAN_KEY_FRACTION = 0.1;
const ZOOM_STACK_CAP = 20;
// Wheel turns and arrow-key presses closer together than this are one gesture: one step of
// Previous zoom.
const GESTURE_GAP_MS = 400;
// The default stack offset is the tallest single trace's range in view times this, so a peak
// stays inside its lane.
const DEFAULT_OFFSET_FACTOR = 1.1;
// Normalised lanes are one unit high; the pitch adds a quarter lane of gap between them.
const LANE_PITCH = 1.25;
// Above this many overlaid traces the colours stop telling traces apart; Stack reads better.
const CROWDED_TRACES = 12;
// CIELAB distance under which two trace colours count as the same to the eye.
const CLOSE_COLOR_DELTA_E = 12;
// Auto y range padding as a fraction of the data span; the top keeps room for RT labels.
const Y_PAD_BELOW = 0.05;
const Y_PAD_ABOVE = 0.25;
const SPECTRA_CAP = 8;
// DAD extract wavelengths drawn at once (server MAX_WAVELENGTHS); each one of an injection
// gets its own line style, in this order, on screen and in the saved view.
const MAX_WAVELENGTHS = 4;
const WAVELENGTH_STYLES = ["solid", "dashed", "dotted", "dashdot"];

const sig = {
  checked: new Set(),
  focus: null,
  layout: "overlay",
  offset: 0,
  offsetEdited: false,
  source: "aia",
  labelSource: "condition",
  // DAD extract wavelengths (nm, in input order) and bandwidth.
  center: [],
  bw: null,
  // The last wavelengths and bandwidth the server drew, {center, bw}: a refused value goes back to it.
  good: null,
  // [min, max] nm of the DAD cube, known after the first extract.
  wlRange: null,
  // Purity results by "<injection>#<peak index>", shown in the Purity column of the peak table.
  purity: new Map(),
  key: "",
  series: [],
  peakCache: new Map(),
  anchor: null,
  plot: null,
  zoomed: false,
  ticket: 0,
  timer: null,
  clickTimer: null,
  spectra: [],
  spectrumKey: 0,
  // Only the newest Subtract refresh fills in its spectra.
  spectraTicket: 0,
  // Raised when another sequence opens or the same one opens again: a spectrum or purity
  // asked for before that is dropped when it comes back.
  epoch: 0,
  specPlot: null,
  normalize: false,
  // RT labels on the listed trace ("focused"), on every trace ("all") or on none.
  rtLabels: "focused",
  // Peak row clicked in the peak table, {id, index}: shaded and always labelled while listed.
  picked: null,
  // What a drag or click on the plot does: "zoom" (box zoom; Alt+click adds a spectrum),
  // "window" (a time drag fills From and To of step 04) or "spectrum" (a click adds a spectrum).
  tool: "zoom",
  // y range kept through wheel zoom, pan and redraws after a box zoom that set y; null follows the data.
  yLock: null,
  // Earlier views, newest last, for Previous zoom: {x: [min, max], y: yLock}.
  zoomStack: [],
  // Set while a wheel or arrow-key gesture runs, so it adds one step to zoomStack.
  gestureTimer: null,
  // Stack only: each lane scaled to its own maximum in view, with a scale bar.
  normalizeLanes: false,
  // Trace key shows every chip, or one line with a count.
  keyExpanded: false,
  // Per shown trace, how it is drawn: value * scale + lift (laneTransforms).
  lanes: [],
  refreshingLanes: false,
};

function cssVar(name) {
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
}

function cssNumber(name) {
  return Number(cssVar(name));
}

function remPx(name) {
  return parseFloat(cssVar(name)) * parseFloat(getComputedStyle(document.documentElement).fontSize);
}

function hexLab(hex) {
  const lin = [1, 3, 5].map((i) => {
    const c = parseInt(hex.slice(i, i + 2), 16) / 255;
    return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
  });
  const xyz = [
    (0.4124 * lin[0] + 0.3576 * lin[1] + 0.1805 * lin[2]) / 0.95047,
    0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2],
    (0.0193 * lin[0] + 0.1192 * lin[1] + 0.9505 * lin[2]) / 1.08883,
  ].map((v) => (v > 0.008856 ? Math.cbrt(v) : 7.787 * v + 16 / 116));
  return [116 * xyz[1] - 16, 500 * (xyz[0] - xyz[1]), 200 * (xyz[1] - xyz[2])];
}

/* Colour number n, from the server (figure.trace_colors): the ten style colours, then colours
   chosen far in CIELAB from every earlier one. The per-injection chromatogram figure uses the
   same list, so screen and saved figure agree. */
function paletteColor(n) {
  const palette = app.snap.trace_palette;
  return palette[n] ?? palette[n % palette.length];
}

/* Default colour of a trace: its position among the shown traces in injection order, so the same
   set of traces always gets the same colours whatever was viewed before, and up to ten traces use
   the palette. A colour the user picks is kept in the table edits and wins. */
function colorOf(id) {
  const chosen = rowOf(id)?.color;
  if (chosen) return chosen;
  const shown = new Set(shownIds());
  const order = (app.snap?.injections ?? []).map((row) => row.injection_id).filter((k) => shown.has(k));
  return paletteColor(Math.max(0, order.indexOf(id)));
}

function colorDistance(a, b) {
  const [p, q] = [hexLab(a), hexLab(b)];
  return Math.hypot(p[0] - q[0], p[1] - q[1], p[2] - q[2]);
}

/* Shown traces whose picked colour is hard to tell from another shown trace: id -> the other ids. */
function colorClashes() {
  const clashes = new Map();
  const add = (a, b) => clashes.set(a, [...(clashes.get(a) ?? []), b]);
  sig.series.forEach((a, i) => {
    for (const b of sig.series.slice(i + 1)) {
      // The extract wavelengths of one injection share its colour and differ in line style.
      if (a.id === b.id) continue;
      if (!rowOf(a.id)?.color && !rowOf(b.id)?.color) continue;
      if (colorDistance(colorOf(a.id), colorOf(b.id)) >= CLOSE_COLOR_DELTA_E) continue;
      add(a.id, b.id);
      add(b.id, a.id);
    }
  });
  return clashes;
}

/* Reset colours clears only the colours the user picked; untouched traces keep theirs. */
async function resetColors() {
  const chosen = app.snap.injections.filter((row) => row.color).map((row) => row.injection_id);
  if (!chosen.length) return drawSignal();
  await sendEdits(chosen.map((id) => ({ injection_id: id, field: "color", value: null })));
}

function contentWidth(holder) {
  const style = getComputedStyle(holder);
  return Math.max(0, holder.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight));
}

function rowOf(id) {
  return app.snap?.injections.find((row) => row.injection_id === id);
}

function seriesLabel(id) {
  const s = sig.series.find((other) => other.id === id);
  return s?.name ?? s?.label ?? id;
}

function nearestValue(times, values, x) {
  let lo = 0;
  let hi = times.length - 1;
  if (hi < 0) return null;
  while (hi - lo > 1) {
    const mid = (lo + hi) >> 1;
    if (times[mid] < x) lo = mid;
    else hi = mid;
  }
  return Math.abs(times[lo] - x) <= Math.abs(times[hi] - x) ? values[lo] : values[hi];
}

function resetSignal(snap) {
  sig.epoch += 1;
  sig.checked.clear();
  sig.focus = null;
  sig.peakCache = new Map();
  sig.anchor = null;
  sig.series = [];
  sig.key = "";
  sig.zoomed = false;
  sig.offsetEdited = false;
  sig.source = "aia";
  sig.center = snap.dad_default.center === null ? [] : [snap.dad_default.center];
  sig.bw = snap.dad_default.bandwidth;
  sig.good = null;
  sig.wlRange = null;
  sig.purity = new Map();
  sig.spectra = [];
  sig.picked = null;
  sig.yLock = null;
  sig.zoomStack = [];
  $("#sig-source").value = "aia";
  $("#sig-center").value = sig.center.join(", ");
  $("#sig-bw").value = sig.bw ?? "";
  $("#sig-bw").removeAttribute("max");
  $("#sig-saved").hidden = true;
  $("#sig-purity").hidden = true;
  renderSpectra();
}

/* Shown traces: every ticked injection plus the focused one, in injection order. The key, the
   stack lanes and the saved legend keep this order; drawOrder puts the focused trace on top. */
function shownIds() {
  if (!app.snap?.open) return [];
  const wanted = new Set(sig.checked);
  if (sig.focus) wanted.add(sig.focus);
  return app.snap.injections.map((row) => row.injection_id).filter((id) => wanted.has(id));
}

/* Indices into sig.series in the order the plot draws them: in overlay the focused trace (every
   wavelength of it) comes last, so it is drawn over the others. */
function drawOrder() {
  const order = sig.series.map((_, i) => i);
  if (sig.layout !== "overlay") return order;
  const focus = focusedId();
  return [...order.filter((i) => sig.series[i].id !== focus), ...order.filter((i) => sig.series[i].id === focus)];
}

function signalKey(ids) {
  // Every row counts: the replicate number in a label depends on hidden injections too.
  const meta = (app.snap?.injections ?? []).map((row) => [row.injection_id, row.condition, row.sample_name]);
  return JSON.stringify([ids, meta, sig.source, sig.labelSource, sig.source === "dad" ? [sig.center, sig.bw] : null]);
}

function renderSignal() {
  syncOverlayControls();
  renderBulk();
  updateSourceControls();
  scheduleSignal();
}

function syncOverlayControls() {
  const ids = app.snap.injections.map((row) => row.injection_id);
  const focus = focusedId();
  for (const [id, tr] of app.rows) {
    tr.querySelector("[data-overlay]").checked = sig.checked.has(id);
    tr.classList.toggle("is-focused", id === focus);
  }
  const all = $("#overlay-all");
  if (!all) return;
  const count = ids.filter((id) => sig.checked.has(id)).length;
  all.checked = count > 0 && count === ids.length;
  all.indeterminate = count > 0 && count < ids.length;
}

function updateSourceControls() {
  const ids = shownIds();
  const missing = ids.filter((id) => !rowOf(id).has_dad);
  const dad = $("#sig-source").querySelector('option[value="dad"]');
  dad.disabled = ids.length === 0 || missing.length > 0;
  if (dad.disabled && sig.source === "dad") {
    sig.source = "aia";
    $("#sig-source").value = "aia";
  }
  const hint = $("#sig-dad-hint");
  hint.hidden = missing.length === 0;
  hint.textContent = missing.length
    ? `DAD extract needs a .UV file in every shown injection; ${missing.join(", ")} ${missing.length === 1 ? "has" : "have"} none.`
    : "";
  $("#sig-center").disabled = sig.source !== "dad";
  $("#sig-bw").disabled = sig.source !== "dad";
  // Center and Bandwidth take room above the plot only when they apply.
  $("#sig-center-field").hidden = sig.source !== "dad";
  $("#sig-bw-field").hidden = sig.source !== "dad";
  $("#sig-rt-labels").disabled = sig.source !== "aia";
  $("#sig-normalize").disabled = sig.layout !== "stack";
  $("#sig-offset").disabled = sig.layout !== "stack" || sig.normalizeLanes;
  $("#sig-offset-fit").disabled = $("#sig-offset").disabled;
}

function setOverlay(id, on) {
  if (on) sig.checked.add(id);
  else sig.checked.delete(id);
  renderSignal();
}

function setOverlayAll(on) {
  sig.checked = new Set(on ? app.snap.injections.map((row) => row.injection_id) : []);
  renderSignal();
}

function focusInjection(id) {
  sig.focus = id;
  $("#sig-purity").hidden = true;
  renderSignal();
}

/* ChemStation-style row selection: a plain click focuses one injection,
   Ctrl/Cmd+click toggles it in the overlay, Shift+click adds the run from the last clicked row.
   Only a plain click (or the peak table menu) changes the focus, so the bold trace, the peak
   table, the RT labels, the readout and Alt+click spectra always belong to one injection. */
function selectRow(id, event) {
  // Shift+click takes the rows between the two clicks as the table shows them (sorted, filtered).
  const ids = [...$("#injections tbody").rows].filter((tr) => !tr.hidden).map((tr) => tr.dataset.id);
  const anchor = ids.indexOf(sig.anchor);
  if (event.shiftKey && anchor >= 0) {
    const [a, b] = [anchor, ids.indexOf(id)].sort((x, y) => x - y);
    for (const k of ids.slice(a, b + 1)) sig.checked.add(k);
    renderSignal();
    return;
  }
  sig.anchor = id;
  if (event.ctrlKey || event.metaKey) {
    // The focused trace is always drawn, so taking it out of the overlay also clears the focus.
    if (id === sig.focus) {
      sig.focus = null;
      sig.checked.delete(id);
    } else if (sig.checked.has(id)) sig.checked.delete(id);
    else sig.checked.add(id);
    renderSignal();
    return;
  }
  focusInjection(id);
}

/* The one focused injection: drawn bold and on top, listed in the peak table, labelled with its
   RTs and the source of spectra. The clicked injection while it is shown, else the first shown. */
function focusedId() {
  const ids = shownIds();
  if (sig.focus && ids.includes(sig.focus)) return sig.focus;
  return ids[0] ?? null;
}

function scheduleSignal() {
  clearTimeout(sig.timer);
  sig.timer = setTimeout(loadSignal, 120);
}

async function loadSignal() {
  const ids = shownIds();
  const ticket = ++sig.ticket;
  try {
    if (ids.length === 0) {
      sig.series = [];
      sig.key = "";
    } else {
      const key = signalKey(ids);
      if (key !== sig.key) {
        const query = new URLSearchParams({ ids: ids.join(","), source: sig.source, label: sig.labelSource });
        if (sig.source === "dad") {
          query.set("center", sig.center.join(","));
          query.set("bw", sig.bw ?? "");
        }
        const data = await api("GET", `/api/signal?${query}`);
        if (ticket !== sig.ticket) return;
        sig.series = data.series;
        sig.key = key;
        if (sig.source === "dad") acceptBand(data.series[0]?.wl_range);
        if (!sig.offsetEdited) setDefaultOffset(shownWindow());
      }
    }
    const missing = ids.filter((id) => !sig.peakCache.has(id));
    const fetched = await Promise.all(
      missing.map((id) => api("GET", `/api/peaks-of?${new URLSearchParams({ id })}`)),
    );
    if (ticket !== sig.ticket) return;
    for (const peaks of fetched) sig.peakCache.set(peaks.id, peaks);
  } catch (error) {
    if (ticket !== sig.ticket) return;
    // A wavelength or bandwidth the cube cannot give goes back to the extract still drawn.
    if (sig.source === "dad" && sig.good && restoreBand(error.data?.wl_range)) {
      showError(`${error.message} The extract stays at ${bandText(sig.good)}.`, "band");
      scheduleSignal();
      return;
    }
    showError(error.message);
    return;
  }
  drawSignal();
  renderPeaks();
}

function bandText(band) {
  return `${band.center.join(", ")} nm, bw ${band.bw} nm`;
}

/* The server drew this extract: it becomes the value a refused input goes back to, and the cube's
   wavelength range limits the inputs. */
function acceptBand(range) {
  sig.good = { center: [...sig.center], bw: sig.bw };
  if (range) {
    sig.wlRange = range;
    applyBandLimits();
  }
}

function applyBandLimits() {
  if (!sig.wlRange) return;
  const [lo, hi] = sig.wlRange;
  $("#sig-bw").max = String(hi - lo);
  $("#sig-center").title = `${lo} to ${hi} nm in this DAD file. One wavelength, or up to ${MAX_WAVELENGTHS} separated by commas: each draws its own trace per injection, in its own line style.`;
}

/* Put the last drawn wavelengths and bandwidth back in sig and in the inputs; false when they are
   already there, so nothing changed. */
function restoreBand(range) {
  if (range) {
    sig.wlRange = range;
    applyBandLimits();
  }
  const kept = sig.good;
  const same = kept.bw === sig.bw && kept.center.join() === sig.center.join();
  sig.center = [...kept.center];
  sig.bw = kept.bw;
  $("#sig-center").value = sig.center.join(", ");
  $("#sig-bw").value = sig.bw ?? "";
  return !same;
}

/* Wavelengths typed as "280" or "220, 280": {values} or {error}. */
function parseCenters(text) {
  const parts = text.split(/[,;\s]+/).filter(Boolean);
  if (parts.length === 0) return { error: "Enter at least one center wavelength in nm." };
  const values = [];
  for (const part of parts) {
    const value = Number(part);
    if (!Number.isFinite(value)) return { error: `"${part}" is not a wavelength in nm.` };
    if (sig.wlRange && (value < sig.wlRange[0] || value > sig.wlRange[1])) {
      return { error: `${value} nm is outside the DAD range, ${sig.wlRange[0]} to ${sig.wlRange[1]} nm.` };
    }
    if (!values.includes(value)) values.push(value);
  }
  if (values.length > MAX_WAVELENGTHS) {
    return { error: `Center takes at most ${MAX_WAVELENGTHS} wavelengths, got ${values.length}.` };
  }
  return { values };
}

function refuseBand(message) {
  const kept = sig.good ?? { center: sig.center, bw: sig.bw };
  sig.center = [...kept.center];
  sig.bw = kept.bw;
  $("#sig-center").value = sig.center.join(", ");
  $("#sig-bw").value = sig.bw ?? "";
  showError(`${message} The extract stays at ${bandText(kept)}.`, "band");
}

/* Line style of a trace: the wavelengths of one injection are told apart when there are several. */
function traceStyle(s) {
  if (sig.source !== "dad" || sig.center.length < 2) return "solid";
  return WAVELENGTH_STYLES[Math.max(0, sig.center.indexOf(s.wl))];
}

/* The time window on screen while zoomed, else null (the whole run). */
function shownWindow() {
  return sig.zoomed && sig.plot ? [sig.plot.scales.x.min, sig.plot.scales.x.max] : null;
}

/* Largest |mAU| of the shown traces inside window ([min, max] min, null for the whole run). */
function tallestIn(window) {
  const [lo, hi] = window ?? [-Infinity, Infinity];
  let top = 0;
  for (const s of sig.series) {
    s.t.forEach((t, k) => {
      const v = s.y[k];
      if (t >= lo && t <= hi && v !== null && Math.abs(v) > top) top = Math.abs(v);
    });
  }
  return top;
}

/* Largest range (max minus min, mAU) of one shown trace inside window, null for the whole run. */
function laneSpanIn(window) {
  const [lo, hi] = window ?? [-Infinity, Infinity];
  let span = 0;
  for (const s of sig.series) {
    let min = Infinity;
    let max = -Infinity;
    s.t.forEach((t, k) => {
      const v = s.y[k];
      if (t < lo || t > hi || v === null) return;
      min = Math.min(min, v);
      max = Math.max(max, v);
    });
    if (max >= min) span = Math.max(span, max - min);
  }
  return span;
}

/* Stack offset from the tallest single trace inside the time window, a little more than its
   range, so no peak runs into the lanes above it and a zoom on a small peak gives lanes that
   show it rather than the offset of the solvent peak. It follows the zoom until a value is
   typed; Fit to view brings that back. */
function setDefaultOffset(window) {
  const span = laneSpanIn(window);
  sig.offset = span > 0 ? Number((span * DEFAULT_OFFSET_FACTOR).toPrecision(2)) : 1;
  $("#sig-offset").value = sig.offset;
}

/* Every plot on the page is made here. uPlot draws its own legend under the plot by default, which
   repeats the trace names the page already lists in its key (signal chips, spectra list) above the
   plot, so the legend is always off and each plot reads cursor values on its own readout line. */
function makePlot(opts, data, holder) {
  return new uPlot({ ...opts, legend: { show: false } }, data, holder);
}

function axis(label) {
  const font = `${remPx("--text-xs")}px ${cssVar("--font-sans")}`;
  const rule = { stroke: cssVar("--color-rule"), width: cssNumber("--mark-width") };
  return {
    label,
    font,
    labelFont: `${cssVar("--weight-semibold")} ${font}`,
    stroke: cssVar("--color-ink-muted"),
    grid: rule,
    ticks: rule,
  };
}

/* How each shown trace is drawn: value * scale + lift. Overlay draws the recorded mAU. Stack lifts
   trace i by i * Offset, or with Normalize lanes scales each trace to its largest |mAU| inside the
   time window and lifts it by i lanes; top keeps that maximum for the lane's scale bar. */
function laneTransforms(window) {
  const lanesScaled = sig.layout === "stack" && sig.normalizeLanes;
  return sig.series.map((s, i) => {
    if (sig.layout !== "stack") return { lift: 0, scale: 1, top: null };
    if (!lanesScaled) return { lift: i * sig.offset, scale: 1, top: null };
    const [lo, hi] = window ?? [-Infinity, Infinity];
    let top = 0;
    s.t.forEach((t, k) => {
      const v = s.y[k];
      if (t >= lo && t <= hi && v !== null && Math.abs(v) > top) top = Math.abs(v);
    });
    return { lift: i * LANE_PITCH, scale: top > 0 ? 1 / top : 1, top };
  });
}

/* uPlot data in drawOrder; plot series k + 1 is sig.series[drawOrder()[k]]. */
function laneData() {
  return uPlot.join(
    drawOrder().map((i) => {
      const s = sig.series[i];
      const { lift, scale } = sig.lanes[i];
      return [s.t, lift === 0 && scale === 1 ? s.y : s.y.map((v) => (v === null ? null : v * scale + lift))];
    }),
  );
}

function traceName(s) {
  const number = s.id.match(/^\d+/)?.[0];
  return number ? `${number} ${s.label}` : s.label;
}

/* Colour key above the plot. The ChemStation header "DAD1 A, Sig=280,4 Ref=off (seq\\001-....D)"
   repeats the detector and folder for every trace, so the shared part is shown once and each
   trace becomes a chip: colour swatch (click to change), injection number and sample name.
   The full header stays in the chip tooltip. */
function renderTraceKey() {
  const split = sig.series.map((s) => {
    const header = s.header ?? s.label;
    const cut = header.lastIndexOf(" (");
    const signal = cut > 0 ? header.slice(0, cut) : "";
    const path = cut > 0 ? header.slice(cut + 2, -1) : "";
    const folder = path.includes("\\") ? path.slice(0, path.lastIndexOf("\\")) : "";
    return { signal, folder };
  });
  const shared = (key) => (split.length && split.every((p) => p[key] === split[0][key]) ? split[0][key] : "");
  const common = [shared("signal"), shared("folder")].filter(Boolean).join("  ·  ");
  $("#sig-common").textContent = common;
  $("#sig-common").hidden = !common;
  const clashes = colorClashes();
  const named = new Map(sig.series.map((s) => [s.id, traceName(s)]));
  $("#sig-headers").replaceChildren(
    ...sig.series.map((s) => {
      const color = colorOf(s.id);
      const others = clashes.get(s.id);
      const swatch = el("input", {
        type: "color",
        className: "signal__swatch",
        value: color,
        title: "Change the colour of this trace",
        "aria-label": `Colour of ${s.label}`,
        onchange: (event) => sendEdit(s.id, "color", event.target.value),
      });
      const header = s.header ?? s.label;
      const chip = el(
        "li",
        {
          className: others ? "signal__chip signal__chip--clash" : "signal__chip",
          title: others ? `${header}\nNearly the same colour as ${others.map((k) => named.get(k)).join(", ")}` : header,
        },
        swatch,
        traceName(s),
      );
      const style = traceStyle(s);
      if (sig.source === "dad" && sig.center.length > 1) {
        const line = el("span", { className: "signal__line", "aria-hidden": "true" });
        line.dataset.style = style;
        chip.append(line);
      }
      chip.style.color = color;
      return chip;
    }),
  );
  syncKeyToggle();
  const pairs = [];
  for (const [a, others] of clashes) {
    for (const b of others) if (a < b) pairs.push(`${named.get(a)} and ${named.get(b)}`);
  }
  const notes = [];
  if (pairs.length) notes.push(`${pairs.join("; ")}: nearly the same colour; pick another colour for one of them.`);
  if (sig.layout === "overlay" && sig.series.length > CROWDED_TRACES) {
    notes.push(`${sig.series.length} traces overlaid; above ${CROWDED_TRACES}, Stack or fewer traces read better.`);
  }
  $("#sig-color-note").textContent = notes.join(" ");
  $("#sig-color-note").hidden = notes.length === 0;
}

/* The trace key sits on one line with a "Show all N traces" button when its chips do not fit. */
function syncKeyToggle() {
  const list = $("#sig-headers");
  list.classList.toggle("signal__headers--collapsed", !sig.keyExpanded);
  const overflows = list.scrollWidth > list.clientWidth + 1 || list.scrollHeight > list.clientHeight + 1;
  const toggle = $("#sig-key-toggle");
  toggle.hidden = sig.series.length === 0 || !(sig.keyExpanded || overflows);
  toggle.textContent = sig.keyExpanded ? "Show one line" : `Show all ${sig.series.length} traces`;
  toggle.setAttribute("aria-expanded", String(sig.keyExpanded));
}

const READOUT_IDLE = "Hover the plot to read the time and the signal of the listed trace and of the trace nearest the pointer.";

/* One readout line instead of uPlot's legend: time, the trace listed in the peak table and the trace
   nearest the pointer, in recorded mAU (the stack lift and lane scale are taken back out). */
function renderReadout(u) {
  const box = $("#sig-readout");
  const { left, top } = u.cursor;
  if (left === undefined || left < 0) {
    box.textContent = READOUT_IDLE;
    return;
  }
  const t = u.posToVal(left, "x");
  const valueOf = (s) => nearestValue(s.t, s.y, t);
  const text = (s) => {
    const v = valueOf(s);
    return `${traceName(s)}: ${v === null ? "--" : `${v.toFixed(2)} mAU`}`;
  };
  const parts = [`${t.toFixed(3)} min`];
  const listed = sig.series.find((s) => s.id === focusedId());
  if (listed) parts.push(text(listed));
  let near = null;
  let gap = Infinity;
  sig.series.forEach((s, i) => {
    const v = valueOf(s);
    if (v === null) return;
    const { lift, scale } = sig.lanes[i];
    const d = Math.abs(u.valToPos(v * scale + lift, "y") - top);
    if (d < gap) {
      gap = d;
      near = s;
    }
  });
  if (near && near !== listed) parts.push(`nearest ${text(near)}`);
  box.textContent = parts.join("  ·  ");
}

function drawSignal() {
  const holder = $("#sig-plot");
  const keep = sig.zoomed && sig.plot ? [sig.plot.scales.x.min, sig.plot.scales.x.max] : null;
  if (sig.plot) sig.plot.destroy();
  sig.plot = null;
  holder.replaceChildren();
  const empty = sig.series.length === 0;
  holder.hidden = empty;
  $("#sig-empty").hidden = !empty;
  const lanesScaled = sig.layout === "stack" && sig.normalizeLanes;
  $("#sig-save").disabled = empty;
  $("#sig-reset").disabled = empty;
  $("#sig-readout").hidden = empty;
  $("#sig-readout").textContent = READOUT_IDLE;
  holder.dataset.tool = sig.tool;
  renderTraceKey();
  syncZoomControls();
  if (empty) return;

  sig.lanes = laneTransforms(keep);
  const focus = focusedId();
  const dim = sig.series.some((s) => s.id !== focus);
  const series = [
    { label: "Time (min)" },
    ...drawOrder().map((i) => {
      const s = sig.series[i];
      const focused = s.id === focus;
      return {
        label: s.label,
        stroke: colorOf(s.id),
        width: cssNumber(focused ? "--trace-width-focus" : "--trace-width"),
        alpha: dim && !focused ? cssNumber("--trace-dim-opacity") : 1,
        dash: lineDash(traceStyle(s)),
        spanGaps: true,
        points: { show: false },
      };
    }),
  ];
  const yAxis = axis(
    lanesScaled
      ? "Each lane scaled to its maximum in view"
      : sig.source === "dad"
        ? `mAU at ${sig.center.join(", ")} nm, bw ${sig.bw} nm`
        : "mAU",
  );
  // Lifted lanes are not mAU values, so a stack has no y tick values; the scale bars in drawLanes
  // give the mAU (one for the stack, or one per lane with Normalize lanes).
  if (sig.layout === "stack") yAxis.values = (u, splits) => splits.map(() => "");
  sig.plot = makePlot(
    {
      width: contentWidth(holder),
      height: remPx("--height-plot"),
      series,
      scales: { x: { time: false }, y: { range: yRange } },
      axes: [axis("Time (min)"), yAxis],
      // The page applies the zoom itself (onPlotSelect); the Peak window tool drags time only.
      cursor: {
        drag: { x: true, y: sig.tool === "zoom", uni: PLOT_UNI_PX, dist: PLOT_CLICK_SLOP_PX, setScale: false },
      },
      // Cursor values go to the readout line above the plot; the chips are the key.
      hooks: {
        draw: [drawPlotMarks],
        setSelect: [onPlotSelect],
        setCursor: [renderReadout],
        setScale: [onPlotScale],
      },
    },
    laneData(),
    holder,
  );
  bindPlotGestures(sig.plot);
  if (keep) sig.plot.setScale("x", { min: keep[0], max: keep[1] });
}

function paddedRange(u, min, max) {
  const span = max - min || Math.abs(max) || 1;
  return [min - span * Y_PAD_BELOW, max + span * Y_PAD_ABOVE];
}

/* A y range set by a box zoom stays through wheel zoom, pan and redraws until Reset zoom. */
function yRange(u, min, max) {
  return sig.yLock ? [...sig.yLock] : paddedRange(u, min, max);
}

/* In a stack the lanes follow the time window: with Normalize lanes each lane scale, else the
   default offset until one is typed (not under a y range set by a box zoom, which the lanes would
   leave). The data is rebuilt after a change of x; the rebuild stops once the lanes no longer change. */
function onPlotScale(u, key) {
  if (key !== "x") return;
  sig.zoomed = !isFullX(u);
  if (sig.layout !== "stack" || sig.refreshingLanes) return;
  const fitOffset = !sig.normalizeLanes && !sig.offsetEdited && !sig.yLock;
  if (!sig.normalizeLanes && !fitOffset) return;
  sig.refreshingLanes = true;
  queueMicrotask(() => {
    sig.refreshingLanes = false;
    if (sig.plot !== u) return;
    const window = [u.scales.x.min, u.scales.x.max];
    if (fitOffset) setDefaultOffset(sig.zoomed ? window : null);
    const next = laneTransforms(window);
    if (next.every((lane, i) => lane.scale === sig.lanes[i]?.scale && lane.lift === sig.lanes[i]?.lift)) return;
    sig.lanes = next;
    u.setData(laneData(), false);
    u.setScale("x", { min: window[0], max: window[1] });
  });
}

/* End of a drag; uPlot leaves the scales to the page. With the Peak window tool the time span goes
   into From and To. Otherwise the box zooms: a nearly horizontal drag zooms time only and a nearly
   vertical one y only (PLOT_UNI_PX); a box that sets y locks it. */
function onPlotSelect(u) {
  const { left, top, width, height } = u.select;
  if (width === 0 && height === 0) return;
  u.setSelect({ left: 0, top: 0, width: 0, height: 0 }, false);
  if (sig.tool === "window") {
    if (width > 0) fillPeakWindow(u.posToVal(left, "x"), u.posToVal(left + width, "x"), "nearest");
    return;
  }
  // uPlot clears its drag direction flags before this hook; a one-axis drag spans the other axis.
  const full = { width: u.bbox.width / uPlot.pxRatio, height: u.bbox.height / uPlot.pxRatio };
  const zoomX = width < full.width - 1;
  const zoomY = height < full.height - 1;
  pushZoom(u);
  if (zoomY) sig.yLock = [u.posToVal(top + height, "y"), u.posToVal(top, "y")];
  u.batch(() => {
    if (zoomX) u.setScale("x", { min: u.posToVal(left, "x"), max: u.posToVal(left + width, "x") });
    if (zoomY) u.setScale("y", { min: sig.yLock[0], max: sig.yLock[1] });
  });
}

function pushZoom(u) {
  sig.zoomStack = [...sig.zoomStack, { x: [u.scales.x.min, u.scales.x.max], y: sig.yLock }].slice(-ZOOM_STACK_CAP);
  syncZoomControls();
}

/* Wheel turns and arrow-key pans: the view before the first of a run of them goes on the zoom
   stack once, so Previous zoom steps back over the whole gesture. */
function pushZoomOnce(u) {
  if (!sig.gestureTimer) pushZoom(u);
  clearTimeout(sig.gestureTimer);
  sig.gestureTimer = setTimeout(() => {
    sig.gestureTimer = null;
  }, GESTURE_GAP_MS);
}

function previousZoom() {
  const u = sig.plot;
  const last = sig.zoomStack.at(-1);
  if (!u || !last) return;
  sig.zoomStack = sig.zoomStack.slice(0, -1);
  sig.yLock = last.y;
  u.batch(() => {
    u.setScale("x", { min: last.x[0], max: last.x[1] });
    if (last.y) u.setScale("y", { min: last.y[0], max: last.y[1] });
  });
  syncZoomControls();
}

function syncZoomControls() {
  $("#sig-zoom-back").disabled = sig.series.length === 0 || sig.zoomStack.length === 0;
}

/* A change of layout, offset, lanes or source changes the y units, so a locked y range is let go. */
function dropYZoom() {
  sig.yLock = null;
  sig.zoomStack = sig.zoomStack.map((entry) => ({ ...entry, y: null }));
}

/* Move the time window to start at lo, keeping its width and staying inside the run. */
function panTo(u, lo) {
  const xs = u.data[0];
  const span = u.scales.x.max - u.scales.x.min;
  const min = Math.max(xs[0], Math.min(lo, xs[xs.length - 1] - span));
  u.setScale("x", { min, max: min + span });
}

function isFullX(u) {
  const xs = u.data[0];
  const span = xs[xs.length - 1] - xs[0];
  const tolerance = span * 1e-9;
  return u.scales.x.min <= xs[0] + tolerance && u.scales.x.max >= xs[xs.length - 1] - tolerance;
}

/* Reset zoom and double-click: the whole run on x, y back to following the data, no history. */
function resetZoom() {
  const u = sig.plot;
  if (!u) return;
  sig.yLock = null;
  sig.zoomStack = [];
  syncZoomControls();
  const xs = u.data[0];
  u.setScale("x", { min: xs[0], max: xs[xs.length - 1] });
}

/* Wheel zooms time around the cursor and keeps a locked y range. A click that did not move adds
   the focused injection's spectrum with Alt held or with the Spectrum tool, unless a second click
   turns it into a double-click reset. Pan and the keys are bound once on the holder
   (bindPlotHolder), ahead of uPlot. */
function bindPlotGestures(u) {
  const over = u.over;
  let down = null;
  over.addEventListener("mousedown", (event) => {
    down = { x: event.clientX, y: event.clientY, alt: event.altKey };
  });
  over.addEventListener("mouseup", (event) => {
    if (!down) return;
    const moved = Math.hypot(event.clientX - down.x, event.clientY - down.y);
    const alt = down.alt || event.altKey;
    down = null;
    if (moved >= PLOT_CLICK_SLOP_PX || !(alt || sig.tool === "spectrum")) return;
    const t = u.posToVal(event.clientX - over.getBoundingClientRect().left, "x");
    clearTimeout(sig.clickTimer);
    sig.clickTimer = setTimeout(() => addSpectrumAt(t), DBLCLICK_WINDOW_MS);
  });
  over.addEventListener("dblclick", () => {
    clearTimeout(sig.clickTimer);
    resetZoom();
  });
  over.addEventListener(
    "wheel",
    (event) => {
      event.preventDefault();
      const xs = u.data[0];
      const { min, max } = u.scales.x;
      const at = u.posToVal(event.clientX - over.getBoundingClientRect().left, "x");
      const factor = event.deltaY < 0 ? WHEEL_ZOOM_IN : 1 / WHEEL_ZOOM_IN;
      const lo = Math.max(xs[0], at - (at - min) * factor);
      const hi = Math.min(xs[xs.length - 1], at + (max - at) * factor);
      if (!(hi > lo) || (lo === min && hi === max)) return;
      pushZoomOnce(u);
      u.setScale("x", { min: lo, max: hi });
    },
    { passive: false },
  );
}

/* Pan: Shift+drag or a middle-button drag moves the view (y too while it is locked). It runs in the
   capture phase so uPlot never starts a zoom box. A press gives the plot keyboard focus:
   Left and Right pan by PAN_KEY_FRACTION of the window, Backspace steps back one zoom. */
function bindPlotHolder(holder) {
  holder.addEventListener(
    "mousedown",
    (event) => {
      holder.focus({ preventScroll: true });
      const u = sig.plot;
      if (!u || !(event.button === 1 || (event.button === 0 && event.shiftKey))) return;
      event.preventDefault();
      event.stopPropagation();
      // One drag is one step of Previous zoom.
      pushZoom(u);
      const start = { x: event.clientX, y: event.clientY, xs: [u.scales.x.min, u.scales.x.max], lock: sig.yLock };
      const box = u.over.getBoundingClientRect();
      const move = (e) => {
        if (start.lock) {
          const dv = ((e.clientY - start.y) / box.height) * (start.lock[1] - start.lock[0]);
          sig.yLock = [start.lock[0] + dv, start.lock[1] + dv];
          u.setScale("y", { min: sig.yLock[0], max: sig.yLock[1] });
        }
        panTo(u, start.xs[0] - ((e.clientX - start.x) / box.width) * (start.xs[1] - start.xs[0]));
      };
      const up = () => {
        window.removeEventListener("mousemove", move);
        window.removeEventListener("mouseup", up);
      };
      window.addEventListener("mousemove", move);
      window.addEventListener("mouseup", up);
    },
    true,
  );
  holder.addEventListener("keydown", (event) => {
    const u = sig.plot;
    if (!u) return;
    if (event.key === "ArrowLeft" || event.key === "ArrowRight") {
      event.preventDefault();
      const step = (u.scales.x.max - u.scales.x.min) * PAN_KEY_FRACTION;
      pushZoomOnce(u);
      panTo(u, u.scales.x.min + (event.key === "ArrowLeft" ? -step : step));
    } else if (event.key === "Backspace") {
      event.preventDefault();
      previousZoom();
    }
  });
}

function drawPlotMarks(u) {
  drawWindowBands(u);
  drawPeakMarks(u);
  drawSpectrumMarks(u);
  drawLanes(u);
}

/* From and To of step 04 as typed or dragged but not added yet; null while either is missing. */
function pendingWindow() {
  const lo = parseFloat($("#peak-lo").value);
  const hi = parseFloat($("#peak-hi").value);
  return Number.isFinite(lo) && Number.isFinite(hi) && hi > lo ? { lo, hi } : null;
}

/* Step 04 windows on the time axis: each defined peak as a faint band with its name at the top,
   and the pending From-To window as an accent band. */
function drawWindowBands(u) {
  const bands = (app.snap?.definitions ?? []).map((d) => ({
    ...d,
    fill: cssVar("--definition-fill"),
    ink: cssVar("--color-ink-muted"),
  }));
  const pending = pendingWindow();
  if (pending) bands.push({ ...pending, name: "New peak", fill: cssVar("--window-fill"), ink: cssVar("--color-accent") });
  if (bands.length === 0) return;
  const { ctx } = u;
  const { left, top, width, height } = u.bbox;
  const pad = remPx("--space-1") * uPlot.pxRatio;
  withPlotClip(u, () => {
    ctx.textBaseline = "top";
    for (const band of bands) {
      const x0 = u.valToPos(band.lo, "x", true);
      const x1 = u.valToPos(band.hi, "x", true);
      ctx.fillStyle = band.fill;
      ctx.fillRect(x0, top, x1 - x0, height);
      // A band that starts left of the view keeps its name at the left edge of the plot; only
      // a cut band whose visible part is narrower than the name goes unnamed.
      const from = Math.max(x0, left);
      const visible = Math.min(x1, left + width) - from;
      if (x0 < left && visible < ctx.measureText(band.name).width + 2 * pad) continue;
      ctx.fillStyle = band.ink;
      ctx.fillText(band.name, from + pad, top + pad);
    }
  });
}

/* A dashed line at the time of each spectrum taken from a shown trace, in the colour of its
   entry in the spectra list. */
function drawSpectrumMarks(u) {
  const shown = new Set(sig.series.map((s) => s.id));
  const marks = sig.spectra.map((s) => ({ t: s.t, id: s.id, color: colorOf(s.id) })).filter((s) => shown.has(s.id));
  if (marks.length === 0) return;
  const { ctx } = u;
  const { top, height } = u.bbox;
  const dash = remPx("--space-1") * uPlot.pxRatio;
  withPlotClip(u, () => {
    ctx.setLineDash([dash, dash]);
    for (const mark of marks) {
      const x = u.valToPos(mark.t, "x", true);
      ctx.strokeStyle = mark.color;
      ctx.beginPath();
      ctx.moveTo(x, top);
      ctx.lineTo(x, top + height);
      ctx.stroke();
    }
  });
}

/* Largest 1, 2 or 5 times a power of ten that is not above value. */
function niceBelow(value) {
  if (!(value > 0)) return 0;
  const base = 10 ** Math.floor(Math.log10(value));
  return [5, 2, 1].map((m) => m * base).find((v) => v <= value * (1 + 1e-9));
}

/* Stack: the trace name above the left end of each lane baseline. The y axis of a stack has no
   values, so a scale bar at the right end gives the mAU: one on the bottom lane for lanes Offset
   apart, or with Normalize lanes one per lane in that lane's mAU. The texts sit on a paper
   backdrop, because a trace can run through its own label. */
function drawLanes(u) {
  if (sig.layout !== "stack") return;
  const { ctx } = u;
  const { left, width } = u.bbox;
  const pad = remPx("--space-1") * uPlot.pxRatio;
  const textHeight = remPx("--text-xs") * uPlot.pxRatio;
  const label = (text, x, y, align, color) => {
    const w = ctx.measureText(text).width;
    const x0 = align === "left" ? x : x - w;
    ctx.save();
    ctx.globalAlpha = cssNumber("--lane-label-backdrop");
    ctx.fillStyle = cssVar("--color-surface");
    ctx.fillRect(x0 - pad / 2, y - textHeight / 2 - pad / 2, w + pad, textHeight + pad);
    ctx.restore();
    ctx.textAlign = align;
    ctx.fillStyle = color;
    ctx.fillText(text, x, y);
  };
  // A vertical bar at the right end from lift up by bar mAU (drawn as bar * scale), with its value.
  const scaleBar = (bar, lift, scale, color) => {
    const x = left + width - pad;
    const base = u.valToPos(lift, "y", true);
    const end = u.valToPos(lift + bar * scale, "y", true);
    ctx.lineWidth = cssNumber("--scale-bar-width") * uPlot.pxRatio;
    ctx.strokeStyle = color;
    ctx.beginPath();
    ctx.moveTo(x, base);
    ctx.lineTo(x, end);
    ctx.stroke();
    label(`${Number(bar.toPrecision(3))} mAU`, x - pad, (base + end) / 2, "right", color);
  };
  withPlotClip(u, () => {
    ctx.textBaseline = "middle";
    sig.series.forEach((s, i) => {
      const { lift, scale, top } = sig.lanes[i];
      const base = u.valToPos(lift, "y", true);
      const color = colorOf(s.id);
      label(traceName(s), left + pad, base - pad - textHeight / 2, "left", color);
      if (top) scaleBar(niceBelow(top / 2), lift, scale, color);
    });
    if (sig.normalizeLanes || sig.series.length === 0) return;
    // The lanes share one mAU scale and stand Offset apart: one bar on the bottom lane gives it.
    const bar = niceBelow((sig.offset > 0 ? sig.offset : tallestIn([u.scales.x.min, u.scales.x.max])) / 2);
    if (bar) scaleBar(bar, 0, 1, cssVar("--color-ink-muted"));
  });
}

function baselineAt(p, t) {
  const { baseline_start_time: t0, baseline_start_value: v0, baseline_stop_time: t1, baseline_stop_value: v1 } = p;
  if ([t0, v0, t1, v1].some((v) => v === null) || t1 <= t0) return null;
  return v0 + ((t - t0) / (t1 - t0)) * (v1 - v0);
}

/* ChemStation marks on every shown trace in its own colour: baseline segment and drop lines from
   the signal to the baseline at the peak start and end. Vertical RT labels at the apex follow the
   RT labels menu: the trace whose peaks are listed below, every trace, or none. All labels share
   one list of occupied boxes, so a label that would cover another one, of any trace, is skipped;
   zooming in brings it back. The peak picked in the peak table is shaded and labelled first. */
function drawPeakMarks(u) {
  if (sig.source !== "aia") return;
  const listed = focusedId();
  const picked = sig.picked?.id === listed ? sig.picked : null;
  const traces = sig.series
    .map((trace, index) => ({
      trace,
      peaks: sig.peakCache.get(trace.id)?.peaks,
      lane: sig.lanes[index],
      color: colorOf(trace.id),
    }))
    .filter((entry) => entry.peaks);
  const labels = [];
  for (const entry of traces) {
    for (const p of entry.peaks) {
      const isPicked = picked !== null && entry.trace.id === picked.id && p.index === picked.index;
      const isListed = entry.trace.id === listed;
      if (isPicked || sig.rtLabels === "all" || (sig.rtLabels === "focused" && isListed)) {
        labels.push({ entry, p, rank: isPicked ? 0 : isListed ? 1 : 2 });
      }
    }
  }
  labels.sort((a, b) => a.rank - b.rank || a.p.rt - b.p.rt);
  withPlotClip(u, () => {
    for (const entry of traces) drawTraceMarks(u, entry, picked);
    const placed = [];
    for (const { entry, p } of labels) drawRtLabel(u, entry, p, placed);
  });
}

function withPlotClip(u, draw) {
  const { ctx } = u;
  const { left, top, width, height } = u.bbox;
  ctx.save();
  ctx.beginPath();
  ctx.rect(left, top, width, height);
  ctx.clip();
  ctx.lineWidth = cssNumber("--mark-width") * uPlot.pxRatio;
  ctx.font = `${remPx("--text-xs") * uPlot.pxRatio}px ${cssVar("--font-mono")}`;
  ctx.textAlign = "left";
  ctx.textBaseline = "middle";
  draw();
  ctx.restore();
}

function drawTraceMarks(u, { trace, peaks, lane, color }, picked) {
  const x = (v) => u.valToPos(v, "x", true);
  const y = (v) => u.valToPos(v * lane.scale + lane.lift, "y", true);
  const { ctx } = u;
  ctx.strokeStyle = color;
  ctx.fillStyle = color;
  for (const p of peaks) {
    if (picked && trace.id === picked.id && p.index === picked.index) shadePeak(u, trace, p, lane);
    if (baselineAt(p, p.rt) === null) continue;
    ctx.beginPath();
    ctx.moveTo(x(p.baseline_start_time), y(p.baseline_start_value));
    ctx.lineTo(x(p.baseline_stop_time), y(p.baseline_stop_value));
    for (const edge of [p.start, p.end]) {
      const top = nearestValue(trace.t, trace.y, edge);
      const foot = baselineAt(p, edge);
      if (top === null || foot === null) continue;
      ctx.moveTo(x(edge), y(top));
      ctx.lineTo(x(edge), y(foot));
    }
    ctx.stroke();
  }
}

/* Fill between the signal and the ChemStation baseline across the peak (peakBounds), as the
   integrated area is drawn in ChemStation. Without a baseline the fill closes along the chord. */
function shadePeak(u, trace, p, lane) {
  const bounds = peakBounds(p);
  if (!bounds) return;
  const [lo, hi] = bounds;
  const x = (v) => u.valToPos(v, "x", true);
  const y = (v) => u.valToPos(v * lane.scale + lane.lift, "y", true);
  const { ctx } = u;
  ctx.save();
  ctx.globalAlpha = cssNumber("--peak-pick-opacity");
  ctx.beginPath();
  let started = false;
  trace.t.forEach((t, i) => {
    const v = trace.y[i];
    if (t < lo || t > hi || v === null) return;
    if (started) ctx.lineTo(x(t), y(v));
    else ctx.moveTo(x(t), y(v));
    started = true;
  });
  for (const edge of [hi, lo]) {
    const foot = baselineAt(p, edge);
    if (started && foot !== null) ctx.lineTo(x(edge), y(foot));
  }
  ctx.closePath();
  ctx.fill();
  ctx.restore();
}

function drawRtLabel(u, { trace, lane, color }, p, placed) {
  const apex = nearestValue(trace.t, trace.y, p.rt);
  if (apex === null) return;
  const { ctx } = u;
  const text = p.rt.toFixed(3);
  const anchorX = u.valToPos(p.rt, "x", true);
  const anchorY = u.valToPos(apex * lane.scale + lane.lift, "y", true) - remPx("--space-1") * uPlot.pxRatio;
  const thickness = remPx("--text-xs") * uPlot.pxRatio;
  // The label is rotated to read upwards, so it covers its text width above the anchor. The box
  // keeps half a text height of gap on every side, so labels of two traces never touch end to
  // end and read as one number (4.3884.387), as _RT_LABEL_GAP_PT keeps them apart when saved.
  const gap = thickness / 2;
  const box = {
    left: anchorX - thickness / 2 - gap,
    right: anchorX + thickness / 2 + gap,
    top: anchorY - ctx.measureText(text).width - gap,
    bottom: anchorY + gap,
  };
  const covers = (o) => o.left < box.right && box.left < o.right && o.top < box.bottom && box.top < o.bottom;
  if (placed.some(covers)) return;
  placed.push(box);
  ctx.save();
  ctx.fillStyle = color;
  ctx.translate(anchorX, anchorY);
  ctx.rotate(-Math.PI / 2);
  ctx.fillText(text, 0, 0);
  ctx.restore();
}

function renderPeaks() {
  const id = focusedId();
  const data = id ? sig.peakCache.get(id) : null;
  const body = $("#sig-peaks tbody");
  const target = $("#sig-peaks-target");
  const ids = shownIds();
  target.replaceChildren(...ids.map((k) => el("option", { value: k }, `${seriesLabel(k)} (${k})`)));
  target.value = id ?? "";
  target.disabled = ids.length < 2;
  const empty = $("#sig-peaks-empty");
  empty.hidden = Boolean(data && data.peaks.length);
  empty.textContent = data
    ? "ChemStation reported no peaks for this injection."
    : "Click an injection name to list its peaks.";
  if (!data) {
    body.replaceChildren();
    return;
  }
  const rows = data.peaks.map((p) =>
    el(
      "tr",
      {
        className: sig.picked?.id === data.id && sig.picked.index === p.index ? "is-focused" : "",
        title: "Click to zoom the plot to this peak",
        onclick: (event) => {
          if (!event.target.closest("button")) zoomToPeak(data.id, p);
        },
      },
      el(
        "td",
        { className: "num" },
        el(
          "button",
          {
            type: "button",
            className: "inj-link",
            "aria-label": `Zoom to the peak at ${formatNumber(p.rt, 3)} min`,
            onclick: () => zoomToPeak(data.id, p),
          },
          formatNumber(p.rt, 3),
        ),
      ),
      el("td", { className: "mono" }, p.peak_type ?? "--"),
      el("td", { className: "num" }, formatArea(p.area)),
      el("td", { className: "num" }, formatArea(p.height)),
      el("td", { className: "num" }, formatNumber(p.width, 3)),
      el("td", { className: "num col-minor" }, formatNumber(p.symmetry, 2)),
      el("td", { className: "num col-minor" }, formatNumber(p.area_pct, 1)),
      purityCell(data, p),
      el("td", { className: "peak-defs" }, ...definitionTags(data.id, p)),
      el(
        "td",
        { className: "peak-actions" },
        el(
          "button",
          {
            type: "button",
            className: "btn btn--ghost",
            disabled: !peakBounds(p),
            title: "Copy a window around this peak (RT ± its width at half height) into From and To in step 04",
            onclick: () => usePeakWindow(p),
          },
          "Use as peak",
        ),
      ),
    ),
  );
  body.replaceChildren(...rows);
  const all = $("#sig-purity-all");
  all.disabled = !data.has_dad || data.peaks.length === 0;
  all.title = data.has_dad
    ? "Fill the Purity column for every peak of the listed injection"
    : "No DAD .UV file for this injection";
}

function purityKey(id, index) {
  return `${id}#${index}`;
}

function purityRange(res) {
  const [lo, hi] = res.wl_used || res.wl_range;
  const dropped = res.wl_used && (res.wl_used[0] > res.wl_range[0] || res.wl_used[1] < res.wl_range[1]);
  return `${lo} to ${hi} nm${dropped ? ", noisy channels dropped" : ""}`;
}

/* Purity column: a Purity button before the peak is compared, then the up / down match or n/a
   with the reason. A click (again) adds the up, apex and down spectra it compared. */
function purityCell(data, p) {
  if (!data.has_dad) return el("td", { className: "num purity-cell", title: "No DAD .UV file for this injection" }, "--");
  const res = sig.purity.get(purityKey(data.id, p.index));
  let text = "Purity";
  let title = "Compare the up-slope and down-slope spectra with the apex";
  if (res?.reason) {
    text = "n/a";
    title = res.reason;
  } else if (res) {
    text = `${formatNumber(res.up_match, 1)} / ${formatNumber(res.down_match, 1)}`;
    title = `cos² match ×1000 against the apex at the half-height up and down slopes, ${purityRange(res)}. Click to add the spectra it compared.`;
  }
  return el(
    "td",
    { className: `num purity-cell${res?.reason ? " purity-cell--na" : ""}` },
    el(
      "button",
      {
        type: "button",
        className: res ? "inj-link" : "btn btn--ghost",
        title,
        onclick: (event) => runPurity(data.id, p, event.currentTarget),
      },
      text,
    ),
  );
}

async function purityAll(button) {
  const id = focusedId();
  if (!id) return;
  await run(async () => {
    const res = await api("GET", `/api/purity-all?${new URLSearchParams({ id })}`);
    for (const p of res.peaks) sig.purity.set(purityKey(res.id, p.index), p);
    renderPeaks();
    scheduleResults();
  }, button);
}

/* Step 04 definitions whose window holds this peak's RT. When a window holds several peaks the
   definition uses the largest one, so the others are marked "not used". */
function definitionTags(id, p) {
  const hits = rowOf(id)?.hits ?? {};
  return (app.snap?.definitions ?? [])
    .filter((d) => d.lo <= p.rt && p.rt <= d.hi)
    .map((d) => {
      const hit = hits[d.name];
      const used = Boolean(hit?.detected) && hit.rt === p.rt;
      return el(
        "span",
        {
          className: used ? "def-tag" : "def-tag def-tag--unused",
          title: used
            ? `${d.name} (${formatNumber(d.lo, 2)} to ${formatNumber(d.hi, 2)} min) uses this peak.`
            : `${d.name} uses the larger peak at ${formatNumber(hit?.rt, 3)} min in the same window.`,
        },
        used ? d.name : `${d.name} (not used)`,
      );
    });
}

/* Time span of one peak: RT ± its width at half height, kept inside the ChemStation start and end.
   Start and end alone are not enough: they follow the baseline, which in a valley-to-valley run
   spans several peaks (the 4.83 min peak of a reference run starts at 2.60 min). */
function peakBounds(p) {
  const lo = Math.max(p.start ?? -Infinity, p.width ? p.rt - p.width : -Infinity);
  const hi = Math.min(p.end ?? Infinity, p.width ? p.rt + p.width : Infinity);
  return Number.isFinite(lo) && Number.isFinite(hi) && hi > lo ? [lo, hi] : null;
}

/* Zoom the time axis to the peak with its own span of room on each side; the y axis follows the
   data in view. The peak is shaded and its row highlighted. */
function zoomToPeak(id, p) {
  sig.picked = { id, index: p.index };
  const u = sig.plot;
  const bounds = peakBounds(p);
  if (u && bounds) {
    pushZoom(u);
    sig.yLock = null;
    const xs = u.data[0];
    const span = bounds[1] - bounds[0];
    u.setScale("x", { min: Math.max(xs[0], bounds[0] - span), max: Math.min(xs[xs.length - 1], bounds[1] + span) });
    u.redraw(false);
  }
  renderPeaks();
}

/* From and To take the window widened to whole 0.01 min (the precision the definitions table
   shows), the plot shows it as the pending band, and the cursor goes to Name so the definition only
   needs a name. block is how far Name scrolls into view. */
function fillPeakWindow(lo, hi, block) {
  $("#peak-lo").value = (Math.floor(lo * 100 + 1e-6) / 100).toFixed(2);
  $("#peak-hi").value = (Math.ceil(hi * 100 - 1e-6) / 100).toFixed(2);
  sig.plot?.redraw(false);
  const name = $("#peak-name");
  name.scrollIntoView({ block, behavior: "smooth" });
  name.focus({ preventScroll: true });
  name.select();
}

/* "Use as peak": the peak span (peakBounds) becomes the pending window. */
function usePeakWindow(p) {
  const [lo, hi] = peakBounds(p);
  fillPeakWindow(lo, hi, "center");
}

/* What the Subtract menu takes off a spectrum the user adds: none, start, baseline or a time in min. */
function spectrumRef() {
  const mode = $("#spec-ref").value;
  if (mode !== "time") return mode;
  const text = $("#spec-ref-time").value;
  const t = Number(text);
  return text !== "" && Number.isFinite(t) ? String(t) : "none";
}

/* role is up, apex or down for the three purity spectra and empty for a spectrum the user added.
   Purity spectra always have the baseline purity subtracted (the peak index picks it), so the
   plot shows the spectra that were compared; the others follow the Subtract menu. */
async function fetchSpectrum(id, t, role = "", index = null) {
  const ref = role ? "baseline" : spectrumRef();
  const query = new URLSearchParams({ id, t, ref });
  if (index !== null) query.set("index", index);
  const res = await api("GET", `/api/spectrum?${query}`);
  sig.spectrumKey += 1;
  const subtracted = res.ref ? `, ${res.ref.text}` : res.ref_note ? ` (raw: ${res.ref_note})` : "";
  return {
    key: sig.spectrumKey,
    id,
    t: res.t,
    role,
    index,
    ref,
    subtracted: Boolean(res.ref),
    name: seriesLabel(id),
    label: `${seriesLabel(id)}${role ? ` ${role}` : ""} @ ${res.t.toFixed(3)} min${subtracted}`,
    wl: res.wl,
    a: res.a,
    quiet: res.wl_quiet,
  };
}

/* The Subtract menu changed: fetch the added spectra again; purity spectra keep their baseline. */
async function refreshSpectra() {
  const ticket = ++sig.spectraTicket;
  const epoch = sig.epoch;
  const fresh = new Map(
    await Promise.all(sig.spectra.filter((s) => !s.role).map(async (s) => [s.key, await fetchSpectrum(s.id, s.t)])),
  );
  if (ticket !== sig.spectraTicket || epoch !== sig.epoch) return;
  // The list as it is now: spectra added or taken out meanwhile stay added or out.
  sig.spectra = sig.spectra.map((s) => fresh.get(s.key) ?? s);
  renderSpectra();
}

/* Same injection, time, purity role and subtraction: the same spectrum. */
function sameSpectrum(a, b) {
  return a.id === b.id && a.t === b.t && a.role === b.role && a.ref === b.ref && a.index === b.index;
}

/* Adds the spectra not shown yet; one already in the list is not added a second time. */
function addSpectra(entries) {
  const fresh = entries.filter((s, i) => !sig.spectra.some((o) => sameSpectrum(o, s)) && entries.findIndex((o) => sameSpectrum(o, s)) === i);
  sig.spectra = [...sig.spectra, ...fresh].slice(-SPECTRA_CAP);
  renderSpectra();
}

/* The up, apex and down spectra of one peak's purity, in the list. */
function puritySpectra(id, index) {
  return sig.spectra.filter((s) => s.role && s.id === id && s.index === index);
}

async function addSpectrumAt(t) {
  const id = focusedId();
  if (!id) {
    showError("Click an injection name first; spectra come from the focused injection.");
    return;
  }
  if (!rowOf(id)?.has_dad) {
    showError(`${id} has no DAD .UV file, so it has no spectra.`);
    return;
  }
  const epoch = sig.epoch;
  await run(async () => {
    const spectrum = await fetchSpectrum(id, t);
    if (epoch === sig.epoch) addSpectra([spectrum]);
  });
}

/* A purity value clicked while its three spectra are in the list takes them out again. */
async function runPurity(id, peak, button) {
  const shown = puritySpectra(id, peak.index);
  if (shown.length > 0 && sig.purity.has(purityKey(id, peak.index))) {
    sig.spectra = sig.spectra.filter((s) => !shown.includes(s));
    renderSpectra();
    const box = $("#sig-purity");
    box.hidden = false;
    box.textContent = `Purity spectra of the peak at ${formatNumber(peak.rt, 3)} min removed; click its purity value again to show them.`;
    return;
  }
  const epoch = sig.epoch;
  await run(async () => {
    const res = await api("GET", `/api/purity?${new URLSearchParams({ id, index: peak.index })}`);
    if (epoch !== sig.epoch) return;
    sig.purity.set(purityKey(id, peak.index), res);
    renderPeaks();
    scheduleResults();
    const box = $("#sig-purity");
    box.hidden = false;
    if (res.reason) {
      box.textContent = `Purity not available for the peak at ${formatNumber(peak.rt, 3)} min: ${res.reason}.`;
      return;
    }
    box.textContent =
      `Peak at ${formatNumber(peak.rt, 3)} min: up ${formatNumber(res.up_match, 1)}, down ${formatNumber(res.down_match, 1)} ` +
      `(cos^2 match x1000 against the apex at half-height up and down slopes, ${purityRange(res)}). ` +
      `The spectra below have the peak baseline ${formatNumber(res.start, 3)} to ${formatNumber(res.end, 3)} min subtracted, as compared.`;
    const times = [
      ["up", res.up_time],
      ["apex", res.apex_time],
      ["down", res.down_time],
    ];
    const spectra = await Promise.all(times.map(([role, t]) => fetchSpectrum(id, t, role, peak.index)));
    if (epoch === sig.epoch) addSpectra(spectra);
  }, button);
}

/* The quiet channels of a spectrum are those purity compares (the server drops the noisy low
   wavelengths); Normalize and the starting y range use only them, so solvent noise below about
   225 nm does not flatten the spectrum of a small peak. */
function inQuiet(s, i) {
  return !s.quiet || (s.wl[i] >= s.quiet[0] && s.wl[i] <= s.quiet[1]);
}

function shownValues(s) {
  if (!sig.normalize) return s.a;
  let top = 0;
  s.a.forEach((v, i) => {
    if (v !== null && inQuiet(s, i) && Math.abs(v) > top) top = Math.abs(v);
  });
  return top > 0 ? s.a.map((v) => (v === null ? null : v / top)) : s.a;
}

/* Wavelength range the spectra plot starts with: from the lowest quiet channel to the last
   channel, so the noisy short-wavelength channels are not drawn as a block of vertical lines;
   null when a spectrum has no quiet range or the quiet channels start at the first one. */
function spectraXRange() {
  if (sig.spectra.length === 0 || sig.spectra.some((s) => !s.quiet)) return null;
  const lo = Math.min(...sig.spectra.map((s) => s.quiet[0]));
  const first = Math.min(...sig.spectra.map((s) => s.wl[0]));
  const hi = Math.max(...sig.spectra.map((s) => s.wl[s.wl.length - 1]));
  return lo > first && hi > lo ? [lo, hi] : null;
}

/* y range of the shown spectra over their quiet channels, padded by 5 %; null without data. */
function spectraYRange() {
  let lo = Infinity;
  let hi = -Infinity;
  for (const s of sig.spectra) {
    shownValues(s).forEach((v, i) => {
      if (v === null || !inQuiet(s, i)) return;
      lo = Math.min(lo, v);
      hi = Math.max(hi, v);
    });
  }
  if (!(hi >= lo)) return null;
  const pad = (hi - lo) * 0.05 || 1;
  return [lo - pad, hi + pad];
}

/* Line styles of spectra: purity roles have fixed ones (apex solid, up dashed, down dotted), and
   further spectra of one injection take the next style, so spectra of a trace share its colour. */
const SPECTRUM_STYLES = { apex: "solid", up: "dashed", down: "dotted" };
const SPECTRUM_STYLE_CYCLE = ["solid", "dashed", "dotted"];

function spectrumStyles(spectra) {
  const seen = new Map();
  return spectra.map((s) => {
    let style = SPECTRUM_STYLES[s.role];
    if (!style) {
      const n = seen.get(s.id) ?? 0;
      seen.set(s.id, n + 1);
      style = SPECTRUM_STYLE_CYCLE[n % SPECTRUM_STYLE_CYCLE.length];
    }
    return { color: colorOf(s.id), style };
  });
}

/* Canvas dash pattern of a line style, in device pixels. */
function lineDash(style) {
  const unit = remPx("--space-1") * uPlot.pxRatio;
  if (style === "dashed") return [unit * 2, unit];
  if (style === "dotted") return [unit / 2, unit / 2];
  if (style === "dashdot") return [unit * 2, unit / 2, unit / 2, unit / 2];
  return [];
}

function renderSpectra() {
  // The chromatogram marks the time of each spectrum.
  sig.plot?.redraw(false);
  const styles = spectrumStyles(sig.spectra);
  const list = $("#spec-list");
  list.replaceChildren(
    ...sig.spectra.map((s, i) => {
      const item = el(
        "li",
        {},
        s.label,
        el(
          "button",
          {
            type: "button",
            className: "btn btn--ghost",
            "aria-label": `Remove ${s.label}`,
            onclick: () => {
              sig.spectra = sig.spectra.filter((other) => other.key !== s.key);
              renderSpectra();
            },
          },
          "Remove",
        ),
      );
      item.style.setProperty("--swatch", styles[i].color);
      item.style.setProperty("--swatch-style", styles[i].style);
      item.dataset.style = styles[i].style;
      return item;
    }),
  );
  const holder = $("#spec-plot");
  if (sig.specPlot) sig.specPlot.destroy();
  sig.specPlot = null;
  holder.replaceChildren();
  const empty = sig.spectra.length === 0;
  holder.hidden = empty;
  $("#spec-readout").hidden = empty;
  $("#spec-readout").textContent = SPEC_READOUT_IDLE;
  $("#spec-empty").hidden = !empty;
  $("#spec-save").disabled = empty;
  const start = empty ? null : spectraXRange();
  const note = $("#spec-quiet-note");
  note.hidden = !start;
  note.textContent = start
    ? `The plot and Save spectra start at ${formatNumber(start[0], 0)} nm: shorter wavelengths carry solvent noise that purity leaves out. The saved CSV keeps every channel.`
    : "";
  if (empty) return;
  sig.specPlot = makePlot(
    {
      width: contentWidth(holder),
      height: remPx("--height-spectra"),
      series: [
        { label: "Wavelength (nm)" },
        ...sig.spectra.map((s, i) => ({
          label: s.label,
          stroke: styles[i].color,
          dash: lineDash(styles[i].style),
          width: cssNumber("--trace-width"),
          spanGaps: true,
          points: { show: false },
        })),
      ],
      // Auto-ranging (first draw, double-click) fits y to the quiet channels; a box zoom sets
      // its own range.
      scales: {
        // Only the whole-span auto range (first draw, double-click) starts at the quiet channels;
        // a box zoom keeps its own range.
        x: {
          time: false,
          range: (u, min, max) => {
            const xs = u.data?.[0] ?? [];
            const whole = xs.length > 0 && min <= xs[0] && max >= xs[xs.length - 1];
            return (whole && spectraXRange()) || [min, max];
          },
        },
        y: { range: (u, min, max) => spectraYRange() ?? [min, max] },
      },
      // Cursor values go to the readout line above the plot; the spectra list is the key.
      hooks: { setCursor: [renderSpectraReadout] },
      axes: [
        axis("Wavelength (nm)"),
        axis(sig.normalize ? "Normalized" : sig.spectra.some((s) => s.subtracted) ? "mAU minus reference" : "mAU"),
      ],
      cursor: { drag: { x: true, y: true, dist: PLOT_CLICK_SLOP_PX } },
    },
    uPlot.join(sig.spectra.map((s) => [s.wl, shownValues(s)])),
    holder,
  );
}

const SPEC_READOUT_IDLE = "Hover the plot to read the wavelength and the spectrum nearest the pointer.";

/* Readout line of the spectra plot: wavelength and the value of the spectrum nearest the pointer. */
function renderSpectraReadout(u) {
  const box = $("#spec-readout");
  const { left, top, idx } = u.cursor;
  if (left === undefined || left < 0 || idx === null || idx === undefined) {
    box.textContent = SPEC_READOUT_IDLE;
    return;
  }
  let near = 0;
  let gap = Infinity;
  for (let i = 1; i < u.series.length; i++) {
    const v = u.data[i][idx];
    if (v === null || v === undefined) continue;
    const d = Math.abs(u.valToPos(v, "y") - top);
    if (d < gap) {
      gap = d;
      near = i;
    }
  }
  const parts = [`${u.data[0][idx].toFixed(0)} nm`];
  if (near) parts.push(`${u.series[near].label}: ${u.data[near][idx].toFixed(sig.normalize ? 3 : 2)}${sig.normalize ? "" : " mAU"}`);
  box.textContent = parts.join("  ·  ");
}

function showSignalSaved(result) {
  $("#sig-saved-count").textContent = `${result.files.length} files written.`;
  $("#sig-saved-files").replaceChildren(...result.files.map((path) => el("li", {}, path)));
  showOpenFolder("#sig-saved", result.folder);
  $("#sig-saved").hidden = false;
}

/* Where Save this view and Save spectra write: the views subfolder of the step 06 folder. */
function renderSaveTarget() {
  const folder = $("#out-dir").value.trim();
  const sep = folder.includes("\\") && !folder.includes("/") ? "\\" : "/";
  $("#sig-save-target").textContent = folder
    ? `Saves to ${folder.replace(/[\\/]+$/, "")}${sep}views (output folder of step 06)`
    : "Enter an output folder in step 06 first.";
}

async function saveView(button) {
  const u = sig.plot;
  if (!u) return;
  const width = $("#sig-view-width").value;
  const body = {
    name: $("#sig-view-name").value.trim(),
    rt_labels: sig.source === "aia" ? sig.rtLabels : "none",
    focus: focusedId(),
    normalize_lanes: sig.layout === "stack" && sig.normalizeLanes,
    legend: $("#sig-legend").value,
    width_mm: width ? Number(width) : null,
    // One id per injection; a DAD extract at several wavelengths has one trace (and colour) per
    // injection and wavelength, in the order the server sends them.
    ids: [...new Set(sig.series.map((s) => s.id))],
    colors: sig.series.map((s) => colorOf(s.id)),
    source: sig.source,
    label: sig.labelSource,
    center: sig.center,
    bw: sig.bw,
    x_range: [u.scales.x.min, u.scales.x.max],
    y_range: [u.scales.y.min, u.scales.y.max],
    mode: sig.layout,
    offset: sig.layout === "stack" ? sig.offset : 0,
    output_dir: $("#out-dir").value,
  };
  await run(async () => {
    const result = await postWithOverwrite("/api/view-figure", body);
    if (result) showSignalSaved(result);
  }, button);
}

/* Save spectra writes what the spectra plot shows: each spectrum in its colour and line style,
   the shown wavelength and y range, and the Legend and Width of the save bar. */
async function saveSpectra(button) {
  const u = sig.specPlot;
  const styles = spectrumStyles(sig.spectra);
  const width = $("#sig-view-width").value;
  // A wavelength range the user zoomed to is sent; the starting range is not, so the server
  // starts the figure at the quiet channels and writes every channel into the CSV.
  const start = spectraXRange() ?? (u ? [u.data[0][0], u.data[0][u.data[0].length - 1]] : null);
  const zoomedX = u && start && (u.scales.x.min !== start[0] || u.scales.x.max !== start[1]);
  const body = {
    // name and role let the saved legend say the shared injection and baseline once.
    items: sig.spectra.map(({ id, t, label, ref, index, name, role }, i) => ({
      id,
      t,
      label,
      name,
      role,
      ref,
      index,
      color: styles[i].color,
      style: styles[i].style,
    })),
    normalize: sig.normalize,
    x_range: zoomedX ? [u.scales.x.min, u.scales.x.max] : null,
    y_range: u ? [u.scales.y.min, u.scales.y.max] : null,
    legend: $("#sig-legend").value,
    width_mm: width ? Number(width) : null,
    name: $("#sig-view-name").value.trim(),
    output_dir: $("#out-dir").value,
  };
  await run(async () => {
    const result = await postWithOverwrite("/api/spectra-figure", body);
    if (result) showSignalSaved(result);
  }, button);
}

for (const button of document.querySelectorAll("[data-layout]")) {
  button.addEventListener("click", () => {
    sig.layout = button.dataset.layout;
    for (const other of document.querySelectorAll("[data-layout]")) {
      other.setAttribute("aria-pressed", String(other === button));
    }
    dropYZoom();
    renderSignal();
  });
}

for (const button of document.querySelectorAll("[data-tool]")) {
  button.addEventListener("click", () => {
    sig.tool = button.dataset.tool;
    for (const other of document.querySelectorAll("[data-tool]")) {
      other.setAttribute("aria-pressed", String(other === button));
    }
    drawSignal();
  });
}

$("#sig-offset").addEventListener("input", (event) => {
  const value = Number(event.target.value);
  if (!Number.isFinite(value) || value < 0) return;
  sig.offset = value;
  sig.offsetEdited = true;
  dropYZoom();
  drawSignal();
});

$("#sig-offset-fit").addEventListener("click", () => {
  sig.offsetEdited = false;
  setDefaultOffset(shownWindow());
  dropYZoom();
  drawSignal();
});

$("#sig-normalize").addEventListener("change", (event) => {
  sig.normalizeLanes = event.target.checked;
  dropYZoom();
  updateSourceControls();
  drawSignal();
});

$("#sig-source").addEventListener("change", (event) => {
  sig.source = event.target.value;
  dropYZoom();
  renderSignal();
});

$("#sig-label").addEventListener("change", (event) => {
  sig.labelSource = event.target.value;
  scheduleSignal();
});

/* A value the cube cannot give never stays in the inputs: it is refused here when the cube range is
   known, and by the server otherwise (loadSignal puts the drawn extract back). */
function acceptedBand() {
  if ($("#error").dataset.source === "band") clearError();
  scheduleSignal();
}

$("#sig-center").addEventListener("change", (event) => {
  const parsed = parseCenters(event.target.value);
  if (parsed.error) {
    refuseBand(parsed.error);
    return;
  }
  sig.center = parsed.values;
  event.target.value = parsed.values.join(", ");
  acceptedBand();
});

$("#sig-bw").addEventListener("change", (event) => {
  const value = Number(event.target.value);
  if (event.target.value === "" || !Number.isFinite(value) || value <= 0) {
    refuseBand("Bandwidth must be a number greater than 0 nm.");
    return;
  }
  if (sig.wlRange && value > sig.wlRange[1] - sig.wlRange[0]) {
    refuseBand(`Bandwidth ${value} nm is wider than the DAD range, ${sig.wlRange[0]} to ${sig.wlRange[1]} nm.`);
    return;
  }
  sig.bw = value;
  acceptedBand();
});

$("#sig-reset").addEventListener("click", resetZoom);
$("#sig-zoom-back").addEventListener("click", previousZoom);
$("#sig-key-toggle").addEventListener("click", () => {
  sig.keyExpanded = !sig.keyExpanded;
  syncKeyToggle();
});
bindPlotHolder($("#sig-plot"));
for (const selector of ["#peak-lo", "#peak-hi"]) {
  $(selector).addEventListener("input", () => sig.plot?.redraw(false));
}
$("#sig-colors-reset").addEventListener("click", resetColors);
$("#sig-purity-all").addEventListener("click", (event) => purityAll(event.currentTarget));
$("#sig-peaks-target").addEventListener("change", (event) => {
  // The menu lists drawn traces only; the one focused so far stays in the overlay.
  if (sig.focus) sig.checked.add(sig.focus);
  focusInjection(event.target.value);
});
$("#sig-rt-labels").addEventListener("change", (event) => {
  sig.rtLabels = event.target.value;
  sig.plot?.redraw(false);
});
$("#sig-save").addEventListener("click", (event) => saveView(event.currentTarget));
$("#out-dir").addEventListener("input", renderSaveTarget);
$("#spec-save").addEventListener("click", (event) => saveSpectra(event.currentTarget));
$("#spec-normalize").addEventListener("change", (event) => {
  sig.normalize = event.target.checked;
  renderSpectra();
});
$("#spec-ref").addEventListener("change", (event) => {
  const time = $("#spec-ref-time");
  time.hidden = event.target.value !== "time";
  // "Spectrum at a time" starts from the time of the last spectrum added, the one just clicked.
  const last = sig.spectra.findLast((s) => !s.role);
  if (!time.hidden && time.value === "" && last) time.value = last.t.toFixed(3);
  run(refreshSpectra);
});
$("#spec-ref-time").addEventListener("change", () => run(refreshSpectra));
$("#results-purity").addEventListener("click", (event) => {
  run(async () => {
    const res = await api("POST", "/api/purity-defined", {});
    const missing = res.without_dad.length
      ? ` ${res.without_dad.join(", ")} ${res.without_dad.length === 1 ? "has" : "have"} no DAD .UV file.`
      : "";
    const note = $("#results-purity-note");
    note.textContent = `Purity computed for ${plural(res.computed, "detected peak")}; see the Purity columns of the Peaks table.${missing}`;
    note.hidden = false;
    await loadResults();
  }, event.currentTarget);
});
$("#results-filter").addEventListener("input", (event) => {
  app.results.filter = event.target.value;
  renderResults(app.results.data);
});
$("#results-copy").addEventListener("click", (event) => {
  run(() => copyResultsTable(event.currentTarget), event.currentTarget);
});
$("#prism-copy").addEventListener("click", (event) => {
  const peak = $("#prism-peak").value;
  const note = app.results.data?.prism?.[peak]?.concentration?.review;
  if ($("#prism-quantity").value === "concentration" && note) {
    if (!window.confirm(`${peak}: ${note}\n\nCopy these concentrations without flags to Prism anyway?`)) return;
  }
  run(() => copyForPrism(event.currentTarget), event.currentTarget);
});
for (const selector of ["#prism-peak", "#prism-layout", "#prism-quantity"]) {
  $(selector).addEventListener("change", () => {
    $("#prism-copy").textContent = "Copy for Prism";
    $("#prism-note").hidden = true;
  });
}
$("#prism-peak").addEventListener("change", renderPrismQuantity);
$("#prism-quantity").addEventListener("change", (event) => {
  app.prismQuantity = event.target.value;
});

const plotWidths = new Map();
new ResizeObserver(() => {
  for (const [plot, holder, height] of [
    [sig.plot, $("#sig-plot"), "--height-plot"],
    [sig.specPlot, $("#spec-plot"), "--height-spectra"],
  ]) {
    const width = contentWidth(holder);
    if (!plot || plotWidths.get(holder) === width) continue;
    plotWidths.set(holder, width);
    plot.setSize({ width, height: remPx(height) });
  }
  syncKeyToggle();
}).observe($("#step-signal"));

/* Re-opening the same folder may follow a re-export or re-integration, and a restore changes labels
   and colours; drop cached traces and peaks and invalidate any request still in flight so it
   cannot refill the cache with old peaks. */
function dropSignalCache() {
  clearTimeout(sig.timer);
  sig.ticket += 1;
  sig.epoch += 1;
  sig.peakCache = new Map();
  sig.purity = new Map();
  sig.key = "";
}

/* POST /api/open. When it would throw away edits the server answers 409; ask, then resend. */
async function openPath(body, button) {
  await withSession(async () => {
    let snap;
    try {
      snap = await api("POST", "/api/open", body);
    } catch (error) {
      if (error.status !== 409 || error.data.confirm !== "discard") throw error;
      if (!window.confirm(error.message)) {
        // The open sequence stays: the path field names it again, so a later Load reads it.
        if (app.snap?.open) $("#seq-path").value = app.snap.seq_dir;
        return;
      }
      snap = await api("POST", "/api/open", { ...body, discard: true });
    }
    app.tableShape = "";
    app.ignoredOffer = null;
    app.offerDiscarded = false;
    calib.ticket += 1;
    dropSignalCache();
    return snap;
  }, button);
}

async function restoreSession(path, button) {
  await withSession(async () => {
    const current = app.snap?.edit_count || 0;
    if (current && !window.confirm(`Replace your ${plural(current, "current edit")} with the saved session?`)) return;
    const snap = await api("POST", "/api/restore", { path });
    calib.ticket += 1;
    app.tableShape = "";
    dropSignalCache();
    return snap;
  }, button);
}

$("#open-form").addEventListener("submit", (event) => {
  event.preventDefault();
  openPath({ path: $("#seq-path").value }, event.submitter);
});

$("#open-session").addEventListener("click", (event) => {
  openPath({ path: $("#seq-path").value, session: true }, event.currentTarget);
});

/* Folder panel: walk the data folders the way the ChemStation navigation tree does and open a
   sequence with one click. The drive list jumps between drives (C:, D:, network drives) and on
   macOS or Linux between home, / and mounted volumes; walking up alone never leaves a drive. */
function setBrowserShown(shown) {
  $("#browser").hidden = !shown;
  $("#browse-open").hidden = shown;
}

function browseUrl(path) {
  return `/api/browse?${new URLSearchParams({ path: path ?? "" })}`;
}

async function browseTo(path) {
  const ticket = ++app.browseTicket;
  await run(async () => {
    const data = await api("GET", browseUrl(path));
    if (ticket === app.browseTicket) showFolder(data);
  });
}

/* One folder of the panel. While it picks the step 06 output folder a click walks into any
   folder, a sequence included, instead of opening it. */
function showFolder(data) {
  app.browsePath = data.path;
  const pick = app.pickOutput;
  $("#browse-path").textContent = data.path;
  $("#browse-up").disabled = !data.parent;
  $("#browse-up").onclick = () => browseTo(data.parent);
  // An empty path is the folder that holds the open sequence.
  $("#browse-current").disabled = !app.snap?.open;
  const lower = (p) => p.toLowerCase();
  const under = (root) => {
    const r = lower(root.path).replace(/[\\/]+$/, "");
    const p = lower(data.path);
    return p === r || p.startsWith(`${r}/`) || p.startsWith(`${r}\\`) || r === "";
  };
  const current = data.roots.filter(under).sort((a, b) => b.path.length - a.path.length)[0];
  $("#browse-root").replaceChildren(
    ...data.roots.map((r) => el("option", { value: r.path, selected: r === current }, r.name)),
  );
  // tag: "sequence" for a folder of .D injections, "session" for an output folder with a chromafig.json.
  const tagOf = (e) => (e.sequence ? "sequence" : e.session ? "session" : "");
  // A sequence shows what it holds before it is opened: injections, the AIA export and the date.
  const detailsText = (d) =>
    [plural(d.injections, "injection"), d.aia ? ".aia export" : "no .aia export", d.date].filter(Boolean).join(" · ");
  const item = (label, tag, path, onclick, details) =>
    el(
      "li",
      {},
      el(
        "button",
        {
          type: "button",
          title: path === app.seqDir ? `${path} (open now)` : path,
          className: `browser__item${tag ? " browser__item--seq" : ""}${path === app.seqDir ? " browser__item--current" : ""}`,
          onclick,
        },
        el(
          "span",
          { className: "browser__name" },
          label,
          details ? el("span", { className: "browser__meta" }, detailsText(details)) : null,
        ),
        tag ? el("span", { className: "browser__tag" }, tag) : "",
      ),
    );
  const items = data.entries.map((e) =>
    item(e.name, tagOf(e), e.path, () => (tagOf(e) && !pick ? openSequence(e.path) : browseTo(e.path)), e.details),
  );
  if (tagOf(data) && !pick) {
    items.unshift(item("Open this folder", tagOf(data), data.path, () => openSequence(data.path), data.details));
  }
  if (items.length === 0) items.push(el("li", { className: "browser__empty" }, "No sub-folders here."));
  $("#browse-list").replaceChildren(...items);
}

// Choose folder starts at the typed output folder or the nearest folder above it that exists:
// the default folder under chromafig_out is made by the first Save.
const PICK_PARENT_TRIES = 8;

function parentFolder(path) {
  const trimmed = path.replace(/[\\/]+$/, "");
  const cut = Math.max(trimmed.lastIndexOf("/"), trimmed.lastIndexOf("\\"));
  if (cut < 0) return "";
  const parent = trimmed.slice(0, cut);
  if (/^[A-Za-z]:$/.test(parent)) return `${parent}\\`;
  return parent || "/";
}

function setPicking(on) {
  app.pickOutput = on;
  $("#browse-pick").hidden = !on;
  $("#browse-note").hidden = on;
  $("#browser").classList.toggle("is-picking", on);
}

async function chooseOutputFolder() {
  setPicking(true);
  setBrowserShown(true);
  $("#browser").scrollIntoView({ block: "nearest", behavior: "smooth" });
  const ticket = ++app.browseTicket;
  let path = $("#out-dir").value.trim();
  for (let i = 0; path && i < PICK_PARENT_TRIES; i += 1) {
    try {
      const data = await api("GET", browseUrl(path));
      if (ticket === app.browseTicket) showFolder(data);
      return;
    } catch (error) {
      if (error.status !== 400) throw error; // not there yet: try the folder above it
      path = parentFolder(path);
    }
  }
  if (ticket === app.browseTicket) await browseTo("");
}

function endPicking() {
  setPicking(false);
  browseTo(app.browsePath);
}

$("#browse-pick-use").addEventListener("click", () => {
  $("#out-dir").value = app.browsePath;
  renderSaveTarget();
  endPicking();
  $("#step-save").scrollIntoView({ block: "nearest", behavior: "smooth" });
  $("#out-dir").focus();
});
$("#browse-pick-cancel").addEventListener("click", endPicking);

/* A click on the sequence that is already open only scrolls to its table: reloading would throw
   away the edits. A reload from disk stays available through Load, which asks first. */
function openSequence(path) {
  if (app.snap?.open && path === app.seqDir) {
    $("#step-table").scrollIntoView({ block: "start", behavior: "smooth" });
    return;
  }
  $("#seq-path").value = path;
  $("#open-form").requestSubmit();
}

$("#browse-root").addEventListener("change", (event) => browseTo(event.target.value));
$("#browse-current").addEventListener("click", () => browseTo(""));
$("#browse-open").addEventListener("click", () => setBrowserShown(true));
$("#browse-close").addEventListener("click", () => {
  if (app.pickOutput) endPicking();
  setBrowserShown(false);
});
browseTo("");

/* Sample map: a CSV with one row per injection replaces names, conditions, roles,
   concentrations and include flags in one step. Before anything changes the panel shows every
   row with the injection it names and the value of each cell now and after. A row that names no
   injection, or a role the app does not know, needs "Apply anyway"; any other problem stops the
   import on the server and changes nothing. */
const MAP_FIELDS = [
  { field: "key", label: "Injection named by", multi: false, required: true },
  { field: "sample_name", label: "Sample name from", multi: true },
  { field: "condition", label: "Condition from", multi: true },
  { field: "role", label: "Role from", multi: false },
  { field: "concentration", label: "Concentration from", multi: false },
  { field: "include", label: "Include from", multi: false },
];
const MAP_CELL_LABELS = {
  sample_name: "Sample name",
  condition: "Condition",
  role: "Role",
  concentration: "Conc.",
  include: "Include",
};
const PEAK_LEVEL_PREFIX = "concentration:";
/* picked holds the columns of the joined fields in the order the user picked them; asked numbers
   the checks so a slow answer for an older choice does not overwrite a newer one. */
const mapState = { text: "", columns: [], picked: {}, check: null, asked: 0 };

/* Korean Excel saves "CSV" in CP949 unless "CSV UTF-8" is chosen; read UTF-8 first, then EUC-KR. */
async function readCsvText(file) {
  const bytes = await file.arrayBuffer();
  try {
    return new TextDecoder("utf-8", { fatal: true }).decode(bytes);
  } catch {
    return new TextDecoder("euc-kr").decode(bytes);
  }
}

async function openSampleMap(file) {
  const text = await readCsvText(file);
  await run(async () => {
    const preview = await api("POST", "/api/map-preview", { text });
    mapState.text = text;
    renderMapPanel(file.name, preview);
  });
}

function renderMapPanel(name, preview) {
  $("#map-name").textContent = `${name}, ${preview.rows} rows`;
  mapState.columns = preview.columns;
  mapState.picked = {};
  mapState.check = null;
  const fields = MAP_FIELDS.map(({ field, label, multi, required }) => {
    const chosen = preview.guess[field];
    if (multi) {
      mapState.picked[field] = Array.isArray(chosen) ? [...chosen] : chosen ? [chosen] : [];
      return el(
        "div",
        { className: "field chip-pick", dataset: { mapMulti: field } },
        el("span", { className: "field__label" }, label),
        el("div", { className: "chip-pick__list" }),
        el("span", { className: "field__hint chip-pick__joined" }),
      );
    }
    const select = el(
      "select",
      { className: "input", dataset: { map: field }, onchange: () => checkMap() },
      el("option", { value: "", selected: !chosen }, required ? "Choose a column" : "Leave unchanged"),
      ...preview.columns.map((c) => el("option", { value: c, selected: c === chosen }, c)),
    );
    return el("label", { className: "field" }, el("span", { className: "field__label" }, label), select);
  });
  $("#map-fields").replaceChildren(...fields);
  for (const field of Object.keys(mapState.picked)) renderChips(field);
  $("#map-report").hidden = true;
  $("#map-panel").hidden = false;
  checkMap();
}

/* An ordered picker: the chips show the chosen columns in pick order, numbered, and are joined
   with a space in that order. The menu after them adds one more column. */
function renderChips(field) {
  const box = document.querySelector(`#map-fields [data-map-multi="${field}"]`);
  const label = MAP_FIELDS.find((f) => f.field === field).label;
  const picked = mapState.picked[field];
  if (field === "condition") $("#map-group-warning").hidden = picked.length > 0;
  const changed = () => {
    renderChips(field);
    checkMap();
  };
  const chips = picked.map((column, index) =>
    el(
      "span",
      { className: "chip-pick__chip" },
      el("span", { className: "chip-pick__order" }, String(index + 1)),
      el("span", {}, column),
      el(
        "button",
        {
          type: "button",
          className: "chip-pick__remove",
          title: `Remove ${column}`,
          "aria-label": `Remove ${column} from ${label}`,
          onclick: () => {
            picked.splice(index, 1);
            changed();
          },
        },
        "\u00d7",
      ),
    ),
  );
  const rest = mapState.columns.filter((c) => !picked.includes(c));
  const add = el(
    "select",
    {
      className: "input chip-pick__add",
      "aria-label": `Add a column to ${label}`,
      disabled: rest.length === 0,
      onchange: (event) => {
        if (!event.target.value) return;
        picked.push(event.target.value);
        changed();
      },
    },
    el("option", { value: "" }, picked.length ? "+ Add another column" : "Leave unchanged"),
    ...rest.map((c) => el("option", { value: c }, c)),
  );
  box.querySelector(".chip-pick__list").replaceChildren(...chips, add);
  renderJoinedHint(field);
}

/* Under each joined picker: the text one matched row gets, so the order can be checked. The row
   with the most words is shown, so a row with empty cells does not hide the order. */
function renderJoinedHint(field) {
  const hint = document.querySelector(`#map-fields [data-map-multi="${field}"] .chip-pick__joined`);
  if (!hint) return;
  const picked = mapState.picked[field];
  if (picked.length === 0) {
    hint.textContent = "Not changed.";
    return;
  }
  const order = picked.length > 1 ? `Joined with a space in this order: ${picked.join(" + ")}.` : "";
  const words = (row) => row.cells[field].after.split(" ").filter(Boolean).length;
  const exampleRow = (mapState.check?.rows ?? [])
    .filter((row) => row.cells[field])
    .reduce((best, row) => (best && words(best) >= words(row) ? best : row), null);
  const example = exampleRow ? ` Row ${exampleRow.row} gives "${exampleRow.cells[field].after}".` : "";
  hint.textContent = `${order}${example}`.trim();
}

function currentMapping() {
  const mapping = {};
  for (const select of document.querySelectorAll("#map-fields [data-map]")) {
    mapping[select.dataset.map] = select.value || null;
  }
  for (const [field, columns] of Object.entries(mapState.picked)) mapping[field] = [...columns];
  return mapping;
}

async function checkMap() {
  const ask = ++mapState.asked;
  let check = null;
  let problem = "";
  try {
    check = await api("POST", "/api/map-check", { text: mapState.text, mapping: currentMapping() });
  } catch (error) {
    problem = error.message;
  }
  if (ask !== mapState.asked) return;
  mapState.check = check;
  renderMapCheck(check, problem);
}

function mapCellLabel(field) {
  return field.startsWith(PEAK_LEVEL_PREFIX) ? `Conc. ${field.slice(PEAK_LEVEL_PREFIX.length)}` : MAP_CELL_LABELS[field];
}

function renderMapCheck(check, problem) {
  const apply = $("#map-apply");
  $("#map-problem").hidden = !problem;
  $("#map-problem").textContent = problem ? `${problem} Nothing can be applied until this is fixed.` : "";
  apply.disabled = !check;
  apply.textContent = check?.needs_confirm ? "Apply anyway" : "Apply to the table";
  apply.classList.toggle("btn--warn", Boolean(check?.needs_confirm));
  for (const field of Object.keys(mapState.picked)) renderJoinedHint(field);
  const confirm = $("#map-confirm");
  if (!check) {
    confirm.hidden = true;
    $("#map-summary").textContent = "";
    $("#map-check thead").replaceChildren();
    $("#map-check tbody").replaceChildren();
    return;
  }
  const { report, fields, rows } = check;
  const warnings = [];
  if (report.unmatched_rows.length) {
    warnings.push(`${report.unmatched_rows.length} row(s) match no injection and are skipped: ${report.unmatched_rows.join(", ")}.`);
  }
  if (report.unknown_roles.length) {
    warnings.push(`Unknown role ${report.unknown_roles.join(", ")}: those injections keep their current role.`);
  }
  confirm.hidden = warnings.length === 0;
  confirm.replaceChildren(
    ...warnings.map((text) => el("p", { className: "map__confirm-line" }, text)),
    warnings.length ? el("p", { className: "map__confirm-line" }, "Fix the file, or choose Apply anyway to apply the other rows.") : "",
  );
  const changing = rows.filter((row) => Object.values(row.cells).some((cell) => cell.before !== cell.after)).length;
  const kept = report.not_in_file.length ? ` Not in the file (unchanged): ${plural(report.not_in_file.length, "injection")}.` : "";
  $("#map-summary").textContent = `Matched ${report.matched} of ${plural(report.rows, "row")}. Highlighted changes: ${plural(changing, "injection")}.${kept}`;
  $("#map-check thead").replaceChildren(
    el(
      "tr",
      {},
      el("th", {}, "Row"),
      el("th", {}, currentMapping().key),
      el("th", {}, "Injection"),
      ...fields.map((field) => el("th", {}, mapCellLabel(field))),
    ),
  );
  $("#map-check tbody").replaceChildren(
    ...rows.map((row) => {
      const tr = el(
        "tr",
        { className: row.injection_id ? "" : "map__row--unmatched", dataset: { row: row.row } },
        el("td", {}, String(row.row)),
        el("td", {}, row.key),
        el("td", { className: row.injection_id ? "" : "map__cell--warn" }, row.injection_id ?? "No injection: skipped"),
      );
      for (const field of fields) {
        const cell = row.cells[field];
        if (!cell) {
          tr.append(el("td", {}));
          continue;
        }
        if (field === "role" && row.unknown_role) {
          tr.append(el("td", { className: "map__cell--warn" }, `${row.unknown_role}: keeps ${cell.before}`));
          continue;
        }
        const changed = cell.before !== cell.after;
        tr.append(
          el(
            "td",
            { className: changed ? "map__cell--changed" : "", dataset: { field } },
            changed ? `${cell.before || "(empty)"} \u2192 ${cell.after || "(empty)"}` : cell.after,
          ),
        );
      }
      return tr;
    }),
  );
}

function mapReportText(report) {
  const lines = [`Updated ${report.matched} injections from ${report.rows} rows.`];
  if (report.unmatched_rows.length) {
    lines.push(`Skipped, no injection for: ${report.unmatched_rows.join(", ")}.`);
  }
  if (report.not_in_file.length) {
    lines.push(`${report.not_in_file.length} injections are not in the file and keep their values.`);
  }
  if (report.unknown_roles.length) {
    lines.push(`Unknown role ${report.unknown_roles.join(", ")} kept the current role.`);
  }
  const peakColumns = Object.keys(report.peak_columns || {});
  if (peakColumns.length) lines.push(`Levels of ${peakColumns.join(", ")} came from their own columns.`);
  if ((report.unknown_peak_columns || []).length) {
    lines.push(`Skipped ${report.unknown_peak_columns.join(", ")}: no peak of that name is defined.`);
  }
  return lines.join(" ");
}

$("#map-file").addEventListener("change", async (event) => {
  const [file] = event.target.files;
  event.target.value = "";
  if (file) await openSampleMap(file);
});
$("#map-export").addEventListener("click", async (event) => {
  await run(async () => {
    const result = await postWithOverwrite("/api/map-export", { output_dir: $("#out-dir").value });
    if (!result) return;
    $("#map-report").textContent = `Sample map written to ${result.files[0]}. Edit it in Excel and import it here again.`;
    $("#map-report").hidden = false;
  }, event.currentTarget);
});
$("#map-cancel").addEventListener("click", () => {
  $("#map-panel").hidden = true;
});
$("#map-apply").addEventListener("click", async (event) => {
  await run(async () => {
    const anyway = Boolean(mapState.check?.needs_confirm);
    const res = await api("POST", "/api/map-apply", { text: mapState.text, mapping: currentMapping(), anyway });
    $("#map-panel").hidden = true;
    const back = res.snapshot.undo ? " Undo last change puts the table back as it was." : "";
    $("#map-report").textContent = `${mapReportText(res.report)}${back}`;
    $("#map-report").hidden = false;
    render(res.snapshot);
  }, event.currentTarget);
});

/* An error from the last Add peak goes as soon as the user changes the form or tries again, also
   when the browser stops the attempt for an empty field before submit runs. */
function clearPeakFormError() {
  $("#peak-form-error").hidden = true;
  $("#peak-form-error").textContent = "";
}
$("#peak-form").addEventListener("input", clearPeakFormError);
$("#peak-form").addEventListener("invalid", clearPeakFormError, true);

$("#peak-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  clearPeakFormError();
  const name = $("#peak-name").value.trim();
  const lo = Number($("#peak-lo").value);
  const hi = Number($("#peak-hi").value);
  if (!(hi > lo)) {
    showError(`The window must have To greater than From (got ${lo} and ${hi}).`, "peak-form");
    return;
  }
  const ok = await postDefinitions((defs) => [...defs, { name, lo, hi }], event.submitter, "peak-form");
  if (ok) {
    // The figure turns to the new peak once the server holds it; a refused peak leaves the
    // figure where it was, so no figure request asks for a peak that does not exist.
    app.view.peak = name;
    renderViewer(app.snap.definitions);
    event.target.reset();
    sig.plot?.redraw(false);
  }
});

$("#bulk-pick").addEventListener("change", (event) => {
  const condition = event.target.value;
  event.target.value = "";
  if (condition) selectCondition(condition);
});
$("#bulk-role-set").addEventListener("click", (event) => bulkSet("role", $("#bulk-role").value, event.currentTarget));
$("#bulk-condition-set").addEventListener("click", (event) =>
  bulkSet("condition", $("#bulk-condition").value.trim(), event.currentTarget),
);
$("#bulk-conc-set").addEventListener("click", (event) => {
  const parsed = parseConcentration($("#bulk-conc").value);
  if (parsed.error) {
    showError(`Conc. for the selected rows: ${parsed.error} No row was changed.`);
    return;
  }
  bulkSet("concentration", parsed.value, event.currentTarget);
});
$("#bulk-include").addEventListener("click", (event) => bulkSet("include", true, event.currentTarget));
$("#bulk-exclude").addEventListener("click", (event) => bulkSet("include", false, event.currentTarget));
$("#bulk-clear").addEventListener("click", () => {
  sig.checked = new Set();
  sig.focus = null;
  renderSignal();
});
$("#bulk-fill").addEventListener("click", () => {
  $("#fill-panel").hidden = false;
  renderFillPreview();
});
$("#fill-which").addEventListener("change", renderFillPreview);
$("#fill-role").addEventListener("change", renderFillPreview);
$("#fill-cancel").addEventListener("click", () => {
  $("#fill-panel").hidden = true;
});
$("#fill-apply").addEventListener("click", (event) => applyFill(event.currentTarget));

$("#view-peak").addEventListener("change", (event) => {
  app.view.peak = event.target.value;
  renderAxisFields();
  renderUnitNote();
  scheduleFigure();
});

// Only the figure-kind buttons: the Overlay and Stack buttons of step 03 are .seg__item as well.
for (const button of document.querySelectorAll("#viewer [data-kind]")) {
  button.addEventListener("click", () => selectKind(button.dataset.kind));
}

$("#view-error").addEventListener("change", async (event) => {
  app.view.error = event.target.value;
  await postFigureOptions({ error_bar: event.target.value });
  scheduleFigure();
});

$("#view-nd").addEventListener("change", (event) => postFigureOptions({ not_detected: event.target.value }));
$("#view-below-loq").addEventListener("change", (event) => postFigureOptions({ below_loq: event.target.value }));
$("#fig-annotate").addEventListener("change", (event) => postFigureOptions({ annotate: event.target.checked }));

$("#window-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  $("#window-note").textContent = "";
  await run(async () => {
    const result = await postWithOverwrite("/api/window-export", {
      output_dir: $("#out-dir").value,
      peak: $("#window-peak").value,
      center: $("#window-center").value,
      width: $("#window-width").value,
    });
    if (result) $("#window-note").textContent = `Saved separately: ${result.files[0]}`;
  }, event.submitter);
});

$("#save-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const button = event.submitter;
  await withSession(async () => {
    const outputDir = $("#out-dir").value;
    const result = await postSave({ output_dir: outputDir, error_bar: app.view.error, protect_prism: true });
    if (!result) return;
    renderSavedFiles(result);
    // Save resets the count of changes not saved yet.
    return api("GET", "/api/injections");
  }, button);
});

/* POST /api/save. While an autosave is on offer and not restored, Save would remove it, so the
   server asks first as it does for a change (see sendChange): OK saves with discard, Cancel
   writes nothing and the offer stays. */
async function postSave(body) {
  try {
    return await postWithOverwrite("/api/save", body);
  } catch (error) {
    if (error.status !== 409 || error.data.confirm !== "discard") throw error;
    if (!app.offerDiscarded && !window.confirm(error.message)) {
      throw new ApiFailure("Not saved. Your changes not saved are still offered: choose Restore to keep them.", 409, error.data);
    }
    app.offerDiscarded = true;
    return postWithOverwrite("/api/save", { ...body, discard: true });
  }
}

function renderSavedFiles(result) {
  $("#saved-count").textContent = app.snap.definitions.length
    ? `${plural(result.files.length, "file")} written.`
    : "Only the session (chromafig.json) was written, as no peak is defined yet; it keeps the table for the next start. Add a peak in step 04 for figures and CSVs.";
  // A concentration Prism CSV holds the numbers alone; its limits and fit status go here.
  const notes = result.notes || {};
  $("#saved-files").replaceChildren(
    ...Object.entries(result.withheld || {}).map(([peak, reason]) =>
      el("li", { className: "signal__note--warn" }, `${peak}: Prism concentrations withheld. ${reason} See the flagged concentrations CSV for review.`),
    ),
    ...result.files.map((path) =>
      el("li", {}, path, ...(notes[path] ? [el("span", { className: "files__note" }, notes[path])] : [])),
    ),
  );
  showOpenFolder("#saved", result.folder);
  $("#saved").hidden = false;
}

/* Open folder under a list of written files: the server shows the folder in Explorer, Finder or
   the file manager; it opens only folders this run wrote into. */
function showOpenFolder(box, folder) {
  const button = $(`${box}-open`);
  const note = $(`${box}-open-note`);
  button.hidden = !folder;
  note.hidden = true;
  button.onclick = () =>
    run(async () => {
      const res = await api("POST", "/api/reveal", { path: folder });
      note.textContent = `Opened ${res.opened} in the file manager.`;
      note.hidden = false;
    }, button);
}

$("#out-choose").addEventListener("click", () => chooseOutputFolder());

/* Menu bar: the actions any step needs, wired to the buttons the steps already have. Buttons
   that act on one table or figure stay where they are. */
const MOD_KEY = /Mac|iPhone|iPad/.test(navigator.platform) ? "Cmd" : "Ctrl";
for (const kbd of document.querySelectorAll("#menubar kbd[data-key]")) {
  kbd.textContent = `${MOD_KEY}+${kbd.dataset.key}`;
}

function renderMenu(snap) {
  $("#app-version").textContent = snap.version ? `chromafig ${snap.version}` : "";
  $('#menubar [data-menu="save"]').disabled = !snap.open;
}

function closeMenus(except) {
  for (const menu of document.querySelectorAll("#menubar details[open]")) {
    if (menu !== except) menu.open = false;
  }
}

function goToStep(id) {
  $(`#${id}`).scrollIntoView({ block: "start", behavior: "smooth" });
}

function openFolderFromMenu() {
  goToStep("step-open");
  setBrowserShown(true);
  $("#seq-path").focus({ preventScroll: true });
}

function saveFromMenu() {
  if (!app.snap?.open) return;
  goToStep("step-save");
  $("#save-form").requestSubmit();
}

const MENU_ACTIONS = {
  "open-folder": openFolderFromMenu,
  "open-session": () => $("#open-session").click(),
  save: saveFromMenu,
};

// toggle does not bubble; the capture phase still reaches the bar. One menu is open at a time.
$("#menubar").addEventListener("toggle", (event) => {
  if (event.target.open) closeMenus(event.target);
}, true);

$("#menubar").addEventListener("click", (event) => {
  const item = event.target.closest(".menu__item");
  if (!item || item.disabled) return;
  closeMenus();
  if (item.dataset.step) {
    goToStep(item.dataset.step);
  } else if (item.dataset.link) {
    run(async () => {
      const res = await api("POST", "/api/open-link", { target: item.dataset.link });
      const status = $("#menu-status");
      status.textContent = `Opened ${item.textContent.trim()} in the browser.`;
      status.title = res.opened;
    });
  } else {
    MENU_ACTIONS[item.dataset.menu]();
  }
});

document.addEventListener("click", (event) => {
  if (!event.target.closest("#menubar")) closeMenus();
});

/* Ctrl+S saves and Ctrl+O opens a folder (Cmd on a Mac). Ctrl+Z is Undo last change, except in a
   text field, where it undoes the typing as usual. */
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape") closeMenus();
  if (!(event.ctrlKey || event.metaKey) || event.altKey || event.isComposing) return;
  const key = event.key.toLowerCase();
  if (key === "s") {
    event.preventDefault();
    saveFromMenu();
  } else if (key === "o") {
    event.preventDefault();
    openFolderFromMenu();
  } else if (key === "z" && !event.shiftKey && !event.target.closest("input, textarea, select, [contenteditable]")) {
    const undo = $("#table-undo");
    if (!undo.disabled && !undo.hidden) {
      event.preventDefault();
      undo.click();
    }
  }
});

run(async () => render(await api("GET", "/api/injections")));
