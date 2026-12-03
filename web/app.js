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
      $("upload-formats").textContent = `PDF, PNG or JPG · Up to ${account.max_upload_mb} MB and ${account.max_pages} pages`;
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

function setPage(number) {
  if (!source || !Number.isInteger(number) || number < 1 || number > source.pages) return;
  page = number;
  $("page-label").textContent = source.pdf ? `Page ${page} of ${source.pages}` : "Original image";
  $("page-image").src = `/page/${source.id}/${page}/preview`;
  $("page-image").alt = source.pdf ? `Source proposal, page ${page}` : "Source proposal image";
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
  $("extract").disabled = !source || !count || busy || (hosted && !account.enabled);
  $("extract").textContent = hosted || account.enabled ? "Extract quantities" : "Connect ChatGPT to extract";
  if (hosted) {
    $("selection-heading").textContent = "Extract quantities and notes";
    $("selection-help").textContent = count > 1
      ? `We'll scan all ${count} pages for handwritten quantities and notes.`
      : "We'll scan the uploaded document for handwritten quantities and notes.";
    $("send-info").textContent = account.enabled
      ? "Extraction sends the document pages to Google Gemini."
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

async function openDocument(file) {
  if (!file || busy) return;
  busy = true;
  updateSelection();
  notice("Opening your document…");
  try {
    source = await api("document", file, {raw: true, headers: {
      "X-Filename": encodeURIComponent(file.name), "Content-Type": "application/octet-stream",
    }});
    rows = [];
    exported = false;
    manual = false;
    selectedPages = source.pages === 1 ? new Set([1]) : new Set();
    $("file-detail").textContent = source.name;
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
  $("progress-copy").textContent = hosted ? "Preparing your document…" : "Preparing selected pages…";
  $("progress").value = 0;
  $("progress").max = hosted ? source.pages : selectedPages.size;
  try {
    const request = hosted ? {id: source.id} : {id: source.id, pages: [...selectedPages]};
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
  return row.item_name.trim() && row.item_name.length <= 32767
    && validQuantity(row.contract_qty) && note.length <= 32767
    && (blankActual ? Boolean(note.trim()) : validQuantity(row.actual_qty));
}

function updateReview() {
  let pending = 0;
  for (const row of rows) if (row.review_issue || !validFields(row)) pending++;
  $("row-summary").textContent = `${rows.length} ${rows.length === 1 ? "row" : "rows"}`
    + (pending ? ` · ${pending} to review` : "");
  $("export").disabled = !rows.length || Boolean(pending);
  $("export-hint").textContent = !rows.length ? "Add a marked item to export."
    : pending ? "Resolve the highlighted rows to download Excel." : "Export the reviewed rows to an Excel file.";
  $("review-empty").hidden = Boolean(rows.length);
  $("empty-title").textContent = manual ? "Enter quantities or notes manually" : "No handwritten quantities or notes found";
  $("table-wrap").hidden = !rows.length;
}

function renderRows() {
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
      tr.classList.toggle("flagged", Boolean(row.review_issue) || !validFields(row));
      issue.hidden = !row.review_issue;
      resolve.hidden = !row.review_issue;
      updateReview();
    }
    fields.forEach((field, column) => {
      const numeric = column === 1 || column === 2;
      const input = document.createElement(numeric ? "input" : "textarea");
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
    jump.textContent = source.pdf ? `View page ${row.page}` : "View source image";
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
    updateRow();
  });
  $("rows").replaceChildren(list);
  updateReview();
}

async function download() {
  $("export").disabled = true;
  try {
    const reviewed = rows.map((row) => ({...row, contract_qty: Number(row.contract_qty),
      actual_qty: validQuantity(row.actual_qty) ? Number(row.actual_qty) : null}));
    const blob = await api("export", {id: source.id, rows: reviewed}, {blob: true});
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = source.name.replace(/\.[^.]+$/, "") + " - Actual Quantities.xlsx";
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
$("file").addEventListener("change", (event) => openDocument(event.target.files[0]));
const dropZone = $("dropzone");
for (const eventName of ["dragenter", "dragover"]) dropZone.addEventListener(eventName, (event) => {
  event.preventDefault();
  dropZone.classList.add("dragging");
});
for (const eventName of ["dragleave", "drop"]) dropZone.addEventListener(eventName, (event) => {
  event.preventDefault();
  dropZone.classList.remove("dragging");
});
dropZone.addEventListener("drop", (event) => openDocument(event.dataTransfer.files[0]));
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
    rows = [];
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
