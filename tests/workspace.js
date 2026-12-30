// Execute the production event handlers with controlled fetch and JSON timing.
// Covers Batch 8 hierarchical multi-document scope selector, virtual folders,
// stale async responses, preview invalidation, and management independence.
const assert = require("node:assert/strict");

class Element {
  constructor(tag = "div") {
    this.tagName = tag.toUpperCase();
    this.value = "";
    this.checked = false;
    this.dataset = {};
    this.events = {};
    this.children = [];
    this.style = {};
    this.classes = new Set();
    this.classList = {
      add: name => this.classes.add(name),
      remove: name => this.classes.delete(name),
      contains: name => this.classes.has(name),
      toggle: (name, force) => {
        if (force === undefined) {
          if (this.classes.has(name)) this.classes.delete(name);
          else this.classes.add(name);
        } else if (force) this.classes.add(name);
        else this.classes.delete(name);
      },
    };
  }
  get className() { return Array.from(this.classes).join(" "); }
  set className(val) {
    this.classes = new Set(String(val || "").split(/\s+/).filter(Boolean));
  }
  addEventListener(name, handler) { this.events[name] = handler; }
  setAttribute(key, value) { this[key] = value; }
  replaceChildren(...children) { this.children = children; }
  appendChild(child) { this.children.push(child); }
  showModal() { this.open = true; }
  close() { this.open = false; }
  focus() { this.focused = true; }
}

const elements = new Map();
function el(id) {
  if (!elements.has(id)) elements.set(id, new Element());
  return elements.get(id);
}

// Configure initial scope picker & doc management checkbox fixtures
const picker = el("scope-picker");
picker.dataset.scopeMode = "all";
picker.dataset.scopeIds = "null";
picker.dataset.totalDocs = "3";
picker.dataset.lastQScopeHash = "";

const popover = el("scope-popover");
popover.classList.add("hidden");

const manageCb = el("manage-cb-1");
manageCb.dataset.docId = "1";
manageCb.checked = false;

global.document = {
  querySelector: () => null,
  querySelectorAll: selector => {
    if (selector === ".delete-doc-btn") return [el("delete")];
    if (selector === ".inspect") return [el("inspect")];
    if (selector === ".doc-manage-cb") return [manageCb];
    return [];
  },
  createElement: tag => new Element(tag),
  createDocumentFragment: () => new Element("fragment"),
  getElementById: id => ["settings-form", "empty-state"].includes(id) ? null : el(id),
};
global.window = {
  location: { href: "http://localhost/", assign(path) { this.redirect = path; } },
  history: { replaceState(a, b, url) { window.location.href = url.href; } },
};

const requests = [];
global.fetch = (url, options) => new Promise(resolve => {
  requests.push({
    url,
    options,
    body: options?.body && typeof options.body === "string" ? JSON.parse(options.body) : options?.body,
    resolve,
  });
});

require("../app/static/js/app.js");

const input = el("question-input");
const sendBtn = el("send-btn");
const preview = el("preview-ai-btn");
const dialog = el("preview-dialog");
const confirmBtn = el("preview-confirm-btn");
const cancel = el("preview-cancel-btn");
const bar = el("pending-action-bar");
const messages = el("messages-container");
const followUp = el("follow-up");

const toggleBtn = el("scope-toggle-btn");
const scopeSearch = el("scope-search");
const scopeTree = el("scope-tree");
const scopeSelectAll = el("scope-select-all-btn");
const scopeClearAll = el("scope-clear-all-btn");
const scopeAllMode = el("scope-all-mode-btn");
const scopeApply = el("scope-apply-btn");
const scopeCancel = el("scope-cancel-btn");
const scopeCounter = el("scope-counter");

function next(url) {
  const req = requests.shift();
  assert.ok(req, `Expected request to ${url}, queue empty`);
  assert.equal(req.url, url);
  return req;
}
function reply(req, data, status = 200) {
  req.resolve({ ok: status >= 200 && status < 300, status, json: async () => data });
}

function findCheckboxes(node, out = []) {
  if (!node) return out;
  if (node.tagName === "INPUT" && node.type === "checkbox") out.push(node);
  for (const child of node.children || []) findCheckboxes(child, out);
  return out;
}
function findById(node, id) {
  if (!node) return null;
  if (node.id === id) return node;
  for (const child of node.children || []) {
    const found = findById(child, id);
    if (found) return found;
  }
  return null;
}

function search(q = "dock") {
  input.value = q;
  return el("question-form").events.submit({ preventDefault() {} });
}

async function applyDocs(ids) {
  await toggleBtn.events.click();
  if (ids === "all") {
    scopeAllMode.events.click();
  } else {
    scopeClearAll.events.click();
    for (const id of ids) {
      const cb = findById(scopeTree, `scope-doc-${id}`);
      if (!cb) {
        // Expand parent folders if needed
        for (const toggle of scopeTree.children.flatMap(r => r.children).filter(c => c.classes?.has("folder-toggle"))) {
          toggle.events.click();
        }
      }
      const target = findById(scopeTree, `scope-doc-${id}`);
      assert.ok(target, `Checkbox scope-doc-${id} should exist`);
      target.checked = true;
      target.events.change();
    }
  }
  await scopeApply.events.click();
}

const sampleFolders = {
  folders: [
    { id: 10, name: "Parent", parent_id: null, direct_document_count: 1, total_document_count: 2, child_folder_count: 1 },
    { id: 11, name: "Child", parent_id: 10, direct_document_count: 1, total_document_count: 1, child_folder_count: 0 },
  ],
  total_documents: 3,
  unfiled_count: 1,
};
const sampleDocs = {
  documents: [
    { id: 1, title: "Alpha", folder_id: 10 },
    { id: 2, title: "Beta", folder_id: 11 },
    { id: 3, title: "Gamma", folder_id: null },
  ],
  total: 3,
};

const result = {
  conversation: { id: 7, title: "Scoped" },
  scope_hash: "sel:hash1",
  sources: [{ chunk_id: 11, chunk_index: 0, document_id: 1, document_title: "Alpha", excerpt: "dock" }],
};
const payload = {
  preview: {
    preview_id: "p1",
    selected_document_count: 1,
    contributing_document_count: 1,
    excerpts: result.sources,
  },
};

async function run() {
  // Initial folder load on workspace startup
  reply(next("/api/folders"), sampleFolders);
  await new Promise(resolve => setImmediate(resolve));

  // Follow-up checkbox starts disabled without last question scope hash
  assert.equal(followUp.disabled, true);

  // Open scope popover (loads folders + all-ids once)
  const openPromise = toggleBtn.events.click();
  reply(next("/api/folders"), sampleFolders);
  reply(next("/api/documents/all-ids"), sampleDocs);
  await openPromise;
  assert.ok(!popover.classes.has("hidden"));

  // Expand Parent folder -> does NOT alter selection
  const parentCbBefore = findById(scopeTree, "scope-folder-10");
  assert.equal(parentCbBefore.checked, true);
  assert.equal(parentCbBefore.indeterminate, false);

  // Switch to Clear all -> empty selection state
  scopeClearAll.events.click();
  assert.equal(findById(scopeTree, "scope-folder-10").checked, false);
  assert.equal(scopeCounter.textContent, "0 of 3 documents selected");

  // Apply empty selection disables Search
  await scopeApply.events.click();
  assert.equal(toggleBtn.textContent, "0 documents selected");
  assert.equal(sendBtn.disabled, true);
  await search("blocked");
  assert.equal(requests.length, 0);

  // Reopen, select Parent folder -> recursively selects docs 1 & 2 (not 3)
  await toggleBtn.events.click();
  const parentCb = findById(scopeTree, "scope-folder-10");
  parentCb.checked = true;
  parentCb.events.change();
  assert.equal(scopeCounter.textContent, "2 of 3 documents selected");

  // Expand Parent & Child, deselect Beta (#2) -> Parent becomes indeterminate!
  const expandParent = scopeTree.children[0].children.find(c => c.classes?.has("folder-toggle"));
  expandParent.events.click();
  const childFolderCb = findById(scopeTree, "scope-folder-11");
  assert.equal(childFolderCb.checked, true);
  const expandChild = scopeTree.children[1].children.find(c => c.classes?.has("folder-toggle"));
  expandChild.events.click();
  const betaCb = findById(scopeTree, "scope-doc-2");
  betaCb.checked = false;
  betaCb.events.change();
  assert.equal(findById(scopeTree, "scope-folder-10").indeterminate, true);
  assert.equal(scopeCounter.textContent, "1 of 3 documents selected");

  // Filtering hides non-matching items but preserves hidden selection (#1 Alpha)
  scopeSearch.value = "Gamma";
  scopeSearch.events.input();
  assert.equal(scopeCounter.textContent, "1 of 3 documents selected");
  scopeSearch.value = "";
  scopeSearch.events.input();

  // Cancel discards draft and restores previous applied (empty) selection
  scopeCancel.events.click();
  assert.equal(toggleBtn.textContent, "0 documents selected");

  // Document management selection is independent of retrieval scope
  manageCb.checked = true;
  manageCb.events.change();
  assert.equal(el("bulk-move-count").textContent, "1 selected");
  assert.equal(toggleBtn.textContent, "0 documents selected");

  // Select doc #1 and apply -> stale async search test
  await applyDocs([1]);
  assert.equal(toggleBtn.textContent, "1 of 3 documents");
  assert.equal(sendBtn.disabled, false);

  const stale = search("dock");
  const a = next("/api/search");
  assert.equal(a.body.scope_mode, "selected");
  assert.deepEqual(a.body.document_ids, [1]);

  // Change scope to doc #2 while search A is in flight
  await applyDocs([2]);
  reply(a, result);
  await stale;
  assert.equal(messages.children.length, 0);
  assert.equal(input.value, "dock");
  assert.ok(bar.classes.has("hidden") && preview.disabled);
  await preview.events.click();
  assert.equal(requests.length, 0);

  // Valid search under doc #2
  const valid = search("dock");
  const b = next("/api/search");
  assert.deepEqual(b.body.document_ids, [2]);
  reply(b, result);
  await valid;
  assert.equal(messages.children.length, 2);
  assert.equal(el("conv-list").children[0].children[0].href, "http://localhost/?conversation_id=7");
  assert.equal(el("chat-count").textContent, "1");
  assert.equal(preview.disabled, false);
  // Follow-up becomes eligible under identical scope
  assert.equal(followUp.disabled, false);

  // Invalidate preview after headers arrive, while response.json() is pending
  const delayed = preview.events.click();
  const pending = next("/api/inference/preview");
  let finish;
  pending.resolve({ ok: true, json: () => new Promise(resolve => { finish = resolve; }) });
  await new Promise(resolve => setImmediate(resolve));
  const applyPromise = applyDocs([3]);
  await new Promise(resolve => setImmediate(resolve));
  reply(next("/api/conversations/7/scope"), { scope_mode: "selected", document_ids: [3] });
  await applyPromise;
  assert.ok(pending.options.signal.aborted);
  // Follow-up MUST become disabled after changing scope!
  assert.equal(followUp.disabled, true);
  assert.equal(followUp.checked, false);
  finish(payload);
  await delayed;
  assert.ok(!dialog.open);
  assert.ok(!confirmBtn.dataset.previewId);

  // Scope change during in-flight inference discards late answer
  const fresh = search("dock");
  reply(next("/api/search"), result);
  await fresh;
  const showing = preview.events.click();
  reply(next("/api/inference/preview"), payload);
  await showing;
  assert.ok(dialog.open);
  const generating = confirmBtn.events.click();
  const generation = next("/api/inference/confirm");
  assert.equal(generation.body.preview_id, "p1");
  assert.ok(cancel.disabled);
  let prevented = false;
  dialog.events.cancel({ preventDefault() { prevented = true; } });
  assert.ok(prevented && dialog.open);

  const changeDuringInf = applyDocs("all");
  await new Promise(resolve => setImmediate(resolve));
  reply(next("/api/conversations/7/scope"), { scope_mode: "all", document_ids: null });
  await changeDuringInf;
  assert.ok(!dialog.open && !confirmBtn.dataset.previewId);
  assert.equal(toggleBtn.textContent, "All documents");

  const newer = search("dock");
  reply(next("/api/search"), { ...result, sources: [] });
  await newer;
  const count = messages.children.length;
  reply(generation, { content: "late answer" });
  await generating;
  assert.equal(messages.children.length, count);
  assert.ok(!bar.classes.has("hidden") && preview.disabled);

  // A pending scope write must block a second write and keyboard submission.
  const saving = applyDocs([3]);
  await new Promise(resolve => setImmediate(resolve));
  const scopeWrite = next("/api/conversations/7/scope");
  assert.ok(toggleBtn.disabled && sendBtn.disabled);
  await scopeApply.events.click();
  await search("blocked during save");
  assert.equal(requests.length, 0);
  reply(scopeWrite, { error: "Save failed" }, 503);
  await saving;
  assert.equal(toggleBtn.textContent, "All documents");
  assert.ok(!toggleBtn.disabled && !sendBtn.disabled);
  assert.equal(el("global-error").textContent, "Save failed");

  // Deletion warning check
  let notice;
  global.confirm = text => { notice = text; return false; };
  await el("delete").events.click();
  assert.match(notice, /saved conversation excerpts and generated answers.*may remain/);

  // Document inspection out-of-order responses
  const inspect = el("inspect");
  inspect.dataset.id = 1;
  inspect.events.click();
  const oldFile = next("/api/documents/1?page=1");
  el("inspection").close();
  inspect.dataset.id = 2;
  inspect.events.click();
  const currentFile = next("/api/documents/2?page=1");
  reply(currentFile, { document: { title: "current" }, text: "new", has_more: true });
  await new Promise(resolve => setImmediate(resolve));
  reply(oldFile, { document: { title: "old" }, text: "stale" });
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(el("file-text").textContent, "new");
  assert.equal(el("file-next").disabled, false);

  // Purge warning check
  await el("purge").events.click();
  assert.match(notice, /linked source cards/);
  el("inspection").close();

  // Expired session redirects to /login
  const expired = search("dock");
  reply(next("/api/search"), { error: "Expired" }, 401);
  await expired;
  assert.equal(window.location.redirect, "/login");
  assert.equal(sendBtn.disabled, false);

  // Reload a restricted conversation whose only selected document was deleted.
  elements.clear();
  Object.assign(el("scope-picker").dataset, {
    scopeMode: "selected", scopeIds: "[]", missingCount: "1", totalDocs: "3",
  });
  el("scope-popover").classList.add("hidden");
  delete require.cache[require.resolve("../app/static/js/app.js")];
  require("../app/static/js/app.js");
  reply(next("/api/folders"), sampleFolders);
  assert.ok(el("send-btn").disabled && el("preview-ai-btn").disabled);
  assert.equal(el("scope-toggle-btn").textContent, "0 documents selected (1 missing)");
  const reopen = el("scope-toggle-btn").events.click();
  reply(next("/api/folders"), sampleFolders);
  reply(next("/api/documents/all-ids"), sampleDocs);
  await reopen;
  assert.ok(!el("scope-popover").classList.contains("hidden"));
  assert.equal(typeof el("question-form").events.submit, "function");
}

process.exitCode = 1;
run().then(() => { process.exitCode = 0; }, error => console.error(error));
