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
  vm.runInContext(source.slice(0, ending) + 'globalThis.auditSelectRun=selectRun; globalThis.auditComparison=v=>{snapshot=v;renderComparisons();}; })();', monitor.context);
  const first = monitor.context.auditSelectRun('first'), second = monitor.context.auditSelectRun('second');
  monitor.waiting[1]({question: 'Second question', status: 'completed'});
  await second;
  monitor.waiting[0]({question: 'First question', status: 'completed'});
  await first;
  assert.equal(monitor.nodes.get('#run-quality-detail').children[1].textContent, 'Second question');
  const metrics={total:{correct:2,n:3,numeric:1},decision_checks:{strict_correct:1},
    tools:{numeric_review_inputs_correct:1},tool_success_rate:0.75,usage:{total_tokens:123,prompt_tokens:100,completion_tokens:23},
    p50_seconds:1,p95_seconds:2,wall_seconds:3};
  monitor.context.auditComparison({model_comparisons:[{created_at:'2026',models:{'API <script>':metrics,'Qwen + LoRA':{...metrics,wall_seconds:null,measured_batch_generation_s:100}}}]});
  const rendered=monitor.nodes.get('#model-comparisons');
  assert.equal(rendered.children[2].children[1].children.length,2,'both model rows');
  assert.equal(rendered.children[2].children[1].children[0].children[0].textContent,'API <script>','model label remains text');
  assert.equal(rendered.children[2].children[1].children[1].children[7].textContent,'生成 100 s','recovered run does not fabricate wall time');
  monitor.context.auditComparison({});
  assert.equal(rendered.children.length,0,'legacy monitor payload hides comparison');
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
