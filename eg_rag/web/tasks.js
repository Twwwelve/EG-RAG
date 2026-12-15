/* Goal controls share the workspace and checkpointed chat; task records live on the server. */
const TASK_STATUS = {queued:'等待执行',running:'执行中',pause_requested:'正在暂停',paused:'已暂停',interrupted:'可恢复',waiting_user:'等待处理',limit_reached:'达到限额',completed:'已完成',cancelled:'已取消'};
const TASK_ACTIVE = new Set(['queued','running','pause_requested']);
let taskTimer = null, taskDetail = null;

function currentTask() { return state.tasks.find(task => task.session_id === state.sessionId); }

function renderTaskProgress() {
  const panel = $('#task-progress'), task = currentTask(); panel.replaceChildren();
  const visible = Boolean(state.sessionId && task && !['completed', 'cancelled'].includes(task.status));
  panel.classList.toggle('hidden', !visible);
  if (!visible) return;
  const main = element('div', 'task-progress-heading');
  main.append(element('strong', '', `◎ ${TASK_STATUS[task.status] || task.status}`), element('span', '', `第 ${task.iteration || 0} 轮`));
  const detail = element('button', '', '进度与反馈'); detail.onclick = () => openTaskDetail(task.task_id); main.append(detail); panel.append(main);
  panel.append(element('p', '', task.phase));
  if (task.summary) { const line = element('p','task-summary',task.summary); line.title = task.summary; panel.append(line); }
  if (TASK_ACTIVE.has(task.status) && task.status !== 'pause_requested') {
    const pause = element('button', 'task-inline-action', '暂停'); pause.onclick = () => taskAction(task.task_id, {action:'pause'}); panel.append(pause);
  }
}

function taskCard(task) {
  const card = element('button','task-list-card');
  card.append(element('strong','',task.goal), element('span','task-muted',`${TASK_STATUS[task.status] || task.status} · ${task.iteration || 0} 轮`));
  card.onclick = async () => { $('#tasks-dialog').close(); await selectSession(task.session_id, task.goal); await openTaskDetail(task.task_id); };
  return card;
}

function renderTaskList() {
  const list = $('#task-list'); list.replaceChildren();
  if (!state.tasks.length) list.append(element('p','task-muted','还没有目标任务'));
  for (const task of state.tasks) list.append(taskCard(task));
}

async function taskAction(identifier, values) {
  const workspace = state.workspaceId;
  try {
    const task = await api('/api/tasks/' + identifier, values, workspace);
    if (workspace !== state.workspaceId) return;
    await refresh(workspace); updateComposer();
    if (taskDetail === identifier && $('#task-detail-dialog').open) renderTaskDetail(task);
  } catch (error) { toast(error.message); }
}

function renderTaskDetail(task) {
  const container = $('#task-detail-content'); container.replaceChildren(); taskDetail = task.task_id;
  container.append(element('h3','',task.goal), element('p','task-muted',`${TASK_STATUS[task.status]} · ${task.phase}`));
  container.append(element('p','',`已记录 ${task.usage.total_tokens.toLocaleString()} tokens · ${task.usage.calls} 次模型调用${task.usage.unknown_calls ? ` · ${task.usage.unknown_calls} 次未返回用量` : ''}`));
  if (task.summary) container.append(element('p',task.status === 'completed' ? '' : 'reference-warning',task.summary));
  if (task.plan) {
    const plan = element('ol','task-plan'); for (const step of task.plan.steps) plan.append(element('li','',step)); container.append(plan);
  }
  for (const turn of task.rounds) {
    const details = element('details','task-iteration'); details.open = turn.number === task.rounds.length;
    details.append(element('summary','',`第 ${turn.number} 轮 · ${turn.review ? (turn.review.passed ? '验收通过' : '需要修正') : turn.result ? '正在验收' : '执行中'}`));
    for (const event of turn.tools) details.append(element('p','task-muted',`${event.name}${event.result.error ? ' · ' + event.result.error : ''}`));
    for (const check of turn.review?.checks || []) details.append(element('p', check.passed ? '' : 'reference-warning',`${check.passed ? '✓' : '○'} 条件 ${check.id} · ${check.evidence}`));
    if (turn.review?.next_action) details.append(element('p','',turn.review.next_action));
    for (const design of turn.result?.designs || []) {
      const button = element('button','secondary-button','预览生成文件');
      button.onclick = () => { $('#task-detail-dialog').close(); openDesignFile(design, design.kind === 'kicad_revision' ? 'schematic' : ['tmp117_pcb', 'topology_pcb'].includes(design.kind) ? 'pcb_top' : 'preview'); };
      details.append(button);
    }
    container.append(details);
  }
  if (task.gate) {
    const proof = element('p','task-muted',`${task.plan?.deliverable === 'text' ? '验收方式' : task.gate.passed ? '工具核验通过' : '工具核验未通过'} · ${task.gate.method || task.gate.reason}`); container.append(proof);
  }
  if (task.plan?.deliverable === 'text') container.append(element('p','task-muted','文字任务由模型评估完成度，评分不等于客观事实。'));
  const controls = element('div','task-controls');
  if (TASK_ACTIVE.has(task.status) && task.status !== 'pause_requested') {
    const pause = element('button','secondary-button','暂停'); pause.onclick = () => taskAction(task.task_id,{action:'pause'}); controls.append(pause);
  }
  if (!TASK_ACTIVE.has(task.status) && !['completed','cancelled'].includes(task.status)) {
    const feedback = element('textarea'); feedback.rows = 3; feedback.maxLength = 12000; feedback.placeholder = '补充条件或反馈，继续推进原目标…'; feedback.setAttribute('aria-label','任务反馈'); container.append(feedback);
    const limits = element('div','task-limits'); const inputs = {};
    for (const [key,label] of [['max_iterations','最多迭代（0 不限）'],['max_tokens','Token 软限额（0 不限）']]) {
      const field = element('label','',label), input = element('input'); input.type='number'; input.min='0'; input.max='100000000'; input.value=task.limits[key]; field.append(input); limits.append(field); inputs[key]=input;
    }
    container.append(limits);
    const resume = element('button','primary-button','继续任务'); resume.onclick = () => taskAction(task.task_id,{action:'resume',feedback:feedback.value,max_iterations:Number(inputs.max_iterations.value),max_tokens:Number(inputs.max_tokens.value)}); controls.append(resume);
  }
  if (!['completed','cancelled'].includes(task.status)) {
    const cancel = element('button','secondary-button','取消任务'); cancel.onclick = () => taskAction(task.task_id,{action:'cancel'}); controls.append(cancel);
  }
  container.append(controls);
}

async function openTaskDetail(identifier) {
  const workspace = state.workspaceId;
  taskDetail = identifier;
  try {
    const task = await api('/api/tasks/' + identifier, undefined, workspace);
    if (workspace !== state.workspaceId || taskDetail !== identifier) return;
    renderTaskDetail(task); $('#task-detail-dialog').showModal();
  } catch (error) { if (workspace === state.workspaceId && taskDetail === identifier) toast(error.message); }
}

async function openTasks() {
  setSidebar(false); await refresh(); renderTaskList(); $('#tasks-dialog').showModal(); $('#task-goal').focus();
}

async function pollTasks() {
  const workspace = state.workspaceId;
  try {
    const data = await api('/api/tasks',undefined,workspace);
    if (workspace !== state.workspaceId) return;
    const old = currentTask(); state.tasks = data.tasks; renderTaskProgress(); renderTaskList(); updateComposer();
    const task = currentTask();
    if (task && (TASK_ACTIVE.has(task.status) || TASK_ACTIVE.has(old?.status))) {
      await selectSession(task.session_id, undefined, true);
      if (!TASK_ACTIVE.has(task.status)) await refresh(workspace);
    }
    // Do not rebuild a paused form while the user is typing feedback.
    if ($('#task-detail-dialog').open && taskDetail && state.tasks.some(t => t.task_id === taskDetail && TASK_ACTIVE.has(t.status))) {
      const detail = await api('/api/tasks/' + taskDetail,undefined,workspace); if (workspace === state.workspaceId) renderTaskDetail(detail);
    } else if ($('#task-detail-dialog').open && taskDetail && old && TASK_ACTIVE.has(old.status)) {
      const detail = await api('/api/tasks/' + taskDetail,undefined,workspace); if (workspace === state.workspaceId) renderTaskDetail(detail);
    }
  } catch (error) { if (workspace === state.workspaceId) $('#task-progress').title = error.message; }
  finally { taskTimer = null; scheduleTaskPoll(); }
}

function scheduleTaskPoll() {
  if (taskTimer == null && state.tasks.some(task => TASK_ACTIVE.has(task.status))) taskTimer = setTimeout(pollTasks, 1800);
}

window.taskUI = {renderProgress:renderTaskProgress, sync:() => { renderTaskProgress(); renderTaskList(); scheduleTaskPoll(); }};
$('#tasks-button').onclick = openTasks;
$('#new-task-button').onclick = openTasks;
$('#close-tasks').onclick = () => $('#tasks-dialog').close();
$('#close-task-detail').onclick = () => { $('#task-detail-dialog').close(); taskDetail = null; };
$('#task-form').onsubmit = async event => {
  event.preventDefault(); $('#start-task').disabled = true; $('#task-form-error').textContent = '';
  try {
    const task = await api('/api/tasks',{goal:$('#task-goal').value,acceptance:$('#task-acceptance').value,deliverable:$('#task-deliverable').value,max_iterations:Number($('#task-max-iterations').value),max_tokens:Number($('#task-max-tokens').value)});
    $('#tasks-dialog').close(); await refresh(); await selectSession(task.session_id,task.goal); scheduleTaskPoll();
  } catch (error) { $('#task-form-error').textContent = error.message; }
  finally { $('#start-task').disabled = false; }
};
