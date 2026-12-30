/* Local chat workspace. All model and document text is rendered through DOM nodes. */
const $ = (selector) => document.querySelector(selector);
const EFFORTS = ['low', 'high', 'max'];
const EFFORT_LABELS = ['Low', 'High', 'Max'];
const state = {
  workspaceId: null,
  workspaces: [],
  projectDirectory: null,
  sessionId: null,
  historyRevision:0,
  sessions: [],
  messages: [],
  evidence: [],
  settings: {},
  pending: false,
  jobs: new Map(),
  polling: new Set(),
  previews: new Map(),
  tasks: [],
  artifact: null,
};

async function api(path, body, workspaceId = state.workspaceId) {
  const address = new URL(path, location.origin);
  if (workspaceId) address.searchParams.set('workspace_id', workspaceId);
  const response = await fetch(address, body === undefined ? {} : {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || '请求未完成，请稍后重试。');
  return data;
}

function jobKey(sessionId, workspaceId = state.workspaceId) {
  return `${workspaceId}/${sessionId}`;
}

function sessionStorageKey() {
  return `eg-rag-session:${state.workspaceId}`;
}

function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function toast(message) {
  $('#toast').textContent = message;
  $('#toast').classList.remove('hidden');
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => $('#toast').classList.add('hidden'), 4000);
}

function showError(message) {
  $('#chat-error').textContent = message || '';
  $('#chat-error').classList.toggle('hidden', !message);
}

function safeLink(address) {
  try {
    const url = new URL(address);
    return ['https:', 'http:'].includes(url.protocol) ? url.href : null;
  } catch {
    return null;
  }
}

function expandedEvidence(items = []) {
  const entries = new Map(items.map((item) => [item.id, item]));
  for (const item of items) {
    for (const source of item.source_context || []) {
      if (source.id && source.text && !entries.has(source.id)) {
        entries.set(source.id, {
          ...item,
          ...source,
          heading: '来源与核对状态',
          source_context: [],
        });
      }
    }
  }
  return [...entries.values()];
}

function referencesForMessage(message) {
  const available = expandedEvidence(message.evidence || []);
  const cited = new Set([...message.content.matchAll(/\[([a-f0-9]{24})\]/g)].map((match) => match[1]));
  const references = available.filter((item) => cited.has(item.id));
  return references.length ? references : available;
}

function inline(parent, text, evidence = []) {
  const pattern = /(\[[a-f0-9]{24}\])|\[([^\]]+)\]\(([^\s)]+)\)|\*\*([^*]+)\*\*|`([^`]+)`/g;
  let cursor = 0;
  for (const match of text.matchAll(pattern)) {
    parent.append(document.createTextNode(text.slice(cursor, match.index)));
    if (match[1]) {
      const id = match[1].slice(1, -1);
      const number = evidence.findIndex((item) => item.id === id);
      if (number >= 0) {
        const button = element('button', 'citation', String(number + 1));
        button.title = `查看引用 ${number + 1}`;
        button.setAttribute('aria-label', button.title);
        button.onclick = () => showReferences(evidence, id);
        parent.append(button);
      } else {
        parent.append(document.createTextNode(match[1]));
      }
    } else if (match[2]) {
      const address = safeLink(match[3]);
      const link = element(address ? 'a' : 'span', '', match[2]);
      if (address) {
        link.href = address;
        link.target = '_blank';
        link.rel = 'noopener noreferrer';
      }
      parent.append(link);
    } else if (match[4]) {
      parent.append(element('strong', '', match[4]));
    } else {
      parent.append(element('code', '', match[5]));
    }
    cursor = match.index + match[0].length;
  }
  parent.append(document.createTextNode(text.slice(cursor)));
}

function markdown(text, evidence = []) {
  const root = element('div', 'markdown');
  const lines = text.split('\n');
  let index = 0;
  while (index < lines.length) {
    const line = lines[index];
    if (!line.trim()) { index += 1; continue; }
    if (line.startsWith('```')) {
      const code = [];
      index += 1;
      while (index < lines.length && !lines[index].startsWith('```')) code.push(lines[index++]);
      const pre = element('pre');
      pre.append(element('code', '', code.join('\n')));
      root.append(pre);
      index += 1;
      continue;
    }
    if (line.trim().startsWith('|') && index + 1 < lines.length && /^\s*\|?[\s:|-]+\|\s*$/.test(lines[index + 1])) {
      const table = element('table');
      const cells = (value) => value.trim().replace(/^\||\|$/g, '').split('|').map((cell) => cell.trim());
      const header = element('tr');
      for (const value of cells(line)) { const cell = element('th'); inline(cell, value, evidence); header.append(cell); }
      const head = element('thead'); head.append(header); table.append(head);
      const body = element('tbody');
      index += 2;
      while (index < lines.length && lines[index].trim().startsWith('|')) {
        const row = element('tr');
        for (const value of cells(lines[index++])) { const cell = element('td'); inline(cell, value, evidence); row.append(cell); }
        body.append(row);
      }
      table.append(body);
      const wrapper = element('div', 'table-wrap'); wrapper.append(table); root.append(wrapper);
      continue;
    }
    const heading = line.match(/^(#{1,4})\s+(.*)/);
    if (heading) {
      const node = element(`h${heading[1].length}`); inline(node, heading[2], evidence); root.append(node); index += 1; continue;
    }
    const list = line.match(/^\s*(?:[-*]|\d+[.)])\s+(.*)/);
    if (list) {
      const node = element(/^\s*\d/.test(line) ? 'ol' : 'ul');
      while (index < lines.length) {
        const item = lines[index].match(/^\s*(?:[-*]|\d+[.)])\s+(.*)/);
        if (!item) break;
        const entry = element('li'); inline(entry, item[1], evidence); node.append(entry); index += 1;
      }
      root.append(node); continue;
    }
    const paragraph = element(line.startsWith('>') ? 'blockquote' : 'p');
    inline(paragraph, line.replace(/^>\s?/, ''), evidence); root.append(paragraph); index += 1;
  }
  return root;
}

function showReferences(evidence, selectedId = null, reveal = true) {
  if (reveal) setPanelMode('references');
  state.evidence = evidence;
  if (reveal) $('.workspace').classList.remove('references-hidden');
  if (reveal) $('#panel-title').textContent = '引用资料';
  $('#reference-count').textContent = `${evidence.length} 个资料片段`;
  const list = $('#reference-list');
  list.replaceChildren();
  if (!evidence.length) {
    const empty = element('div', 'empty-references');
    empty.append(element('span', 'empty-book', '▤'), element('p', '', '回答使用的资料会出现在这里'), element('span', '', '也可以直接搜索器件型号或参数'));
    list.append(empty);
    return;
  }
  evidence.forEach((item, index) => {
    const card = element('article', `reference-card${item.id === selectedId ? ' selected expanded' : ''}`);
    const top = element('div', 'reference-card-top');
    top.append(element('span', 'reference-number', String(index + 1)), element('h3', '', item.heading || item.title || '资料片段'));
    const location = item.page ? `PDF 第 ${item.page} 页` : `第 ${item.line || 1} 行`;
    const path = item.path || item.url || '';
    card.append(top, element('div', 'reference-location', `${path} · ${location}`), element('p', 'reference-excerpt', item.text || ''));
    const actions = element('div', 'reference-actions');
    const expand = element('button', '', '展开片段');
    expand.onclick = () => { card.classList.toggle('expanded'); expand.textContent = card.classList.contains('expanded') ? '收起片段' : '展开片段'; };
    actions.append(expand);
    const external = safeLink(item.url || item.source_url || '');
    if (external) {
      const link = element('a', '', '打开来源 ↗'); link.href = external; link.target = '_blank'; link.rel = 'noopener noreferrer'; actions.append(link);
    } else if (item.path && !item.path.startsWith('remote:')) {
      const original = element('button', '', '查看原文 ↗'); original.onclick = () => openOriginal(item); actions.append(original);
    }
    card.append(actions);
    if (item.fetched_at) card.append(element('div', 'reference-location', `抓取于 ${new Date(item.fetched_at).toLocaleDateString()}`));
    if (item.warnings?.length) card.append(element('div', 'reference-warning', item.warnings.join('；')));
    const context = (item.source_context || []).filter((entry) => entry.text).map((entry) => entry.text).join('\n');
    if (context) {
      const details = element('details', 'source-context');
      details.append(element('summary', '', '来源与核对状态'), element('div', '', context));
      card.append(details);
    }
    list.append(card);
    if (item.id === selectedId) setTimeout(() => card.scrollIntoView({ block: 'nearest', behavior: 'smooth' }), 20);
  });
}

async function openOriginal(item) {
  const address = '/api/document?path=' + encodeURIComponent(item.path) + '&workspace_id=' + encodeURIComponent(state.workspaceId);
  if (item.path.toLowerCase().endsWith('.pdf')) { window.open(address, '_blank', 'noopener'); return; }
  try {
    const result = await api(address);
    $('#source-kind').textContent = '知识库原文';
    $('#source-title').textContent = result.path;
    $('#source-content').replaceChildren(markdown(result.content));
    $('#source-dialog').showModal();
  } catch (error) { toast(error.message); }
}

let panelOpener = null;
const previewOverlay = window.matchMedia('(max-width:1190px)');

function setPanelMode(mode) {
  if ($('.workspace').classList.contains('references-hidden')) {
    panelOpener = document.activeElement;
  }
  const files = mode === 'files';
  $('.workspace').classList.toggle('file-preview-open', files);
  $('#reference-body').classList.toggle('hidden', files);
  $('#artifact-browser').classList.toggle('hidden', !files);
  $('#panel-references-tab').setAttribute('aria-pressed', String(!files));
  $('#panel-files-tab').setAttribute('aria-pressed', String(files));
  $('#panel-title').textContent = files ? '文件预览' : '引用资料';
  $('.workspace').classList.remove('references-hidden');
}

function primaryDesignFiles(design) {
  return new Set(['preview', 'pcb_top', 'pcb_bottom', 'bom', 'bundle', 'ir',
    ...(design.kind === 'kicad_revision' ? ['comparison'] : []),
    design.files.some(file => file.key === 'pcb_validation') ? 'pcb_validation' : 'validation']);
}

function openArtifactShell(design, key) {
  setPanelMode('files');
  state.artifact = {design, key};
  $('#artifact-title').textContent = design.title;
  $('#artifact-content').replaceChildren(element('p', 'task-muted', '正在读取文件…'));
  const files = $('#artifact-files'); files.replaceChildren();
  const primary = primaryDesignFiles(design);
  const more = element('details', 'artifact-more');
  more.append(element('summary', '', '更多文件与报告'));
  more.open = !primary.has(key);
  for (const file of design.files || []) {
    const label = file.key === 'comparison' && design.kind === 'kicad_revision' ? '改线差异' :
      file.key === 'preview' ? '原理图' : ['validation', 'pcb_validation'].includes(file.key) ? '核验结果' : file.label;
    const button = element('button', '', label);
    button.setAttribute('aria-pressed', String(file.key === key));
    button.onclick = () => openDesignFile(design, file.key);
    (primary.has(file.key) ? files : more).append(button);
  }
  if (more.children.length > 1) files.append(more);
  const toolbar = $('#artifact-toolbar'); toolbar.replaceChildren();
  const download = element('a', '', '下载文件'); download.href = designAddress(design, key, true);
  download.target = '_blank'; download.rel = 'noopener'; toolbar.append(download);
}

function showCircuitIR(content, ir, design) {
  const source = design.electrical?.rail_sources || {};
  content.replaceChildren(element('h3', '', '电源域'));
  for (const {net, v} of ir.rails) {
    const driver = source[net] === 'external' ? '外部供电' : source[net];
    content.append(element('p', '', [net, v + ' V', driver].filter(Boolean).join(' · ')));
  }
  content.append(element('h3', '', '器件与引脚'));
  for (const {ref, value, pins} of ir.parts) {
    const group = element('details', 'ir-part');
    group.open = /^[UJ]/.test(ref);
    group.append(element('summary', '', ref + ' · ' + value));
    const table = element('table', 'netlist-changes');
    const header = element('tr');
    for (const label of ['引脚', '功能', '网络']) header.append(element('th', '', label));
    table.append(header);
    const roles = design.fact_sources?.manuals?.[ref]?.functions || {};
    pins.forEach((net, i) => {
      const row = element('tr');
      row.append(element('td', '', ref + '.' + (i+1)), element('td', '', roles[i+1] || '—'),
        element('td', '', net === 'NC' ? '未连接' : net));
      table.append(row);
    });
    group.append(table);
    content.append(group);
  }
}

async function openDesignFile(design, key, mode = 'preview') {
  const reports = new Set(['erc','comparison','requirements','repairs','firmware','drc','pcb_validation','pcb_parity','validation']);
  if (reports.has(key)) return showDesignReport(design, key, design.files.find(f => f.key === key)?.label || key);
  openArtifactShell(design, key);
  const request = state.artifact, content = $('#artifact-content'), toolbar = $('#artifact-toolbar');
  const keys = new Set(design.files.map(f => f.key));
  let imageKey = ['schematic','pdf'].includes(key) ? 'preview' : key === 'pcb' ? 'pcb_top' : key;
  if (['schematic','pcb','preview','pcb_top','pcb_bottom'].includes(key)) {
    for (const [view, label] of [['preview','预览'],['source','源码']]) {
      const button = element('button', '', label); button.setAttribute('aria-pressed', String(mode === view));
      button.onclick = () => openDesignFile(design, key, view); toolbar.prepend(button);
    }
  }
  try {
    if (mode === 'preview' && keys.has(imageKey) && ['preview','pcb_top','pcb_bottom'].includes(imageKey)) {
      content.replaceChildren();
      const canvas = element('div', 'artifact-canvas'), image = element('img');
      image.src = designAddress(design, imageKey); image.alt = design.title;
      image.onerror = () => { if (state.artifact === request) content.replaceChildren(element('p', 'reference-warning', '预览读取失败，请检查文件是否已改变。')); };
      canvas.append(image); content.append(canvas);
      const zoomLabel = element('label', 'artifact-zoom', '缩放');
      const zoom = element('input'); zoom.type = 'range'; zoom.min = '50'; zoom.max = '300'; zoom.step = '25'; zoom.value = '100'; zoom.setAttribute('aria-label','文件预览缩放');
      const output = element('output', '', '100%');
      zoom.oninput = () => { image.style.width = zoom.value + '%'; output.textContent = zoom.value + '%'; };
      zoomLabel.append(zoom, output); toolbar.append(zoomLabel);
      const fit = element('button', '', '适应宽度'); fit.onclick = () => { zoom.value = '100'; zoom.oninput(); canvas.scrollTo(0,0); }; toolbar.append(fit);
    } else if (key === 'pdf') {
      const frame = element('iframe'); frame.title = design.title + ' · PDF'; frame.src = designAddress(design, key);
      content.replaceChildren(frame);
    } else if (key === 'pro') {
      const p = await api(designAddress(design, key));
      if (request !== state.artifact) return;
      content.replaceChildren(element('h3', '', '嘉立创 EDA 专业版'),
        element('p', '', p.name + ' · ' + p.parts + ' 个器件'),
        element('p', '', '原理图与 PCB 各核对 ' + p.pcbPins + ' 个引脚 · ' + p.tracks + ' 段走线'),
        element('p', '', '原理图警告 ' + p.issues.length + ' · PCB 违规 ' + p.details.totalCount));
      for (const issue of p.issues) content.append(element('p', 'reference-warning', issue.rule));
      content.append(element('p', 'task-muted', '解压完整工程后，在嘉立创专业版打开 .eprj3 文件。'));
    } else if (key === 'ir') {
      const ir = await api(designAddress(design, key));
      if (request === state.artifact) showCircuitIR(content, ir, design);
    } else if (key === 'selection' && design.circuit_ir) {
      const {purchase} = await api(designAddress(design, key));
      if (request !== state.artifact) return;
      content.replaceChildren(element('h3', '', '芯片采购'));
      for (const p of Object.values(purchase)) {
        content.append(element('strong', '', p.mpn + ' · ' + p.code),
          element('p', '', '需要 ' + p.required + ' 件 · ¥' + p.unit + ' × ' + p.buy + ' = ¥' + p.total),
          element('p', 'task-muted', '库存 ' + p.stock + ' · ' + (p.snapshot ? '当日快照 ' : '查询 ') + p.checked));
      }
      content.append(element('p', 'task-muted', '不含阻容、连接器和运费。'));
    } else if (key === 'selection') {
      const {candidates, catalog} = await api(designAddress(design, key));
      if (request !== state.artifact) return;
      const shop = catalog.quotes?.currency === 'CNY';
      const label = shop ? '立创商城 · ' + catalog.quotes.quantity + ' 套芯片小计（元）' : 'USD / 100 件档单价';
      content.replaceChildren(element('p', 'task-muted', '首项为入选方案 · ' + label));
      const list = element('ol', 'artifact-archive');
      for (const row of candidates) {
        const item = element('li');
        item.append(element('strong', '', Object.values(row.parts).join(' + ')));
        const fields = [row.rail + ' V', '参考价 ' + (row.cost_cny ?? row.cost_usd ?? '未知')];
        if (row.pullups_mw != null) fields.push('上拉 ' + row.pullups_mw.toFixed(2) + ' mW');
        if (row.bits) fields.push(row.bits + ' 位', '参考增益误差上限 ' + row.gain_error_pct + '%', '模拟余量 ' + row.headroom_v + ' V');
        item.append(element('div', '', fields.join(' · ')));
        list.append(item);
      }
      content.append(list, element('p', 'task-muted', shop ? '芯片小计不含阻容、排针和运费。' : '仅比较 ADC 和稳压器参考价。上拉按两根 4.7 kΩ 同时拉低估算。'));
      if (shop) for (const part of Object.values(catalog.quotes.parts)) {
        const when = part.snapshot ? '快照 · 库存待复核' : '查询';
        content.append(element('p', 'task-muted', part.mpn + ' · ' + part.code + ' · ¥' + part.unit +
          ' × ' + part.buy + ' · 库存 ' + part.stock + ' · ' + when + ' ' + part.checked));
      }
      for (const part of catalog.items.filter(p => p.role === 'sample')) {
        content.append(element('p', 'task-muted', part.part + ' · ' + part.reference_v + ' V，' + part.reference_sps +
          ' SPS，' + part.temp_c + ' °C，±' + part.fsr + ' V · 手册参考功耗 ' + part.power_mw + ' mW'));
      }
    } else if (key === 'bundle') {
      const address = new URL(designAddress(design, key)); address.searchParams.set('inspect','1');
      const result = await api(address.href);
      if (request !== state.artifact) return;
      content.replaceChildren(element('p', 'task-muted', 'KiCad 项目内容'));
      const list = element('ul', 'artifact-archive');
      for (const file of result.files) list.append(element('li', '', `${file.path} · ${(file.bytes / 1024).toFixed(1)} KB`));
      content.append(list);
    } else {
      const sourceAddress = new URL(designAddress(design, key)); sourceAddress.searchParams.delete('fit'); sourceAddress.searchParams.delete('readable');
      const response = await fetch(sourceAddress);
      if (!response.ok) { const error = await response.json(); throw new Error(error.error); }
      const source = await response.text(); if (request !== state.artifact) return;
      const pre = element('pre'), code = element('code', '', source); pre.append(code); content.replaceChildren(pre);
    }
  } catch (error) { if (request === state.artifact) content.replaceChildren(element('p','reference-warning',error.message)); }
}

function designAddress(design, key, download = false) {
  const address = new URL(`/api/designs/${encodeURIComponent(design.design_id)}/files/${encodeURIComponent(key)}`, location.origin);
  address.searchParams.set('workspace_id', state.workspaceId);
  if (download) address.searchParams.set('download', '1');
  if (key === 'preview' && !download) address.searchParams.set('fit', '1');
  if (['pcb_top', 'pcb_bottom'].includes(key) && !download) address.searchParams.set('readable', '1');
  return address.href;
}

function renderNetlistChanges(content, report) {
  if (!Array.isArray(report.changed_pins)) {
    content.append(element('p', 'task-muted', '该修订缺少可显示的引脚差异。'));
    return;
  }
  const changes = report.changed_pins.filter(row => row.before !== row.after);
  content.append(element('h3', '', '引脚连接'), element('p', '', changes.length ?
    `与上一修订相比，${changes.length} 个引脚的网络发生变化。` : '与上一修订相比，引脚连接相同。'));
  if (report.changed_pins.length) {
    const table = element('table', 'netlist-changes');
    const head = table.createTHead().insertRow();
    for (const label of ['引脚', '修改前', '修改后']) head.append(element('th', '', label));
    const body = table.createTBody();
    for (const item of report.changed_pins) {
      const row = body.insertRow();
      row.append(element('th', '', item.pin), element('td', '', item.before ?? '无网络'));
      const after = element('td', '', item.after ?? '无网络');
      if (item.expected !== item.after) after.append(element('small', 'reference-warning', '预期为 ' + (item.expected ?? '无网络')));
      row.append(after);
    }
    content.append(table);
  }
  const routed = Object.entries(report.routing?.selected || {});
  if (routed.length) {
    content.append(element('h3', '', 'PCB 走线'));
    for (const [net, entry] of routed) {
      const geometry = entry.geometry_changed === true ? '几何已变更' :
        entry.geometry_changed === false ? '几何相同' : '已核对数量';
      content.append(element('p', '', `${net} · ${geometry}\n线段 ${entry.before.segments} → ${entry.after.segments}，过孔 ${entry.before.vias} → ${entry.after.vias}`));
    }
    content.append(element('p', '', report.routing.unchanged_copper ? '未选中网络的铜箔核对一致。' : '未选中网络的铜箔存在差异。'));
  }
  if (report.passed === false) content.append(element('p', 'reference-warning', '网表核验未通过。'));
}

async function showDesignReport(design, key, title) {
  try {
    openArtifactShell(design, key);
    const request = state.artifact;
    const report = await api(designAddress(design, key));
    if (request !== state.artifact) return;
    const content = $('#artifact-content'); content.replaceChildren();
    if (key === 'validation') {
      content.append(element('p', '', report.passed ? '原理图核验通过。' : '原理图核验未通过，请展开原始报告查看原因。'));
    } else if (key === 'comparison' && design.kind === 'kicad_revision') {
      renderNetlistChanges(content, report);
      title = '改线差异';
    } else if (key === 'comparison' || key === 'pcb_parity') {
      content.append(element('p', '', key === 'pcb_parity' ? (report.passed ? '实际 PCB 焊盘网络与原理图网表一致。' : 'PCB 焊盘网络与原理图网表不一致。') : (report.passed ? '网表与本次设计连接表一致。' : '网表与本次设计连接表不一致。')));
      for (const finding of report.findings || []) content.append(element('p', 'reference-warning', `${finding.rule} · ${finding.net || finding.ref || ''} ${JSON.stringify(finding)}`));
    } else if (key === 'erc') {
      const violations = (report.sheets || []).flatMap(sheet => sheet.violations || []);
      content.append(element('p', '', `ERC：${violations.filter(v => v.severity === 'error').length} 个错误，${violations.filter(v => v.severity === 'warning').length} 个警告`));
      for (const finding of violations) content.append(element('p', 'reference-warning', `${finding.severity} · ${finding.description}`));
    } else if (key === 'requirements') {
      content.append(element('p', '', report.passed ? '需求连接与上拉电气约束通过。' : '需求核验未通过。'));
      const c = report.calculations || {};
      if (c.rise_time_worst_ns != null) content.append(element('p', '', `最坏上升时间 ${c.rise_time_worst_ns.toFixed(1)} ns / 限值 ${c.rise_limit_ns} ns；最坏灌电流 ${c.sink_current_worst_ma.toFixed(2)} mA / 限值 ${c.sink_limit_ma} mA。`));
    } else if (key === 'repairs') {
      content.append(element('p', '', `执行 ${report.repairs_applied} 次修复；${report.requirements_unchanged ? '原始需求保持不变' : '需求状态异常'}。`));
      for (const attempt of report.attempts || []) content.append(element('p', '', `第 ${attempt.attempt + 1} 轮：${attempt.passed ? '通过' : '未通过'}${attempt.stop_reason ? ' · ' + attempt.stop_reason : ''}`));
    } else if (key === 'firmware') {
      content.append(element('p', '', '这是需由主机执行的初始化配置；尚未烧录或在实物验证。'));
    } else if (key === 'drc') {
      const violations = report.violations || [];
      content.append(element('p', '', `DRC：${violations.filter(v => v.severity === 'error').length} 错误，${violations.filter(v => v.severity === 'warning').length} 警告；${(report.unconnected_items || []).length} 个未连接项；${(report.schematic_parity || []).length} 个原理图一致性问题。`));
      if (report.ignored_checks?.length) content.append(element('p', 'reference-warning', `另有 ${report.ignored_checks.length} 项检查未启用，未作通过判定：${report.ignored_checks.map(item => item.key).join('、')}。`));
      for (const finding of [...violations, ...(report.unconnected_items || []), ...(report.schematic_parity || [])]) content.append(element('p', 'reference-warning', finding.description));
    } else if (key === 'pcb_validation') {
      content.append(element('p', '', report.passed ? '布局、布线、焊盘网络和 KiCad DRC 均通过。' : 'PCB 核验未通过。'));
      if (report.board) content.append(element('p', '', `${report.board.width_mm} × ${report.board.height_mm} mm，${report.board.layers} 层；${report.tracks} 段走线、${report.vias} 个过孔。${Number.isFinite(report.bypass_pad_distance_mm) ? ' 去耦电源焊盘距离 ' + report.bypass_pad_distance_mm.toFixed(2) + ' mm。' : ''}`));
      if (report.stage_error) content.append(element('p', 'reference-warning', report.stage_error));
    }
    const details = element('details'); details.append(element('summary', '', '原始报告'));
    const pre = element('pre'); pre.append(element('code', '', JSON.stringify(report, null, 2))); details.append(pre); content.append(details);
    $('#artifact-toolbar').prepend(element('strong', '', title));
  } catch (error) { toast(error.message); }
}

function designCard(design) {
  const card = element('section', 'design-card');
  const top = element('div', 'design-card-heading');
  const isBoard = ['tmp117_pcb', 'topology_pcb', 'kicad_revision'].includes(design.kind);
  const review = design.conditions_need_review;
  const badge = review ? '条件已变更 · 待复核' : design.status === 'verified' ? (isBoard ? 'PCB 通过' : '核验通过') : '未通过';
  top.append(element('strong', '', design.title), element('span', `design-status ${!review && design.status === 'verified' ? 'verified' : 'failed'}`, badge));
  card.append(top);
  const checks = design.checks || {};
  const metrics = element('div', 'design-checks');
  metrics.append(element('span', '', `网表 · ${checks.netlist_passed === true ? '一致' : checks.netlist_passed === false ? '不一致' : '未完成'}`),
    element('span', '', checks.erc_exit_code == null ? 'ERC · 未完成' : `ERC · ${checks.erc_errors ?? 0} 错误 / ${checks.erc_warnings ?? 0} 警告`));
  if (design.pro) {
    const p = design.pro;
    card.append(element('p', 'design-parameters',
      '嘉立创专业版 · ' + p.pcbPins + ' 个引脚 · ' + p.tracks + ' 段走线 · 原理图警告 ' + p.issues.length +
      ' · PCB DRC ' + (p.drc ? '通过' : '未通过')));
    metrics.prepend(element('strong', '', 'KiCad 核验与预览'));
  }
  card.append(metrics);
  if (isBoard) {
    const pcb = design.pcb || {};
    card.append(element('p', 'design-board-checks', pcb.drc_exit_code == null ? 'DRC · 未完成' : `DRC · ${pcb.drc_errors} 错误 / ${pcb.drc_warnings} 警告 · 未连接 ${pcb.unconnected_count}`));
    if (pcb.board) card.append(element('p', 'design-parameters', `${pcb.board.width_mm} × ${pcb.board.height_mm} mm · ${pcb.board.layers} 层 · ${pcb.tracks} 段走线 / ${pcb.vias} 过孔`));
  }
  if (design.family === 'signal_chain' && design.blocks?.length) {
    const labels = {divider:'分压', lowpass:'RC 低通', amplifier:design.requirements?.gain === 1 ? '电压跟随' : '同相放大'};
    const order = design.blocks.map(block => labels[block.kind] || block.kind).join(' → ');
    card.append(element('p', 'design-parameters', order));
    const simulated = design.simulation?.passed && design.simulation.measured;
    const values = simulated || design.calculations;
    if (Number.isFinite(values?.gain)) {
      const fields = [simulated ? '简化仿真' : '标称计算', '总增益 ' + Number(values.gain.toPrecision(5)) + ' 倍'];
      if (values.cutoff_hz > 0) fields.push('截止频率 ' + Number(values.cutoff_hz.toPrecision(5)) + ' Hz');
      card.append(element('p', 'design-parameters', fields.join(' · ')));
    }
  }
  if (design.requirements?.address) {
    const r = design.requirements;
    card.append(element('p', 'design-parameters', `0x${r.address.slice(2).toUpperCase()} · ALERT ${r.alert_mode} · 上拉 ${r.pullup_ohms} Ω${checks.repairs_applied ? ` · 已修复 ${checks.repairs_applied} 次` : ''}`));
  }
  if (design.error) card.append(element('p', 'reference-warning', design.error));
  const keys = new Set((design.files || []).map(file => file.key));
  if (keys.has('preview') || keys.has('pcb_top')) {
    let current = keys.has('pcb_top') ? 'pcb_top' : 'preview';
    const viewer = element('div', 'design-viewer'); const tabs = element('div', 'design-view-tabs');
    const choices = [['pcb_top', 'PCB 顶面'], ['pcb_bottom', 'PCB 底面'], ['preview', '原理图']].filter(([key]) => keys.has(key));
    const link = element('button', 'design-preview'); link.type = 'button';
    const preview = element('img'); preview.loading = 'lazy'; link.append(preview);
    function select(key) {
      current = key; preview.src = designAddress(design, key); preview.alt = `${design.title} · ${choices.find(c => c[0] === key)[1]}`;
      link.title = key === 'preview' ? '放大原理图' : '放大电路板'; link.setAttribute('aria-label', link.title);
      for (const button of tabs.children) button.setAttribute('aria-pressed', String(button.dataset.key === key));
    }
    if (choices.length > 1) {
      for (const [key, label] of choices) {
        const button = element('button', '', label); button.type = 'button'; button.dataset.key = key; button.onclick = () => select(key); tabs.append(button);
      }
      viewer.append(tabs);
    }
    link.onclick = () => openDesignFile(design, current);
    select(current); viewer.append(link); card.append(viewer);
  }
  const actions = element('div', 'design-actions');
  const moreActions = element('details', 'design-conditions');
  moreActions.append(element('summary', '', '更多文件与报告'));
  const secondary = element('div', 'design-actions'); moreActions.append(secondary);
  for (const [key, label, download] of [['preview', '右侧预览', false], ['pdf', '查看图纸', false], ['bundle', '下载 KiCad 项目', true], ['pcb', '电路板文件', false], ['schematic', '原理图文件', false], ['before_netlist', '修改前网表', false], ['netlist', '网表 XML', false]]) {
    if (!keys.has(key)) continue;
    const link = element('a', '', label); link.href = designAddress(design, key, download); link.target = '_blank'; link.rel = 'noopener';
    if (!download) link.onclick = (event) => { event.preventDefault(); openDesignFile(design, key); };
    (['preview','bundle'].includes(key) ? actions : secondary).append(link);
  }
  if (keys.has('pro_project')) {
    const native = element('a', '', '下载嘉立创专业版工程');
    native.href = designAddress(design, 'pro_project', true);
    native.download = 'JLCEDA-Pro.zip';
    native.title = '完整解压后，在专业版打开文件夹中的 .eprj3 文件';
    actions.append(native);
    const info = element('button', '', '专业版核验');
    info.onclick = () => openDesignFile(design, 'pro');
    secondary.append(info);
  } else if (keys.has('lceda')) {
    const source = element('a', '', '下载嘉立创原理图');
    source.href = designAddress(design, 'lceda', true);
    source.download = 'LCEDA.json';
    const editor = element('a', '', '打开嘉立创 ↗');
    editor.href = 'https://lceda.cn/editor';
    editor.target = '_blank';
    editor.rel = 'noopener noreferrer';
    editor.title = '在标准版选择「文件 → 打开 → 嘉立创EDA」，导入下载的 JSON';
    actions.append(source, editor);
  }
  if (keys.has('ir')) {
    const pins = element('button', '', '引脚与网络');
    pins.onclick = () => openDesignFile(design, 'ir');
    actions.append(pins);
  }
  if (keys.has('selection')) {
    const compare = element('button', '', design.circuit_ir ? '芯片采购' : '选型比较');
    compare.onclick = () => openDesignFile(design, 'selection');
    secondary.append(compare);
  }
  const summaryKey = keys.has('pcb_validation') ? 'pcb_validation' : 'validation';
  if (design.kind === 'kicad_revision' && keys.has('comparison')) {
    const diff = element('button', '', '改线差异');
    diff.onclick = () => openDesignFile(design, 'comparison');
    actions.append(diff);
  }
  if (keys.has(summaryKey)) {
    const summary = element('button', '', '核验结果'); summary.onclick = () => showDesignReport(design, summaryKey, '核验结果'); actions.append(summary);
  }
  for (const [key, label] of [['pcb_validation', 'PCB 核验'], ['drc', 'DRC 报告'], ['pcb_parity', '焊盘核验'], ['requirements', '需求核验'], ['comparison', '网表核验'], ['erc', 'ERC 报告'], ['repairs', '修复记录'], ['firmware', '初始化配置']]) {
    if (!keys.has(key)) continue;
    if (key === summaryKey) continue;
    if (key === 'comparison' && design.kind === 'kicad_revision') continue;
    const button = element('button', '', label); button.onclick = () => showDesignReport(design, key, label); secondary.append(button);
  }
  card.append(actions);
  if (secondary.children.length) card.append(moreActions);
  const conditions = element('details', 'design-conditions'); conditions.append(element('summary', '', '方案条件与验证范围'));
  for (const assumption of design.assumptions || []) conditions.append(element('p', '', assumption));
  conditions.append(element('p', '', `未验证：${(design.not_validated || []).join('、')}`)); card.append(conditions);
  return card;
}

function renderMessages(scroll = true) {
  $('#welcome').classList.toggle('hidden', state.messages.length > 0);
  const container = $('#messages'); container.replaceChildren();
  for (const message of state.messages) {
    const row = element('article', `message ${message.role}`);
    if (message.role === 'user') {
      const task = state.tasks.find(t => t.session_id === state.sessionId);
      const iteration = task && message.content.match(new RegExp('\\[task:' + task.task_id + ':iteration:(\\d+)\\]'));
      row.append(element('div', 'user-bubble', iteration ? `第 ${iteration[1]} 轮 · ${task.goal}` : message.content));
    } else {
      const references = referencesForMessage(message);
      const heading = element('div', 'assistant-heading');
      heading.append(element('span', 'assistant-mark', '✦'), element('span', '', 'EG-RAG'));
      const body = message.designs?.some(d => d.selection)
        ? message.content.replace(/\|\n\n(?=\| )/g, '|\n') : message.content;
      row.append(heading, markdown(body, references));
      for (const design of message.designs || []) row.append(designCard(design));
      const footer = element('div', 'message-footer');
      const copy = element('button', '', '复制');
      copy.onclick = async () => {
        try { await navigator.clipboard.writeText(message.content); toast('已复制回答'); }
        catch { toast('浏览器未允许复制，请选择文字后复制。'); }
      };
      footer.append(copy);
      const usages = (message.usage || []).map((m) => m.usage).filter((u) => u?.total_tokens != null);
      if (usages.length) {
        const total = usages.reduce((sum, u) => sum + u.total_tokens, 0);
        footer.append(element('span', 'turn-usage', `${total.toLocaleString()} tokens${usages.length < message.usage.length ? ' · 部分用量' : ''}`));
      }
      if (references.length) {
        const sourceButton = element('button', 'source-chip', `▤ ${references.length} 处资料`);
        sourceButton.onclick = () => showReferences(references);
        footer.append(sourceButton);
      }
      row.append(footer);
    }
    container.append(row);
  }
  renderReplyPreview(state.previews.get(jobKey(state.sessionId)), false);
  if (scroll) $('#conversation-scroll').scrollTop = $('#conversation-scroll').scrollHeight;
}

let previewFrame = null;
function renderReplyPreview(text, follow = true) {
  if (previewFrame !== null) cancelAnimationFrame(previewFrame);
  previewFrame = null;
  if (!text) { $('#reply-preview')?.remove(); return; }
  previewFrame = requestAnimationFrame(() => {
    previewFrame = null;
    paintReplyPreview(text, follow);
  });
}

function paintReplyPreview(text, follow) {
  let preview = $('#reply-preview');
  const scroll = $('#conversation-scroll');
  const nearEnd = scroll.scrollHeight - scroll.scrollTop - scroll.clientHeight < 100;
  if (!preview) {
    preview = element('article', 'message assistant');
    preview.id = 'reply-preview';
    preview.append(element('div', 'assistant-heading', 'EG-RAG · 生成中'),
      element('div', 'reply-preview-text'));
    $('#messages').append(preview);
  }
  // Evidence links become interactive when the completed turn has its source map.
  preview.lastElementChild.replaceChildren(markdown(text.replace(/[ \t]*\[[a-f0-9]{24}\]/g, '')));
  if (follow && nearEnd) scroll.scrollTop = scroll.scrollHeight;
}

function renderSessions() {
  const filter = $('#session-filter').value.toLowerCase();
  const list = $('#sessions'); list.replaceChildren();
  const sessions = state.sessions.filter((session) => session.title.toLowerCase().includes(filter));
  $('#session-count').textContent = state.sessions.length || '';
  for (const session of sessions) {
    const row=element('div','session-row');
    const button = element('button', `session-button${state.sessionId === session.session_id ? ' active' : ''}`, session.title);
    button.title = session.title;
    if (state.sessionId === session.session_id) button.setAttribute('aria-current', 'page');
    button.onclick = () => selectSession(session.session_id, session.title);
    const remove=element('button','session-delete','×');
    remove.setAttribute('aria-label',`删除会话：${session.title}`);remove.title='删除会话';
    remove.disabled=!state.sessionManagement||state.jobs.has(jobKey(session.session_id))||state.tasks.some(t=>t.session_id===session.session_id);
    if(remove.disabled) remove.title=state.sessionManagement?'运行中或任务关联会话受到保护':'重启 Agent 后启用会话删除';
    remove.onclick=()=>openSessionCleanup('delete',session.session_id,session.title);
    row.append(button,remove);list.append(row);
  }
  if (!sessions.length) list.append(element('p', 'session-empty', filter ? '没有匹配的会话' : '你的会话会保存在这里'));
}

function openSessionCleanup(action='cleanup',id=state.sessionId,title='') {
  if(!state.sessionManagement) {toast('请重启 Agent 后使用会话清理。');return;}
  state.sessionCleanup={action,id,title,workspaceId:state.workspaceId,busy:false};
  const deleting = action === 'delete';
  $('#session-clean-error').textContent = '';
  $('#session-clean-title').textContent = deleting ? '删除会话？' : '清空对话？';
  $('#session-clean-description').textContent = deleting ? `确定删除“${title}”吗？此操作不可撤销。` :
    '确定清空当前项目的普通历史对话吗？运行中和任务关联的对话会保留。此操作不可撤销。';
  $('#confirm-session-clean').textContent = deleting ? '确认删除' : '确认清空';
  $('#session-clean-dialog').showModal();
}

async function confirmSessionCleanup() {
  const cleanup=state.sessionCleanup;
  if(!cleanup||cleanup.busy) return;
  if(state.workspaceId!==cleanup.workspaceId) {$('#session-clean-error').textContent='项目已切换，请重新选择清理范围。';return;}
  if(cleanup.action==='clear'&&state.sessionId!==cleanup.id) {$('#session-clean-error').textContent='会话已切换，请重新确认。';return;}
  cleanup.busy=true;$('#confirm-session-clean').disabled=true;$('#cancel-session-clean').disabled=true;
  try {
    const data=await api('/api/sessions/manage',{action:cleanup.action,session_id:cleanup.id,confirmed:true},cleanup.workspaceId);
    for(const id of data.changed) drafts.delete(jobKey(id,cleanup.workspaceId));
    if(state.workspaceId===cleanup.workspaceId) {
      state.sessions=data.sessions;
      if(data.changed.includes(state.sessionId)) {
        state.historyRevision++;
        $('#question').value='';state.messages=[];state.pending=false;state.artifact=null;
        if(cleanup.action==='clear') {renderMessages();showReferences([],null,false);updateComposer();}
        else newChat();
      }
      renderSessions();
    }
    $('#session-clean-dialog').close();toast(`已处理 ${data.changed.length} 个会话${data.skipped.length?`，保留 ${data.skipped.length} 个受保护会话`:''}`);
  } catch(error) {$('#session-clean-error').textContent=error.message;}
  finally {cleanup.busy=false;$('#confirm-session-clean').disabled=false;$('#cancel-session-clean').disabled=false;}
}

function updateComposer() {
  const busy = state.jobs.has(jobKey(state.sessionId));
  const taskLocked = state.tasks.some(task => task.session_id === state.sessionId && !['completed', 'cancelled'].includes(task.status));
  $('#send-button').disabled = !state.workspaceId || busy || state.pending || taskLocked || !$('#question').value.trim();
  $('#question').disabled = taskLocked;
  $('#question').placeholder = taskLocked ? '通过任务进度补充反馈，或暂停 / 继续任务…' : '向 Agent 提问，或描述你的电路需求…';
  $('#working').classList.toggle('hidden', !busy);
  $('#pending-notice').classList.toggle('hidden', !state.pending || busy || taskLocked);
  if (window.taskUI) window.taskUI.renderProgress();
}

// Drafts belong to a project and conversation for the lifetime of this tab.
const drafts = new Map();
function rememberDraft() {
  if (!state.workspaceId) return;
  const key = jobKey(state.sessionId);
  if ($('#question').value) drafts.set(key, $('#question').value);
  else drafts.delete(key);
}
function restoreDraft() {
  const field = $('#question');
  field.value = drafts.get(jobKey(state.sessionId)) || '';
  field.style.height = '';
  if (field.value) field.style.height = Math.min(field.scrollHeight, 180) + 'px';
}

async function selectSession(id, title, keepPreview = false) {
  const revision=++state.historyRevision;
  const workspaceId = state.workspaceId;
  const scrollArea = $('#conversation-scroll');
  const switching = id !== state.sessionId;
  if (switching) {
    rememberDraft();
    state.sessionId = id;
    updateComposer();
    state.messages = [];
    state.artifact = null;
    $('.workspace').classList.add('references-hidden');
    renderMessages();
  }
  restoreDraft();
  localStorage.setItem(sessionStorageKey(), id);
  if (workspaceId === 'default') localStorage.removeItem('eg-rag-session');
  $('#conversation-title').textContent = title || state.sessions.find((session) => session.session_id === id)?.title || '会话';
  setSidebar(false);
  showError(''); renderSessions();
  try {
    const history = await api('/api/sessions/' + encodeURIComponent(id));
    if (state.sessionId !== id || state.workspaceId !== workspaceId || revision!==state.historyRevision) return;
    state.messages = history.messages;
    state.pending = history.status === 'pending';
    const nearEnd = scrollArea.scrollHeight - scrollArea.clientHeight - scrollArea.scrollTop < 72;
    renderMessages(!keepPreview && (switching || nearEnd));
    const latest = [...state.messages].reverse().find((message) => message.evidence?.length);
    if (!keepPreview) {
      state.artifact = null;
      showReferences(latest ? referencesForMessage(latest) : [], null, false);
      $('.workspace').classList.add('references-hidden');
    }
    updateComposer();
  } catch (error) { if (state.sessionId === id && state.workspaceId === workspaceId&&revision===state.historyRevision) showError(error.message); }
}

function newChat() {
  state.historyRevision++;
  rememberDraft();
  state.artifact = null;
  state.sessionId = null;
  state.messages = [];
  state.pending = false;
  localStorage.removeItem(sessionStorageKey());
  if (state.workspaceId === 'default') localStorage.removeItem('eg-rag-session');
  $('#conversation-title').textContent = '新会话';
  restoreDraft();
  setSidebar(false);
  showError(''); renderSessions(); renderMessages(); showReferences([], null, false); updateComposer();
  $('.workspace').classList.add('references-hidden');
  $('#question').focus();
}

function applyBootstrap(data) {
  state.workspaceId = data.workspace.id;
  state.workspaces = data.workspaces;
  state.projectDirectory = data.workspace.directory;
  $('#project-folder').textContent = data.workspace.directory || '';
  $('#project-folder').classList.toggle('hidden', !data.workspace.directory);
  $('#vault-path').textContent = data.knowledge.vault;
  $('.workspace-name').textContent = data.workspace.name;
  document.title = `${data.workspace.name} · EG-RAG`;
  state.sessions = data.sessions;
  state.sessionManagement=Boolean(data.session_management);
  state.settings = data.settings;
  state.tasks = data.tasks || [];
  if (window.taskUI) window.taskUI.sync();
  $('#document-count').textContent = data.knowledge.documents;
  $('#knowledge-summary').textContent = `${data.knowledge.documents} 份资料 · ${data.knowledge.chunks} 个片段`;
  const configured=data.settings.has_api_key||data.settings.provider==='local';
  $('#connection-dot').classList.toggle('configured', configured);
  $('#connection-label').textContent = configured ? '模型服务已配置' : '等待配置 API';
  $('#model-label').textContent = data.settings.effective_model || 'DeepSeek';
  updateEffortControls(data.settings.reasoning_effort);
  renderSessions();
  for (const job of data.active_jobs) {
    state.jobs.set(jobKey(job.session_id, job.workspace_id), job.job_id);
    poll(job.session_id, job.job_id, job.workspace_id);
  }
}

async function refresh(workspaceId = state.workspaceId) {
  const data = await api('/api/bootstrap', undefined, workspaceId);
  if (workspaceId && state.workspaceId && workspaceId !== state.workspaceId) return;
  applyBootstrap(data);
}

async function restoreWorkspaceConversation() {
  let previous = localStorage.getItem(sessionStorageKey());
  if (!previous && state.workspaceId === 'default') previous = localStorage.getItem('eg-rag-session');
  if (previous && state.sessions.some((session) => session.session_id === previous)) {
    await selectSession(previous);
  } else {
    newChat();
  }
}

async function activateWorkspace(data) {
  rememberDraft();
  $('#question').value = '';
  state.workspaceId = null;
  state.sessionId = null;
  state.messages = [];
  state.pending = false;
  $('#source-dialog').close();
  $('#knowledge-query').value = '';
  renderMessages();
  showReferences([], null, false);
  showError('');
  applyBootstrap(data);
  restoreDraft();
  await restoreWorkspaceConversation();
}

async function sendMessage(event) {
  event.preventDefault();
  const question = $('#question').value.trim();
  if (!state.workspaceId || !question || state.jobs.has(jobKey(state.sessionId)) || state.pending) return;
  drafts.delete(jobKey(state.sessionId));
  if (!state.sessionId) {
    state.sessionId = crypto.randomUUID();
    localStorage.setItem(sessionStorageKey(), state.sessionId);
    state.sessions.unshift({ session_id: state.sessionId, title: question.slice(0, 80) });
    $('#conversation-title').textContent = question.slice(0, 80);
  }
  const id = state.sessionId;
  const workspaceId = state.workspaceId;
  const key = jobKey(id, workspaceId);
  state.messages.push({ role: 'user', content: question });
  state.jobs.set(key, 'submitting');
  $('#question').value = '';
  $('#question').style.height = '';
  showError(''); renderMessages(); renderSessions(); updateComposer();
  try {
    const job = await api('/api/messages', { session_id: id, question }, workspaceId);
    state.jobs.set(key, job.job_id);
    poll(id, job.job_id, workspaceId);
  } catch (error) {
    state.jobs.delete(key);
    if (state.sessionId === id && state.workspaceId === workspaceId) { showError(error.message); updateComposer(); }
  }
}

async function poll(id, jobId, workspaceId) {
  if (state.polling.has(jobId)) return;
  state.polling.add(jobId);
  const key = jobKey(id, workspaceId);
  const active = () => state.sessionId === id && state.workspaceId === workspaceId;
  const update = text => {
    if (text) state.previews.set(key, text);
    else state.previews.delete(key);
    if (active()) renderReplyPreview(text);
  };
  const path = '/api/jobs/' + encodeURIComponent(jobId);
  const showProgress = job => {
    if (active()) $('#working-label').textContent = job.phase;
    if (job.status === 'completed') return;
    if ((job.preview || '') !== (state.previews.get(key) || '')) update(job.preview);
  };
  try {
    let job = await streamJob(path, workspaceId, showProgress);
    while (!job) {
      const snapshot = await api(path, undefined, workspaceId);
      showProgress(snapshot);
      if (['completed', 'failed'].includes(snapshot.status)) job = snapshot;
      else await new Promise(resolve => setTimeout(resolve, 750));
    }
    if (job.status === 'failed') update('');
    state.previews.delete(key);
    state.jobs.delete(key);
    if (state.workspaceId === workspaceId) {
      await refresh(workspaceId);
      if (active()) {
        await selectSession(id);
        if (job.status === 'failed') showError(job.error);
        updateComposer();
      }
    }
  } catch (error) {
    update('');
    state.jobs.delete(key);
    if (active()) { showError(error.message); updateComposer(); }
  } finally { state.polling.delete(jobId); }
}

function streamJob(path, workspaceId, onProgress) {
  if (!('EventSource' in window)) return Promise.resolve(null);
  return new Promise(resolve => {
    const address = new URL(path + '/stream', location.origin);
    address.searchParams.set('workspace_id', workspaceId);
    const stream = new EventSource(address);
    const finish = job => { stream.close(); resolve(job); };
    stream.onmessage = event => {
      try {
        const job = JSON.parse(event.data);
        onProgress(job);
        if (['completed', 'failed'].includes(job.status)) finish(job);
      } catch { finish(null); }
    };
    stream.onerror = () => finish(null);
  });
}

function settingsProvider(choice,base,previous={}) {
  if(choice==='local') return 'local';
  try {
    const target=new URL(base);
    if(target.hostname==='api.deepseek.com') return 'deepseek';
    if(previous.provider==='deepseek'&&target.origin===new URL(previous.api_base).origin) return 'deepseek';
  } catch (_) {}
  return 'openai_compatible';
}

function fillSettingsType(kind) {
  const draft=state.settingsDrafts[kind]||{};
  state.dialogModelType=kind;
  $('#model-provider').value=kind;
  $('#api-base').value=draft.api_base||(kind==='local'?'http://localhost:11434/v1':'');
  $('#api-model').value=draft.model||'';
  $('#api-key').value=draft.api_key||'';
  $('#api-key').placeholder=draft.has_api_key?'已配置密钥，留空保留':'填写 API Key';
  $('#model-key-field').hidden=kind==='local';
  $('#model-address-label').textContent=kind==='local'?'本地服务地址':'API 地址';
  $('#model-name-label').textContent=kind==='local'?'本地模型名称':'模型名称';
}

function settingsPayload() {
  const kind=$('#model-provider').value,draft=state.settingsDrafts[kind]||{};
  return {api_base:$('#api-base').value.trim(),model:$('#api-model').value.trim(),
    provider:settingsProvider(kind,$('#api-base').value.trim(),draft.original||draft),
    api_key:kind==='local'?'':$('#api-key').value,
    ...(draft.profile_id?{profile_id:draft.profile_id}:{new_profile_name:kind==='local'?'本地模型':'其他模型'})};
}

function openSettings() {
  const kind=state.settings.provider==='local'?'local':'other';
  state.settingsDrafts=Object.fromEntries(Object.entries(state.settings.model_categories||{}).map(([key,value])=>
    [key,value?{...value,original:{provider:value.provider,api_base:value.api_base}}:null]));
  state.settingsDrafts[kind]||={...state.settings,profile_id:state.settings.active_model_profile||'default'};
  fillSettingsType(kind);
  $('#settings-result').classList.add('hidden');
  $('#save-settings').disabled=!state.settings.model_categories;
  if(!state.settings.model_categories) {
    $('#settings-result').textContent='请重启 Agent 后使用新版模型设置。';
    $('#settings-result').classList.remove('hidden');
  }
  $('#settings-dialog').showModal();
}

function setEffortRange(control, effort) {
  const found = EFFORTS.indexOf(effort);
  const index = found >= 0 ? found : 1;
  control.value = index;
  control.style.setProperty('--range-progress', `${index * 50}%`);
  control.setAttribute('aria-valuetext', EFFORT_LABELS[index]);
}

function updateEffortControls(effort) {
  setEffortRange($('#reasoning-range'), effort);
  const label = EFFORT_LABELS[Number($('#reasoning-range').value)];
  $('#reasoning-label').textContent = label;
  $('#reasoning-value').textContent = label;
  $('#reasoning-range').disabled=Boolean(state.settings.provider&&state.settings.provider!=='deepseek');
  $('#reasoning-range').title=state.settings.provider&&state.settings.provider!=='deepseek'?'此服务使用自身推理配置':'Reasoning effort';
}

async function commitEffort(effort) {
  $('#reasoning-range').disabled = true;
  $('#reasoning-trigger').disabled = true;
  updateEffortControls(effort);
  try {
    state.settings = await api('/api/settings', { reasoning_effort: effort });
  } catch (error) {
    updateEffortControls(state.settings.reasoning_effort);
    toast(error.message);
  } finally {
    $('#reasoning-range').disabled = false;
    $('#reasoning-trigger').disabled = false;
  }
}

async function saveSettings(check = false) {
  if (!$('#settings-form').reportValidity()) return;
  const result = $('#settings-result');
  const save = $('#save-settings');

  save.disabled = true;
  result.classList.remove('hidden', 'error');
  result.textContent = check ? '正在保存并连接模型服务…' : '正在保存…';
  try {
    state.settings = await api('/api/settings', settingsPayload());
    $('#api-key').value = '';
    $('#api-key').placeholder = '已配置密钥，留空保留';
    await refresh();
    if (check) {
      const response = await api('/api/connection', {});
      result.textContent = `连接成功 · ${response.elapsed_seconds} 秒`;
      $('#connection-label').textContent = '连接正常';
    } else { result.textContent = '设置已保存，下一次请求即生效。'; }
  } catch (error) { result.classList.add('error'); result.textContent = error.message; }
  finally { save.disabled = false; }
}

$('#composer').onsubmit = sendMessage;
$('#question').oninput = () => {
  rememberDraft();
  $('#question').style.height = 'auto';
  $('#question').style.height = Math.min($('#question').scrollHeight, 180) + 'px';
  updateComposer();
};
$('#question').onkeydown = (event) => {
  if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) { event.preventDefault(); $('#composer').requestSubmit(); }
};
$('#new-chat').onclick = newChat;
$('#session-filter').oninput = renderSessions;
$('#clean-sessions').onclick=()=>openSessionCleanup();
$('#session-clean-form').onsubmit=event=>{event.preventDefault();confirmSessionCleanup();};
$('#cancel-session-clean').onclick=()=>$('#session-clean-dialog').close();
$('#session-clean-dialog').oncancel=event=>{if(state.sessionCleanup?.busy) event.preventDefault();};
$('#settings-button').onclick = openSettings;
$('#model-provider').onchange=()=>{
  const kind=state.dialogModelType;
  state.settingsDrafts[kind]={...state.settingsDrafts[kind],api_base:$('#api-base').value,model:$('#api-model').value,api_key:$('#api-key').value};
  fillSettingsType($('#model-provider').value);
};
$('#close-settings').onclick = () => $('#settings-dialog').close();
$('#close-source').onclick = () => $('#source-dialog').close();
$('#settings-form').onsubmit = (event) => { event.preventDefault(); saveSettings(); };
$('#reasoning-trigger').onclick = () => {
  const opening = $('#reasoning-popover').classList.contains('hidden');
  $('#reasoning-popover').classList.toggle('hidden', !opening);
  $('#reasoning-trigger').setAttribute('aria-expanded', String(opening));
  if (opening) $('#reasoning-range').focus();
};
$('#reasoning-range').oninput = () => {
  const index = Number($('#reasoning-range').value);
  setEffortRange($('#reasoning-range'), EFFORTS[index]);
  $('#reasoning-value').textContent = EFFORT_LABELS[index];
};
$('#reasoning-range').onchange = () => commitEffort(EFFORTS[Number($('#reasoning-range').value)]);
document.querySelectorAll('[data-effort]').forEach((button) => {
  button.onclick = () => commitEffort(button.dataset.effort);
});
document.addEventListener('click', (event) => {
  if (!event.target.closest('.reasoning-control')) {
    $('#reasoning-popover').classList.add('hidden');
    $('#reasoning-trigger').setAttribute('aria-expanded', 'false');
  }
});
$('#project-folder').onclick = async () => {
  try { await navigator.clipboard.writeText(state.projectDirectory); toast('已复制项目文件夹路径'); }
  catch { toast('请选中项目文件夹路径后复制。'); }
};
$('#close-workspace').onclick = () => $('#workspace-dialog').close();
$('#projects-button').onclick = () => {
  const list = $('#project-list'); list.replaceChildren();
  for (const workspace of state.workspaces) {
    const button = element('button', 'project-choice', workspace.name);
    button.type = 'button'; button.setAttribute('aria-pressed', String(workspace.id === state.workspaceId));
    button.onclick = async () => {
      try { await activateWorkspace(await api('/api/workspaces/select', { workspace_id: workspace.id })); $('#workspace-dialog').close(); }
      catch (error) { toast(error.message); }
    };
    list.append(button);
  }
  $('#workspace-result').classList.add('hidden');
  $('#workspace-dialog').showModal();
};
$('#workspace-form').onsubmit = async (event) => {
  event.preventDefault();
  const button = $('#save-workspace');
  button.disabled = true;
  try {
    const data = await api('/api/workspaces', {
      name: $('#workspace-name').value.trim(),
      directory: $('#workspace-path').value.trim(),
    });
    await activateWorkspace(data);
    $('#workspace-dialog').close();
    toast('项目已创建');
  } catch (error) {
    $('#workspace-result').textContent = error.message;
    $('#workspace-result').classList.remove('hidden');
  } finally { button.disabled = false; }
};
function closePanel() {
  $('.workspace').classList.add('references-hidden');
  syncPreviewFocus();
  const opener = panelOpener;
  panelOpener = null;
  const visibleOpener = opener?.isConnected && opener !== document.body &&
    !$('#reference-panel').contains(opener) && opener.getClientRects().length;
  (visibleOpener ? opener : $('#files-toggle')).focus({preventScroll:true});
}
function syncPreviewFocus() {
  const panel = $('#reference-panel');
  const overlay = previewOverlay.matches && !$('.workspace').classList.contains('references-hidden');
  $('.main').inert = overlay;
  $('#sidebar').inert = overlay;
  if (overlay) {
    panel.setAttribute('role', 'dialog');
    panel.setAttribute('aria-modal', 'true');
    if (!panel.contains(document.activeElement) && !document.querySelector('dialog[open]')) {
      $('#close-references').focus({preventScroll:true});
    }
  } else {
    panel.removeAttribute('role');
    panel.removeAttribute('aria-modal');
  }
}
$('#files-toggle').onclick = () => {
  if ($('.workspace').matches('.file-preview-open:not(.references-hidden)')) closePanel();
  else $('#panel-files-tab').click();
};
$('#close-references').onclick = closePanel;
$('#preview-backdrop').onclick = closePanel;
const mobileSidebar = window.matchMedia('(max-width:760px)');
const desktopPreference = 'eg-rag-sidebar-collapsed';
let desktopCollapsed = false;
try { desktopCollapsed = localStorage.getItem(desktopPreference) === '1'; } catch {}
function syncSidebar() {
  const collapsed = !mobileSidebar.matches && desktopCollapsed;
  $('.workspace').classList.toggle('sidebar-collapsed', collapsed);
  const visible = mobileSidebar.matches ? $('#sidebar').classList.contains('open') : !collapsed;
  const toggle = $('#menu-button');
  toggle.setAttribute('aria-expanded', String(visible));
  toggle.title = visible ? '收起会话列表' : '展开会话列表';
  toggle.setAttribute('aria-label', toggle.title);
}
function setSidebar(open, restoreFocus = false) {
  $('#sidebar').classList.toggle('open', open);
  document.body.classList.toggle('sidebar-open', open);
  syncSidebar();
  if (open) $('#close-sidebar').focus();
  else if (restoreFocus) $('#menu-button').focus();
}
$('#menu-button').onclick = () => {
  if (mobileSidebar.matches) return setSidebar(!$('#sidebar').classList.contains('open'));
  desktopCollapsed = !desktopCollapsed;
  try { localStorage.setItem(desktopPreference, desktopCollapsed ? '1' : '0'); } catch {}
  syncSidebar();
};
$('#sidebar-backdrop').onclick = () => setSidebar(false, true);
$('#close-sidebar').onclick = () => setSidebar(false, true);
mobileSidebar.addEventListener('change', () => setSidebar(false));
syncSidebar();
$('#library-button').onclick = async () => {
  setSidebar(false);
  try { await api('/api/obsidian/open', {}); toast('已请求在 Obsidian 打开知识库'); }
  catch (error) {
    setPanelMode('references');
    toast(error.message);
  }
};
$('#copy-vault-path').onclick = async () => {
  try {
    await navigator.clipboard.writeText($('#vault-path').textContent);
    toast('已复制 Obsidian 文件夹路径');
  } catch {
    toast('请选中文件夹路径后复制。');
  }
};
$('#knowledge-search').onsubmit = async (event) => {
  event.preventDefault();
  const query = $('#knowledge-query').value.trim();
  if (!query) return;
  try { showReferences(expandedEvidence(await api('/api/search?q=' + encodeURIComponent(query)))); $('#panel-title').textContent = '知识库检索'; }
  catch (error) { toast(error.message); }
};
$('#reindex-button').onclick = async () => {
  $('#reindex-button').disabled = true;
  try { const result = await api('/api/index', {}); await refresh(); toast(`已同步 ${result.documents} 份资料`); }
  catch (error) { toast(error.message); }
  finally { $('#reindex-button').disabled = false; }
};
$('#resume-button').onclick = async () => {
  const id = state.sessionId;
  const workspaceId = state.workspaceId;
  if (!id || state.jobs.has(jobKey(id))) return;
  try {
    const job = await api('/api/resume', { session_id: id });
    state.jobs.set(jobKey(id, workspaceId), job.job_id);
    updateComposer();
    showError('');
    poll(id, job.job_id, workspaceId);
  }
  catch (error) { showError(error.message); }
};
document.querySelectorAll('[data-prompt]').forEach((button) => {
  button.onclick = () => { $('#question').value = button.dataset.prompt; $('#question').focus(); $('#question').oninput(); };
});
document.addEventListener('keydown', (event) => {
  if (event.isComposing || document.querySelector('dialog[open]')) return;
  const drawer = $('#reference-panel').matches('[aria-modal="true"]') ? $('#reference-panel') : $('#sidebar.open');
  if (event.key === 'Tab' && drawer) {
    const items = [...drawer.querySelectorAll('button, a[href], input, summary, iframe, [tabindex="0"]')]
      .filter(node => !node.disabled && node.getClientRects().length);
    const first = items[0], last = items[items.length - 1];
    if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus(); }
    else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); }
  }
  if (event.key === 'Escape') {
    if ($('#sidebar').classList.contains('open')) setSidebar(false, true);
    else if (!$('#reasoning-popover').classList.contains('hidden')) {
      $('#reasoning-popover').classList.add('hidden');
      $('#reasoning-trigger').setAttribute('aria-expanded', 'false');
      $('#reasoning-trigger').focus();
    } else if (!$('.workspace').classList.contains('references-hidden')) closePanel();
  }
  if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'k') { event.preventDefault(); newChat(); }
});

(async () => {
  if (innerWidth < 1190) $('.workspace').classList.add('references-hidden');
  try {
    await refresh();
    await restoreWorkspaceConversation();
    updateComposer();
  } catch (error) { showError(error.message); }
})();

$('#panel-references-tab').onclick = () => showReferences(state.evidence);
$('#panel-files-tab').onclick = () => {
  const design = state.artifact?.design || [...state.messages].reverse().flatMap(message => [...(message.designs || [])].reverse())[0];
  if (design) openDesignFile(design, state.artifact?.key || (design.kind === 'kicad_revision' ? 'schematic' :
    ['tmp117_pcb', 'topology_pcb'].includes(design.kind) ? 'pcb_top' : 'preview'));
  else { setPanelMode('files'); $('#artifact-title').textContent = '生成文件'; $('#artifact-files').replaceChildren(); $('#artifact-toolbar').replaceChildren(); $('#artifact-content').replaceChildren(element('p','task-muted','本会话尚未生成文件')); }
};

/* Local layout preferences; no server settings or model calls. */
(() => {
  const defaults = {left:246, right:340};
  const widths = {...defaults};
  const root = document.documentElement;
  const workspace = document.querySelector('.workspace');
  const handles = {left:document.querySelector('#left-resizer'), right:document.querySelector('#right-resizer')};
  try {
    const saved = JSON.parse(localStorage.getItem('eg-rag-panel-widths'));
    for (const side of ['left','right']) if (Number.isFinite(saved?.[side])) widths[side] = Math.max(side === 'left' ? 180 : 280, Math.min(saved[side], side === 'left' ? 360 : 640));
  } catch { /* Storage can be disabled. */ }
  function bounds(side) {
    const size = workspace.getBoundingClientRect().width;
    const other = side === 'left' ? (innerWidth > 1190 && !workspace.classList.contains('references-hidden') ? widths.right : 0) : workspace.classList.contains('sidebar-collapsed') ? 0 : widths.left;
    return {min:side === 'left' ? 180 : 280,
      max:Math.max(side === 'left' ? 180 : 280, Math.min(side === 'left' ? 360 : 640, size - other - 420))};
  }
  function render() {
    syncPreviewFocus();
    const filesOpen = workspace.matches('.file-preview-open:not(.references-hidden)');
    $('#files-toggle').setAttribute('aria-expanded', String(filesOpen));
    $('#files-toggle').setAttribute('aria-label', filesOpen ? '收起生成文件' : '打开生成文件');
    for (const side of ['left','right']) {
      const range = bounds(side);
      const visible = Math.round(Math.max(range.min, Math.min(widths[side], range.max)));
      root.style.setProperty(`--${side}-panel-width`, visible + 'px');
      handles[side].setAttribute('aria-valuemin', range.min);
      handles[side].setAttribute('aria-valuemax', range.max);
      handles[side].setAttribute('aria-valuenow', visible);
    }
  }
  function save() { try { localStorage.setItem('eg-rag-panel-widths', JSON.stringify(widths)); } catch {} }
  function set(side, value) {
    const range = bounds(side); widths[side] = Math.max(range.min, Math.min(value, range.max)); render();
  }
  for (const side of ['left','right']) {
    const handle = handles[side]; let drag = null;
    handle.onpointerdown = event => {
      if (event.button !== 0 || innerWidth <= 760) return;
      event.preventDefault(); handle.focus();
      drag = {x:event.clientX, width:Number(handle.getAttribute('aria-valuenow'))};
      handle.setPointerCapture(event.pointerId); root.classList.add('resizing-panels');
    };
    handle.onpointermove = event => { if (drag) set(side, drag.width + (event.clientX-drag.x)*(side === 'left' ? 1 : -1)); };
    const stop = () => { if (!drag) return; drag = null; root.classList.remove('resizing-panels'); save(); };
    handle.onpointerup = handle.onpointercancel = handle.onlostpointercapture = stop;
    handle.ondblclick = () => { set(side, defaults[side]); save(); };
    handle.onkeydown = event => {
      if (!['ArrowLeft','ArrowRight','Home','End'].includes(event.key)) return;
      event.preventDefault(); const range = bounds(side);
      const value = event.key === 'Home' ? range.min : event.key === 'End' ? range.max :
        Number(handle.getAttribute('aria-valuenow')) + (event.key === 'ArrowRight' ? 16 : -16)*(side === 'left' ? 1 : -1);
      set(side,value); save();
    };
  }
  new MutationObserver(render).observe(workspace,{attributes:true,attributeFilter:['class']});
  window.addEventListener('resize',render); window.addEventListener('blur',() => {
    for (const handle of Object.values(handles)) handle.onpointercancel();
  });
  render();
})();
