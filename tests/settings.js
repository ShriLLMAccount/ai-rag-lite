// Run real Settings handlers with an in-memory API. No browser or sockets.
const assert = require("node:assert/strict");
const elements = {};
function getElementById(id) {
  return elements[id] ||= {addEventListener(type, handler) { this[type] = handler; }};
}
global.document = {querySelector: () => null, getElementById};
const calls = [];
global.fetch = async (url, options) => {
  assert.equal(url, "/api/inference/diagnostic");
  const body = JSON.parse(options.body);
  calls.push(body);
  return {ok: true, json: async () => body.prepare
    ? {preview_id: "check", external: true, model: "synthetic", prompt: "Reply with OK."}
    : {message: "External provider responded."}};
};
require("../app/static/js/app.js");
async function run() {
  assert.equal(calls.length, 0);
  getElementById("provider-select").value = "gemini";
  const button = getElementById("diagnostic");
  global.confirm = message => {
    assert.match(message, /External request.*quota/);
    assert.match(message, /Reply with OK/);
    return false;
  };
  await button.click();
  assert.deepEqual(calls, [{provider: "gemini", prepare: true}]);
  global.confirm = () => true;
  await button.click();
  assert.deepEqual(calls[2], {provider: "gemini", confirmed: true, preview_id: "check"});
  assert.match(getElementById("diagnostic-status").textContent, /responded/);
  getElementById("settings-form").input();
  assert.ok(button.disabled);
}
process.exitCode = 1;
run().then(() => { process.exitCode = 0; }, error => console.error(error));
