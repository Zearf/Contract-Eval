"use strict";

const $ = (id) => document.getElementById(id);
const session = document.querySelector('meta[name="local-session"]').content;
const hosted = document.body.dataset.appMode === "hosted";
let source = null;
let account = {};
let selectedPages = new Set();
let page = 1;
let zoom = 100;
let rows = [];
let busy = false;
let watchingLogin = false;
let manual = false;
let exported = false;
let proposalFiles = [];
let estimate = null;
let measure = 1;
let rowViews = [];

async function api(path, data = {}, options = {}) {
  const response = await fetch("/api/" + path, {
    method: "POST",
    headers: { "X-Local-Session": session, ...(options.headers || {"Content-Type": "application/json"}) },
    body: options.raw ? data : JSON.stringify(data),
  });
  if (!response.ok) {
    const payload = await response.json().catch(() => ({}));
    throw Error(payload.error || "The app could not complete the request. Try again.");
  }
  return options.blob ? response.blob() : response.json();
}

function notice(message, error = false) {
  $("notice-text").textContent = message || "";
  $("notice").hidden = !message;
  $("notice").classList.toggle("error", error);
}

function setMenu(open) {
  $("account-toggle").setAttribute("aria-expanded", String(open));
  $("accounts").hidden = !open;
}

function stage(name) {
  for (const item of document.querySelectorAll("[data-step]")) {
    if (item.dataset.step === name) item.setAttribute("aria-current", "step");
    else item.removeAttribute("aria-current");
  }
  $("welcome").hidden = name !== "upload";
  $("document").hidden = name === "upload";
  $("selection").hidden = name !== "pages";
  $("review").hidden = name !== "review";
  $("section-title").textContent = name === "review" ? "Review and export" : hosted ? "Document preview" : "Select the proposal pages";
}

function displayAccount() {
  if (hosted) {
    if (account.max_upload_mb && account.max_pages) {
      $("upload-formats").textContent = `PDF, PNG or JPG · Up to ${account.max_proposals} files, ${account.max_upload_mb} MB and ${account.max_pages} pages total`;
    }
    updateSelection();
    return;
  }
  $("account-title").textContent = account.enabled ? "ChatGPT connected" : "ChatGPT";
  document.querySelector(".signal").classList.toggle("live", Boolean(account.enabled));
  $("account-menu-title").textContent = account.email || "ChatGPT account";
  $("account-description").textContent = account.enabled ? "Using your ChatGPT plan."
    : account.connected ? "Plan usage is disabled." : "Connect your ChatGPT plan to extract quantities.";
  const action = account.enabled ? "Add account" : account.connected ? "Enable plan usage"
    : account.reconnect ? "Reconnect ChatGPT" : "Continue with ChatGPT";
  $("welcome-connect").textContent = action;
  $("connect").textContent = action;
  $("disconnect").hidden = !account.connected;
  $("connection-title").textContent = account.enabled ? "ChatGPT connected" : "Connect your ChatGPT account";
  $("connection-copy").textContent = account.enabled ? account.email : "Sign in once to use your ChatGPT plan for extraction.";
  $("welcome-connect").hidden = Boolean(account.enabled);
  $("saved-accounts").replaceChildren();
  for (const saved of account.accounts || []) {
    if (!account.enabled || saved.id !== account.reconnect) {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "button button-small";
      button.textContent = "Use " + saved.label;
      button.addEventListener("click", () => signIn(saved.id));
      $("saved-accounts").append(button);
    }
  }
  updateSelection();
}

async function refreshAccount(showMessage = false) {
  account = await api("status");
  displayAccount();
  if (showMessage && account.message) notice(account.message, !account.enabled && Boolean(account.reconnect));
}

const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

async function signIn(identifier) {
  if (watchingLogin) return;
  const authTab = window.open("about:blank", "_blank");
  if (!authTab) {
    notice("Allow pop-ups for the app and choose Continue with ChatGPT again.", true);
    return;
  }
  authTab.opener = null;
  watchingLogin = true;
  try {
    const result = await api("login", {
      account: identifier === undefined ? (account.enabled ? null : account.reconnect) : identifier,
      consent: Boolean(account.connected && !account.enabled && identifier === undefined),
    });
    authTab.location.replace(result.url);
    setMenu(false);
    notice("Finish signing in in the ChatGPT tab, then return here.");
    for (let attempt = 0; attempt <= 150; attempt++) {
      await wait(2000);
      await refreshAccount();
      if (!account.pending) {
        notice(account.message || (account.enabled ? "Connected. You can now extract quantities."
          : "Sign-in expired. Choose Continue with ChatGPT to try again."), !account.enabled);
        return;
      }
      if (authTab.closed) break;
    }
    notice("Sign-in was closed or timed out. Choose Continue with ChatGPT to try again.", true);
  } catch (error) {
    authTab.close();
    notice(error.message, true);
  } finally {
    watchingLogin = false;
  }
}

function pageLabel(number) {
  const file = source.files?.find((entry) => number >= entry.start && number < entry.start + entry.pages);
  if (file) return file.pdf ? `${file.name} · Page ${number - file.start + 1} of ${file.pages}` : file.name;
  return source.pdf ? `Page ${number} of ${source.pages}` : "Original image";
}

function setPage(number) {
  if (!source || !Number.isInteger(number) || number < 1 || number > source.pages) return;
  page = number;
  $("page-label").textContent = pageLabel(page);
  $("page-image").src = `/page/${source.id}/${page}/preview`;
  $("page-image").alt = pageLabel(page);
  $("page-number").value = page;
  $("page-number").max = source.pages;
  $("prev").disabled = page === 1;
  $("next").disabled = page === source.pages;
  $("viewer").scrollTo(0, 0);
}

function setZoom(value) {
  zoom = Math.max(100, Math.min(250, value));
  $("page-image").dataset.zoom = String(zoom);
  $("zoom-out").disabled = zoom === 100;
  $("zoom-in").disabled = zoom === 250;
}

function updateSelection() {
  const count = hosted ? (source?.pages || 0) : selectedPages.size;
  $("selection-count").textContent = `${count} ${count === 1 ? "page" : "pages"} selected`;
  $("extract").disabled = !source || !count || busy || (hosted && (!account.enabled || !estimate));
  $("extract").textContent = hosted ? "Extract quantities and notes"
    : account.enabled ? "Extract quantities" : "Connect ChatGPT to extract";
  if (hosted) {
    $("selection-heading").textContent = "Extract quantities and notes";
    $("selection-help").textContent = count > 1
      ? `We'll scan all ${count} proposal pages for handwritten quantities and notes.`
      : "We'll scan the uploaded proposal for handwritten quantities and notes.";
    $("send-info").textContent = account.enabled
      ? "Extraction sends proposal pages to Google Gemini. Estimate matching happens in the app."
      : "Extraction is unavailable until the site owner configures it.";
  }
  $("choose-file").disabled = busy;
  $("new-file").disabled = busy;
  $("apply-range").disabled = busy;
  $("range").disabled = busy;
  $("select-all-pages").disabled = !source || busy;
  for (const button of $("thumb-grid").querySelectorAll("button")) {
    const number = Number(button.dataset.page);
    const checked = selectedPages.has(number);
    button.setAttribute("aria-pressed", String(checked));
    button.querySelector("span").textContent = (checked ? "✓ " : "") + (source.pdf ? `Page ${number}` : "Image");
    button.disabled = busy;
  }
  if (hosted) renderUploads();
}

function makeThumbnails() {
  const list = document.createDocumentFragment();
  for (let number = 1; number <= source.pages; number++) {
    const button = document.createElement("button");
    button.className = "thumb";
    button.type = "button";
    button.dataset.page = number;
    button.setAttribute("aria-label", `Select page ${number}`);
    const image = document.createElement("img");
    image.alt = "";
    image.src = `/page/${source.id}/${number}/thumb`;
    image.loading = "lazy";
    button.append(image, document.createElement("span"));
    button.addEventListener("click", () => {
      if (selectedPages.has(number)) selectedPages.delete(number);
      else selectedPages.add(number);
      setPage(number);
      updateSelection();
    });
    list.append(button);
  }
  $("thumb-grid").replaceChildren(list);
  updateSelection();
}

function renderUploads() {
  const list = $("proposal-list");
  list.replaceChildren(...proposalFiles.map((file, index) => {
    const entry = document.createElement("li");
    const name = document.createElement("span");
    name.textContent = file.name;
    const remove = document.createElement("button");
    remove.type = "button";
    remove.className = "quiet";
    remove.textContent = "Remove";
    remove.setAttribute("aria-label", "Remove " + file.name);
    remove.disabled = busy;
    remove.addEventListener("click", () => {
      proposalFiles.splice(index, 1);
      renderUploads();
    });
    entry.append(name, remove);
    return entry;
  }));
  list.hidden = !proposalFiles.length;
  $("choose-file").textContent = proposalFiles.length ? "Add proposals" : "Choose proposals";
  $("choose-estimate").disabled = busy;
  $("choose-estimate").textContent = estimate ? "Replace estimate" : "Choose estimate";
  $("estimate-status").textContent = estimate
    ? estimate.name + " · " + estimate.items.length + " estimate items"
    : "Select the Excel estimate (.xls or .xlsx).";
  $("continue-upload").disabled = busy || !proposalFiles.length || !estimate;
  for (const input of document.querySelectorAll('input[name="measure"]')) input.disabled = busy;
}

function addProposals(files) {
  if (busy || !files.length) return;
  const next = [...proposalFiles, ...files];
  if (next.some((file) => !/\.(pdf|png|jpe?g)$/i.test(file.name))) {
    notice("Choose PDF, PNG, or JPG files for proposals. Use Choose estimate for Excel files.", true);
    return;
  }
  const maxFiles = account.max_proposals || 12;
  const maxMB = account.max_upload_mb || 15;
  if (next.length > maxFiles || next.reduce((total, file) => total + file.size, 0) > maxMB * 1024 ** 2) {
    notice("Choose up to " + maxFiles + " proposal files totaling " + maxMB + " MB or less.", true);
    return;
  }
  proposalFiles = next;
  renderUploads();
  notice("");
}

async function openEstimate(file) {
  if (!file || busy) return;
  busy = true;
  renderUploads();
  $("choose-file").disabled = true;
  notice("Reading the estimate.");
  try {
    estimate = await api("estimate", file, {raw: true, headers: {
      "X-Filename": encodeURIComponent(file.name), "Content-Type": "application/octet-stream",
    }});
    notice("");
  } catch (error) {
    notice(error.message, true);
  } finally {
    busy = false;
    updateSelection();
  }
}

function continueUpload() {
  if (!estimate || !proposalFiles.length || busy) return;
  measure = Number(document.querySelector('input[name="measure"]:checked').value);
  const form = new FormData();
  for (const file of proposalFiles) form.append("file", file);
  openDocument(form);
}

async function openDocument(file) {
  if (!file || busy) return;
  busy = true;
  updateSelection();
  notice(hosted ? "Opening your proposals…" : "Opening your document…");
  try {
    source = hosted ? await api("proposals", file, {raw: true, headers: {}})
      : await api("document", file, {raw: true, headers: {
      "X-Filename": encodeURIComponent(file.name), "Content-Type": "application/octet-stream",
    }});
    rows = [];
    exported = false;
    manual = false;
    selectedPages = source.pages === 1 ? new Set([1]) : new Set();
    $("file-detail").textContent = hosted
      ? `Measure ${measure} · ${source.files.length} ${source.files.length === 1 ? "proposal" : "proposals"} · ${estimate.name}`
      : source.name;
    $("range").value = "";
    $("page-selection-actions").hidden = source.pages === 1;
    $("processing").hidden = true;
    stage("pages");
    if (!hosted) makeThumbnails();
    setPage(1);
    setZoom(100);
    notice("");
  } catch (error) {
    notice(error.message, true);
  } finally {
    busy = false;
    updateSelection();
    $("file").value = "";
  }
}

function applyRange() {
  const value = $("range").value.trim();
  const picked = new Set();
  for (const section of value.split(",")) {
    const match = section.trim().match(/^(\d+)(?:\s*[-–—]\s*(\d+))?$/);
    const first = match && Number(match[1]);
    const last = match && Number(match[2] || match[1]);
    if (!match || first < 1 || last < first || last > source.pages) {
      notice(`Enter page numbers from 1 to ${source.pages}, separated by commas or a dash.`, true);
      return;
    }
    for (let number = first; number <= last; number++) picked.add(number);
  }
  selectedPages = picked;
  setPage(Math.min(...picked));
  updateSelection();
  notice("");
}

function selectAllPages() {
  if (!source || busy) return;
  selectedPages.clear();
  for (let number = 1; number <= source.pages; number++) selectedPages.add(number);
  $("range").value = "";
  updateSelection();
  notice("");
}

async function extract() {
  if (!account.enabled) {
    if (!hosted) await signIn();
    return;
  }
  if (!source || busy || (!hosted && !selectedPages.size)) return;
  busy = true;
  updateSelection();
  notice("");
  $("processing").hidden = false;
  $("progress-copy").textContent = hosted ? "Preparing your proposals…" : "Preparing selected pages…";
  $("progress").value = 0;
  $("progress").max = hosted ? source.pages : selectedPages.size;
  try {
    const request = hosted ? {id: source.id, estimate_id: estimate.id} : {id: source.id, pages: [...selectedPages]};
    let job = await api("extract", request);
    while (job.status === "running") {
      $("progress-copy").textContent = job.message;
      $("progress").value = job.done;
      await wait(700);
      job = await api("progress", {id: source.id});
    }
    if (job.status !== "done") {
      if (job.code === 401 || job.code === 403) await refreshAccount();
      if (job.code === 422) {
        // A refusal is reported explicitly. The reviewer can still transcribe the visible document.
        reviewRows([], true);
      }
      throw Error(job.message || "Extraction stopped before it finished. Try again.");
    }
    reviewRows(job.rows);
  } catch (error) {
    notice(error.message, true);
  } finally {
    busy = false;
    $("processing").hidden = true;
    updateSelection();
  }
}

function reviewRows(results, manualReview = false) {
  rows = results;
  manual = manualReview;
  exported = false;
  stage("review");
  if (hosted) {
    $("actual-heading").textContent = `Measure ${measure} quantity`;
    $("note-heading").textContent = `Note ${measure}`;
  }
  renderRows();
  setPage(rows[0]?.page || (hosted ? 1 : Math.min(...selectedPages)));
  $("add-row").focus({preventScroll: true});
}

function validQuantity(value) {
  if (typeof value !== "number" && (typeof value !== "string" || !value.trim())) return false;
  const number = Number(value);
  return Number.isFinite(number) && Math.abs(number) < 1e15;
}

function validFields(row) {
  const note = row.note || "";
  const blankActual = row.actual_qty == null || row.actual_qty === "";
  const blankContract = row.contract_qty == null || row.contract_qty === "";
  const validContract = validQuantity(row.contract_qty)
    || (hosted && (row.estimate_item !== "new" || blankContract));
  return row.item_name.trim() && row.item_name.length <= 32767
    && validContract && note.length <= 32767
    && (blankActual ? Boolean(note.trim()) : validQuantity(row.actual_qty));
}


function createEstimateMatch(row, index, updateRow) {
  const match = document.createElement("div");
  match.className = "estimate-match";
  const status = document.createElement("div");
  status.className = "review-issue";
  status.hidden = false;
  const label = document.createElement("label");
  const select = document.createElement("select");
  select.id = "estimate-match-" + index;
  label.htmlFor = select.id;
  label.textContent = "Estimate item";
  function addOption(parent, value, title) {
    const option = document.createElement("option");
    option.value = value;
    option.textContent = title;
    parent.append(option);
  }
  addOption(select, "", "Choose an estimate item");
  addOption(select, "new", "Add as new estimate item");
  const suggestions = new Set(row.suggestions || []);
  const suggested = document.createElement("optgroup");
  suggested.label = "Suggested matches";
  const remaining = document.createElement("optgroup");
  remaining.label = "Estimate items";
  for (const item of estimate.items) {
    const title = [item.title, item.group, item.cost_code].filter(Boolean).join(" · ");
    addOption(suggestions.has(item.id) ? suggested : remaining, item.id, title);
  }
  if (suggested.children.length) select.append(suggested);
  if (remaining.children.length) select.append(remaining);
  select.value = row.estimate_item ?? "";
  const details = document.createElement("details");
  const summary = document.createElement("summary");
  summary.textContent = "Edit estimate title";
  const title = document.createElement("input");
  title.type = "text";
  title.maxLength = 32767;
  title.setAttribute("aria-label", "Estimate title, row " + (index + 1));
  details.append(summary, title);
  function fillTitle() {
    const item = estimate.items[row.estimate_item];
    details.hidden = !item;
    title.value = row.estimate_title ?? item?.title ?? "";
  }
  fillTitle();
  title.addEventListener("input", () => {
    row.estimate_title = title.value;
    exported = false;
    updateRow();
  });
  select.addEventListener("change", () => {
    row.estimate_item = select.value === "new" ? "new" : select.value ? Number(select.value) : null;
    delete row.estimate_title;
    fillTitle();
    exported = false;
    updateRow();
  });
  match.append(status, label, select, details);
  return {match, status};
}

function repeatedTargets() {
  const targets = new Set();
  const repeated = new Set();
  for (const row of rows) {
    if (!Number.isInteger(row.estimate_item)) continue;
    if (targets.has(row.estimate_item)) repeated.add(row.estimate_item);
    targets.add(row.estimate_item);
  }
  return repeated;
}

function needsMatch(row, duplicates) {
  return hosted && (duplicates.has(row.estimate_item) ||
    (row.estimate_item !== "new" && !estimate.items[row.estimate_item]) ||
    (row.estimate_title !== undefined && !row.estimate_title.trim()));
}

function updateReview() {
  const duplicates = repeatedTargets();
  let pending = 0;
  for (const [index, row] of rows.entries()) {
    const unresolved = needsMatch(row, duplicates);
    const flagged = Boolean(row.review_issue) || !validFields(row) || unresolved;
    if (flagged) pending++;
    const view = rowViews[index];
    if (!view) continue;
    view.tr.classList.toggle("flagged", flagged);
    if (!hosted) continue;
    const item = estimate.items[row.estimate_item];
    view.status.hidden = !unresolved;
    view.status.textContent = duplicates.has(row.estimate_item) ? "Another proposal row uses this estimate item."
      : item && row.estimate_title !== undefined && !row.estimate_title.trim() ? "Enter an estimate title."
      : row.match_kind === "possible" ? "Possible match. Choose the correct estimate item."
      : "Item not found in the estimate. Choose a match or add it as new.";
    if (view.target !== row.estimate_item) {
      view.target = row.estimate_item;
      view.contract.disabled = Boolean(item);
      view.contract.value = item ? (item.contract_qty ?? "") : (row.contract_qty ?? "");
    }
  }
  $("row-summary").textContent = rows.length + (rows.length === 1 ? " row" : " rows")
    + (pending ? " · " + pending + " to review" : "");
  $("export").disabled = Boolean(pending) || (!hosted && !rows.length);
  $("export-hint").textContent = pending ? "Resolve the highlighted rows to download Excel."
    : hosted ? (rows.length ? "Download the estimate with the reviewed measurement." : "Download the estimate with no new measurement.")
    : rows.length ? "Export the reviewed rows to an Excel file." : "Add a marked item to export.";
  $("review-empty").hidden = Boolean(rows.length);
  $("empty-title").textContent = manual ? "Enter quantities or notes manually" : "No handwritten quantities or notes found";
  $("table-wrap").hidden = !rows.length;
}

function renderRows() {
  rowViews = [];
  const list = document.createDocumentFragment();
  rows.forEach((row, index) => {
    const tr = document.createElement("tr");
    const fields = ["item_name", "contract_qty", "actual_qty", "note"];
    const cells = fields.map(() => document.createElement("td"));
    const actions = document.createElement("td");
    actions.className = "row-actions";
    const issue = document.createElement("div");
    issue.className = "review-issue";
    const resolve = document.createElement("button");
    resolve.type = "button";
    resolve.className = "button button-small resolve";
    resolve.textContent = "Confirm row";
    function updateRow() {
      resolve.disabled = !validFields(row);
      issue.hidden = !row.review_issue;
      resolve.hidden = !row.review_issue;
      updateReview();
    }
    let contract;
    fields.forEach((field, column) => {
      const numeric = column === 1 || column === 2;
      const input = document.createElement(numeric ? "input" : "textarea");
      if (field === "contract_qty") contract = input;
      input.setAttribute("aria-label", `${["Item name", "Contract quantity", "Actual quantity", "Note"][column]}, row ${index + 1}`);
      input.value = row[field] ?? "";
      if (numeric) {
        input.type = "number";
        input.step = "any";
      } else {
        input.maxLength = 32767;
      }
      input.addEventListener("input", () => {
        row[field] = input.value;
        exported = false;
        updateRow();
      });
      cells[column].append(input);
    });
    const jump = document.createElement("button");
    jump.type = "button";
    jump.className = "quiet source-link";
    jump.textContent = hosted ? pageLabel(row.page) : source.pdf ? `View page ${row.page}` : "View source image";
    jump.addEventListener("click", () => {
      setPage(row.page);
      $("viewer").focus({preventScroll: true});
      if (window.innerWidth <= 780) $("viewer").scrollIntoView({block: "nearest"});
    });
    const label = document.createElement("strong");
    label.textContent = "Needs review";
    issue.append(label, document.createTextNode(row.review_issue || ""));
    resolve.addEventListener("click", () => {
      row.review_issue = "";
      updateRow();
      jump.focus({preventScroll: true});
    });
    cells[0].append(jump, issue, resolve);
    const view = hosted ? createEstimateMatch(row, index, updateRow) : {};
    if (view.match) cells[0].append(view.match);
    rowViews.push({...view, tr, contract});
    const remove = document.createElement("button");
    remove.className = "quiet remove";
    remove.type = "button";
    remove.textContent = "×";
    remove.setAttribute("aria-label", `Remove row ${index + 1}`);
    remove.addEventListener("click", () => {
      rows.splice(index, 1);
      exported = false;
      renderRows();
      $("add-row").focus({preventScroll: true});
    });
    actions.append(remove);
    tr.append(...cells, actions);
    list.append(tr);
    issue.hidden = !row.review_issue;
    resolve.hidden = !row.review_issue;
    resolve.disabled = !validFields(row);
  });
  $("rows").replaceChildren(list);
  updateReview();
}

async function download() {
  $("export").disabled = true;
  try {
    const reviewed = rows.map((row) => ({...row, contract_qty: validQuantity(row.contract_qty) ? Number(row.contract_qty) : null,
      actual_qty: validQuantity(row.actual_qty) ? Number(row.actual_qty) : null}));
    const request = {id: source.id, rows: reviewed};
    if (hosted) Object.assign(request, {estimate_id: estimate.id, measure});
    const blob = await api("export", request, {blob: true});
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = hosted ? estimate.name.replace(/\.[^.]+$/, "") + ` - Measure ${measure}.xlsx`
      : source.name.replace(/\.[^.]+$/, "") + " - Actual Quantities.xlsx";
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 3000);
    exported = true;
    notice("Excel download started. You can review more rows or start another file.");
  } catch (error) {
    notice(error.message, true);
  } finally {
    updateReview();
  }
}

$("choose-file").addEventListener("click", () => $("file").click());
$("file").addEventListener("change", (event) => {
  if (hosted) {
    addProposals(event.target.files);
    event.target.value = "";
  } else openDocument(event.target.files[0]);
});
if (hosted) {
  $("file").multiple = true;
  $("proposal-heading").textContent = "Drop your proposals here";
  $("new-file").textContent = "Start another batch";
  $("choose-estimate").addEventListener("click", () => $("estimate-file").click());
  $("estimate-file").addEventListener("change", (event) => {
    openEstimate(event.target.files[0]);
    event.target.value = "";
  });
  $("continue-upload").addEventListener("click", continueUpload);
  renderUploads();
}
const dropZone = $("dropzone");
for (const eventName of ["dragenter", "dragover"]) dropZone.addEventListener(eventName, (event) => {
  event.preventDefault();
  dropZone.classList.add("dragging");
});
for (const eventName of ["dragleave", "drop"]) dropZone.addEventListener(eventName, (event) => {
  event.preventDefault();
  dropZone.classList.remove("dragging");
});
dropZone.addEventListener("drop", (event) => {
  if (hosted) addProposals(event.dataTransfer.files);
  else openDocument(event.dataTransfer.files[0]);
});
$("clear-notice").addEventListener("click", () => notice(""));
$("account-toggle").addEventListener("click", () => setMenu($("accounts").hidden));
document.addEventListener("click", (event) => {
  if (!event.target.closest(".account-area")) setMenu(false);
});
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape" && !$("accounts").hidden) {
    setMenu(false);
    $("account-toggle").focus();
  }
});
$("connect").addEventListener("click", () => signIn());
$("welcome-connect").addEventListener("click", () => signIn());
$("disconnect").addEventListener("click", async () => {
  $("disconnect").disabled = true;
  try {
    account = await api("disconnect");
    displayAccount();
    notice(account.message);
  } catch (error) {
    notice(error.message, true);
  } finally {
    $("disconnect").disabled = false;
  }
});
$("quit").addEventListener("click", async () => {
  if (busy || (rows.length && !exported && !window.confirm("Quit without downloading the reviewed rows?"))) return;
  await api("quit");
  document.querySelector("main").replaceChildren();
  const closed = document.createElement("h1");
  closed.textContent = "Contract Quantities has closed";
  document.querySelector("main").append(closed);
  setMenu(false);
});
$("apply-range").addEventListener("click", applyRange);
$("select-all-pages").addEventListener("click", selectAllPages);
$("range").addEventListener("keydown", (event) => { if (event.key === "Enter") applyRange(); });
$("prev").addEventListener("click", () => setPage(page - 1));
$("next").addEventListener("click", () => setPage(page + 1));
$("page-number").addEventListener("change", () => {
  const target = Number($("page-number").value);
  if (Number.isInteger(target) && target >= 1 && target <= source.pages) setPage(target);
  else $("page-number").value = page;
});
$("zoom-in").addEventListener("click", () => setZoom(zoom + 25));
$("zoom-out").addEventListener("click", () => setZoom(zoom - 25));
$("zoom-reset").addEventListener("click", () => setZoom(100));
$("extract").addEventListener("click", extract);
$("back").addEventListener("click", () => {
  if (rows.length && !exported && !window.confirm("Change the selected pages and discard these reviewed rows?")) return;
  rows = [];
  stage("pages");
  updateSelection();
});
$("new-file").addEventListener("click", async () => {
  if (rows.length && !exported && !window.confirm("Start another file without downloading these rows?")) return;
  try {
    await api("reset");
    source = null;
    estimate = null;
    proposalFiles = [];
    rows = [];
    rowViews = [];
    selectedPages.clear();
    $("page-image").removeAttribute("src");
    $("thumb-grid").replaceChildren();
    $("rows").replaceChildren();
    stage("upload");
    updateSelection();
    notice("");
    $("choose-file").focus();
  } catch (error) {
    notice(error.message, true);
  }
});
$("add-row").addEventListener("click", () => {
  const position = rows.findIndex((row) => row.page > page);
  const index = position === -1 ? rows.length : position;
  rows.splice(index, 0, {item_name: "", contract_qty: null, actual_qty: null, note: "", review_issue: "", page});
  exported = false;
  renderRows();
  $("rows").children[index].querySelector("textarea").focus();
});
$("export").addEventListener("click", download);
$("page-image").addEventListener("error", () => {
  if (source) notice("This preview couldn't load. Select the page again or try another copy of the file.", true);
});
if (!hosted) $("upload-formats").textContent = "PDF, PNG or JPG up to 50 MB";
refreshAccount(true).catch((error) => notice(error.message, true));
