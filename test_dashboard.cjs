// Run with node --test test_dashboard.cjs. No browser packages required.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

class Element {
  constructor() {
    this.children = [];
    this.textContent = '';
    this.value = '';
    this.hidden = false;
    this.events = {};
    this.classList = { add() {}, remove() {}, toggle() {} };
  }
  set innerHTML(value) { this.children = []; this.textContent = value; }
  appendChild(child) { this.children.push(child); return child; }
  append(...children) { this.children.push(...children); }
  get lastElementChild() { return this.children.at(-1); }
  focus() {}
  addEventListener(event, callback) { this.events[event] = callback; }
  setAttribute(name, value) { this[name] = value; }
  removeAttribute(name) { delete this[name]; }
}

const catalog = [
  { name: 'Base', ollama_name: 'qwen2.5:7b', installed: true },
  { name: 'Coder', ollama_name: 'qwen2.5-coder:7b', installed: true },
  { name: 'No mapping', installed: true },
];
const installed = [{ name: 'qwen2.5:7b', size: 4000000000, details: { quantization_level: 'Q4_K_M' } }];
const jsonResponse = (payload) => ({ ok: true, json: async () => payload });

function streamResponse(chunks) {
  let index = 0;
  return { ok: true, body: { getReader: () => ({
    read: async () => index < chunks.length
      ? { value: new TextEncoder().encode(chunks[index++]), done: false }
      : { done: true },
    cancel: async () => {}, releaseLock() {},
  }) } };
}

async function dashboard(pullResponse, connected = true) {
  const elements = new Map();
  const calls = [];
  const context = vm.createContext({
    console, TextDecoder, TextEncoder,
    document: {
      getElementById(id) {
        if (!elements.has(id)) elements.set(id, new Element());
        return elements.get(id);
      },
      createElement: () => new Element(),
    },
    fetch: async (path, options) => {
      calls.push({ path, options });
      if (path === '/api/ollama/pull') return pullResponse;
      if (path === '/api/ollama/status') return jsonResponse({ connected, models: connected ? installed : [] });
      if (path === '/api/v1/system') return jsonResponse({ system: { cpu_name: 'Fixture CPU' } });
      if (path.startsWith('/api/v1/models')) return jsonResponse({ models: catalog });
      throw new Error(`Unexpected request: ${path}`);
    },
  });
  const html = fs.readFileSync('index.html', 'utf8');
  vm.runInContext(html.match(/<script>([\s\S]*?)<\/script>/)[1], context);
  await new Promise(setImmediate);
  return { context, elements, calls, run: (script) => vm.runInContext(script, context) };
}

const textOf = (element) => [element.textContent, ...element.children.map(textOf)].join(' ');

test('column help explains TPS without changing sort and can be dismissed', async () => {
  const app = await dashboard();
  const header = app.elements.get('headerRow').children[5];
  const help = header.children.find((child) => child.className === 'column-help-button');
  assert.ok(help, 'TPS heading needs a help button');
  let stopped = false;
  help.events.click({ stopPropagation() { stopped = true; } });
  assert.equal(stopped, true);
  assert.equal(app.run('sortKey'), 'score');
  assert.equal(app.elements.get('columnHelp').hidden, false);
  assert.match(app.elements.get('columnHelpText').textContent, /tokens per second/i);
  assert.match(app.elements.get('columnHelpText').textContent, /estimate/i);
  app.elements.get('closeColumnHelp').events.click();
  assert.equal(app.elements.get('columnHelp').hidden, true);
  header.events.click();
  assert.equal(app.run('sortKey'), 'estimated_tps');
});

test('Ollama installation matches exact tags and does not confuse base with coder', async () => {
  const app = await dashboard();
  assert.equal(app.run('isOllamaInstalled(allModels[0])'), true);
  assert.equal(app.run('isOllamaInstalled(allModels[1])'), false);
  assert.equal(app.run('isOllamaInstalled(allModels[2])'), false);
  assert.equal(app.run('normalizeOllamaTag("gemma")'), 'gemma:latest');
});

test('installed Ollama filter excludes models installed in other runtimes', async () => {
  const app = await dashboard();
  app.elements.get('ollamaFilter').value = 'installed';
  app.run('renderTable()');
  const rows = app.elements.get('modelsBody').children;
  assert.equal(rows.length, 1);
  assert.match(textOf(rows[0]), /Base/);
});

test('unmapped catalog models have no download action', async () => {
  const app = await dashboard();
  const row = app.elements.get('modelsBody').children[2];
  assert.match(textOf(row), /No Ollama tag/);
  assert.equal(row.children.at(-1).children.length, 0);
});

test('download action visibly identifies the exact Ollama tag', async () => {
  const app = await dashboard();
  const action = app.elements.get('modelsBody').children[1].children.at(-1);
  assert.match(textOf(action), /qwen2\.5-coder:7b/);
});

test('offline Ollama leaves hardware and fit data visible', async () => {
  const app = await dashboard(undefined, false);
  assert.equal(app.elements.get('modelsBody').children.length, 3);
  assert.match(textOf(app.elements.get('systemCards')), /Fixture CPU/);
  assert.match(textOf(app.elements.get('ollamaStatus')), /Offline/);
});

test('download decodes fragmented progress and refreshes installed state after success', async () => {
  const app = await dashboard(streamResponse([
    '{"status":"pulling layer","total":100,"com',
    'pleted":25}\n{"status":"verifying"}\n{"status":"suc',
    'cess"}', // Final line without a newline is valid too.
  ]));
  await app.run('downloadModel("qwen2.5-coder:7b")');
  const pull = app.calls.find((call) => call.path === '/api/ollama/pull');
  assert.deepEqual(JSON.parse(pull.options.body), { model: 'qwen2.5-coder:7b' });
  assert.match(app.elements.get('downloadText').textContent, /Downloaded/);
  assert.equal(app.elements.get('downloadProgress').value, 100);
  assert.equal(app.run('activeDownload'), null);
  assert.equal(app.calls.filter((call) => call.path === '/api/ollama/status').length, 2);
});

test('download reports midstream errors and allows retry', async () => {
  const app = await dashboard(streamResponse(['{"status":"pulling layer"}\n{"error":"disk full"}\n']));
  await app.run('downloadModel("qwen2.5-coder:7b")');
  assert.match(app.elements.get('downloadText').textContent, /disk full/);
  assert.equal(app.run('activeDownload'), null);
  assert.equal(app.calls.filter((call) => call.path === '/api/ollama/status').length, 1);
});

test('truncated download stream is never reported as successful', async () => {
  const app = await dashboard(streamResponse(['{"status":"pulling layer","total":100,"completed":25}\n']));
  await app.run('downloadModel("qwen2.5-coder:7b")');
  assert.match(app.elements.get('downloadText').textContent, /ended before success/);
  assert.equal(app.calls.filter((call) => call.path === '/api/ollama/status').length, 1);
});
