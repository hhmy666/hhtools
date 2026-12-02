const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const source = fs.readFileSync(path.join(__dirname, "../../frontend/assets/app.js"), "utf8");
const startup = source.slice(source.indexOf("async function initialize("),
  source.indexOf("\nfunction updateSelectedFiles("));

function page({request, jobId = "", loadJob = async () => {}}) {
  const statuses = [];
  const notices = [];
  const removed = [];
  const state = {currentJobId: jobId};
  const context = {
    state, loadJob, AbortController,
    window: {setTimeout: callback => { queueMicrotask(callback); }, clearTimeout() {}},
    asObject: value => value, asText: value => value,
    apiRequest: request,
    setServiceStatus: status => statuses.push(status),
    showToast: message => notices.push(message),
    renderHistory() {}, loadSettings: async () => {},
    safeStorage: {remove: key => removed.push(key)}
  };
  vm.runInNewContext(startup, context);
  return {initialize: context.initialize, statuses, notices, removed, state};
}

const ready = {status: {ready: true}, csrf_token: "test"};

test("first open retries a brief failure and needs no previous task", async () => {
  let requests = 0;
  let taskReads = 0;
  const screen = page({request: async () => {
    if (++requests === 1) throw new TypeError("fetch failed");
    return ready;
  }, loadJob: async () => { taskReads++; }});
  await screen.initialize();
  assert.equal(requests, 2);
  assert.equal(taskReads, 0);
  assert.deepEqual(screen.statuses, ["is-online"]);
  assert.deepEqual(screen.notices, []);
});

test("a missing remembered task clears the pointer while the tool stays connected", async () => {
  const screen = page({request: async () => ready, jobId: "old-job", loadJob: async () => {
    throw Object.assign(new Error("task not found"), {status: 404});
  }});
  await screen.initialize();
  assert.deepEqual(screen.statuses, ["is-online"]);
  assert.deepEqual(screen.removed, ["tower-reducer-current-job"]);
  assert.equal(screen.state.currentJobId, "");
});

test("a persistent startup failure still shows offline after bounded retries", async () => {
  let requests = 0;
  const screen = page({request: async () => {
    requests++;
    throw new TypeError("fetch failed");
  }});
  await screen.initialize();
  assert.equal(requests, 3);
  assert.deepEqual(screen.statuses, ["is-offline"]);
});

test("a stalled bootstrap request is aborted before retrying", async () => {
  let requests = 0;
  const screen = page({request: async (_path, {signal}) => {
    if (++requests > 1) return ready;
    return new Promise((resolve, reject) => {
      signal.addEventListener("abort", () => reject(new Error("timed out")));
    });
  }});
  await screen.initialize();
  assert.equal(requests, 2);
  assert.deepEqual(screen.statuses, ["is-online"]);
});
