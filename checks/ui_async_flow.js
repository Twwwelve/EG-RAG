/* Run the shipped scripts in a DOM substitute with deliberately reordered responses. */
const fs = require('node:fs');
const vm = require('node:vm');
const assert = require('node:assert/strict');
const path = require('node:path');
const root = path.resolve(__dirname, '..');
function fixture() {
  const nodes = new Map(), waiting = [];
  const node = () => ({
    children: [], open: false, value: 'all', classList: {toggle() {}},
    replaceChildren(...children) { this.children = children; },
    append(...children) { this.children.push(...children); },
    showModal() { this.open = true; }, contains() { return false; },
  });
  const context = {
    console, URL, Map, Set, document: {hidden: true},
    state: {workspaceId: 'one', tasks: []}, window: {}, setInterval() {}, setTimeout() {},
    $: id => { if (!nodes.has(id)) nodes.set(id, node()); return nodes.get(id); },
    element: (tag, cls, text) => Object.assign(node(), {textContent: text}),
    api: () => new Promise(resolve => waiting.push(resolve)),
    toast() {}, updateComposer() {}, refresh: async () => {}, setSidebar() {},
  };
  return {context: vm.createContext(context), nodes, waiting};
}
(async () => {
  const monitor = fixture();
  const source = fs.readFileSync(path.join(root, 'eg_rag/web/monitor.js'), 'utf8');
  const ending = source.lastIndexOf('})();');
  vm.runInContext(source.slice(0, ending) + 'globalThis.auditSelectRun=selectRun; })();', monitor.context);
  const first = monitor.context.auditSelectRun('first'), second = monitor.context.auditSelectRun('second');
  monitor.waiting[1]({question: 'Second question', status: 'completed'});
  await second;
  monitor.waiting[0]({question: 'First question', status: 'completed'});
  await first;
  assert.equal(monitor.nodes.get('#run-quality-detail').children[1].textContent, 'Second question');
  const tasks = fixture();
  vm.runInContext(fs.readFileSync(path.join(root, 'eg_rag/web/tasks.js'), 'utf8'), tasks.context);
  const pending = tasks.context.openTaskDetail('old');
  tasks.context.state.workspaceId = 'two';
  tasks.waiting[0]({task_id: 'old', goal: 'Old project', status: 'completed', phase: '',
                    usage: {total_tokens: 0, calls: 0}, rounds: []});
  await pending;
  assert.equal(tasks.nodes.get('#task-detail-dialog')?.open || false, false);
  console.log('UI response ordering and workspace isolation passed.');
})().catch(error => { console.error(error); process.exitCode = 1; });
