// Execute the production event handlers with controlled fetch and JSON timing.
const assert = require("node:assert/strict");

class Element {
  dataset = {};
  events = {};
  children = [];
  classes = new Set();
  classList = {
    add: name => this.classes.add(name),
    remove: name => this.classes.delete(name),
  };
  addEventListener(name, handler) { this.events[name] = handler; }
  setAttribute(key, value) { this[key] = value; }
  replaceChildren(...children) { this.children = children; }
  appendChild(child) { this.children.push(child); }
  showModal() { this.open = true; }
  close() { this.open = false; }
}

const elements = new Map();
function el(id) {
  if (!elements.has(id)) elements.set(id, new Element());
  return elements.get(id);
}
global.document = {
  querySelector: () => null,
  querySelectorAll: selector => selector === ".delete-doc-btn" ? [el("delete")] : selector === ".inspect" ? [el("inspect")] : [],
  createElement: () => new Element(),
  createDocumentFragment: () => new Element(),
  getElementById: id => ["settings-form", "empty-state"].includes(id) ? null : el(id),
};
global.window = {
  location: {href: "http://localhost/", assign(path) { this.redirect = path; }},
  history: {replaceState(a, b, url) { window.location.href = url.href; }},
};
const requests = [];
global.fetch = (url, options) => new Promise(resolve => {
  requests.push({url, options, body: options?.body && JSON.parse(options.body), resolve});
});

require("../app/static/js/app.js");

const scope = el("doc-scope-select");
const input = el("question-input");
const preview = el("preview-ai-btn");
const dialog = el("preview-dialog");
const confirmBtn = el("preview-confirm-btn");
const cancel = el("preview-cancel-btn");
const bar = el("pending-action-bar");
const messages = el("messages-container");
function select(id) {
  scope.value = String(id);
  scope.events.change();
}
function search() {
  input.value = "dock";
  return el("question-form").events.submit({preventDefault() {}});
}
function next(url) {
  const req = requests.shift();
  assert.equal(req.url, url);
  return req;
}
function reply(req, data) {
  req.resolve({ok: true, json: async () => data});
}
const result = {conversation: {id: 7}, sources: [{chunk_id: 11, chunk_index: 0}]};
const payload = {preview: {preview_id: "p1", excerpts: result.sources}};

async function run() {
  select(1);
  const stale = search();
  const a = next("/api/search");
  assert.equal(a.body.document_id, 1);
  select(2);
  reply(a, result);
  await stale;
  assert.equal(messages.children.length, 0);
  assert.equal(input.value, "dock");
  assert.equal(el("send-btn").disabled, false);
  assert.ok(bar.classes.has("hidden") && preview.disabled);
  await preview.events.click();
  assert.equal(requests.length, 0);

  const valid = search();
  const b = next("/api/search");
  assert.equal(b.body.document_id, 2);
  reply(b, result);
  await valid;
  assert.equal(messages.children.length, 2);
  assert.equal(el("conv-list").children[0].children[0].href, "http://localhost/?conversation_id=7");
  assert.equal(el("chat-count").textContent, "1");
  assert.equal(preview.disabled, false);

  // Invalidate after headers arrive, while response.json() is pending.
  const delayed = preview.events.click();
  const pending = next("/api/inference/preview");
  let finish;
  pending.resolve({ok: true, json: () => new Promise(resolve => { finish = resolve; })});
  await new Promise(resolve => setImmediate(resolve));
  select(3);
  assert.ok(pending.options.signal.aborted);
  finish(payload);
  await delayed;
  assert.ok(!dialog.open);
  assert.ok(!confirmBtn.dataset.previewId);

  const fresh = search();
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
  dialog.events.cancel({preventDefault() { prevented = true; }});
  assert.ok(prevented && dialog.open);

  select(4);
  assert.ok(!dialog.open && !confirmBtn.dataset.previewId);
  const newer = search();
  reply(next("/api/search"), {...result, sources: []});
  await newer;
  const count = messages.children.length;
  reply(generation, {content: "late answer"});
  await generating;
  assert.equal(messages.children.length, count);
  assert.ok(!bar.classes.has("hidden") && preview.disabled);
  await preview.events.click();
  assert.equal(requests.length, 0);

  let notice;
  global.confirm = text => { notice = text; return false; };
  await el("delete").events.click();
  assert.match(notice, /saved conversation excerpts and generated answers.*may remain/);

  const inspect = el("inspect");
  inspect.dataset.id = 1;
  inspect.events.click();
  const oldFile = next("/api/documents/1?page=1");
  el("inspection").close();
  inspect.dataset.id = 2;
  inspect.events.click();
  const currentFile = next("/api/documents/2?page=1");
  reply(currentFile, {document: {title: "current"}, text: "new", has_more: true});
  await new Promise(resolve => setImmediate(resolve));
  reply(oldFile, {document: {title: "old"}, text: "stale"});
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(el("file-text").textContent, "new");
  assert.equal(el("file-next").disabled, false);
  await el("purge").events.click();
  assert.match(notice, /linked source cards/);
  assert.equal(requests.length, 0);
  el("inspection").close();

  const older = el("older");
  older.dataset.before = "11";
  let inserted;
  older.parentElement = {
    nextElementSibling: {getBoundingClientRect: () => ({top: inserted ? 175 : 25})},
    after(fragment) { inserted = fragment.children; },
  };
  older.nextElementSibling = {};
  messages.scrollTop = 25;
  const loading = older.events.click();
  await older.events.click();
  reply(next("/api/conversations/7?before=11"), {
    messages: [{id: 9, content: "earlier"}, {id: 10, content: "later"}],
    omitted_messages: 8,
  });
  await loading;
  assert.deepEqual(inserted.map(article => article.children[1].textContent), ["earlier", "later"]);
  assert.equal(messages.scrollTop, 175);
  assert.equal(older.dataset.before, 9);
  assert.equal(requests.length, 0);

  const expired = search();
  next("/api/search").resolve({status: 401, ok: false, json: async () => ({error: "Expired"})});
  await expired;
  assert.equal(window.location.redirect, "/login");
  assert.equal(el("send-btn").disabled, false);
}
// A pending Promise alone does not keep Node alive.
process.exitCode = 1;
run().then(() => { process.exitCode = 0; }, error => console.error(error));
