/* Run shipped HTML/CSS/JS in headless Edge using an isolated origin and mock API. */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const os = require('node:os');
const http = require('node:http');
const {spawn} = require('node:child_process');
const web = path.resolve(__dirname, '../eg_rag/web');
const browser = process.env.EDGE_BINARY || 'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe';
const html = fs.readFileSync(path.join(web,'index.html'),'utf8');
async function exercise() {
  const wait = ms => new Promise(resolve => setTimeout(resolve,ms));
  const button = id => document.getElementById(id);
  const check = (ok, reason) => { if (!ok) throw Error(reason); };
    const mobile = ['?mobile','?compact'].includes(location.search);
  try {
    while (!state.workspaceId) await wait(20);
    check(innerWidth === Number(window.frameElement.width), 'exact CSS viewport width');
    check(mobile === matchMedia('(max-width:760px)').matches, 'breakpoint');
    const prompt = document.querySelector('[data-prompt]');
    prompt.click();
    check(document.activeElement === button('question') && button('question').value === prompt.dataset.prompt &&
      !button('send-button').disabled, 'suggestion prepares an editable message');
    if (mobile) {
      for (const id of ['menu-button','files-toggle','send-button','reasoning-trigger']) {
        const target = button(id).getBoundingClientRect();
        check(target.width >= 44 && target.height >= 44, id + ' touch target');
      }
    }
    button('menu-button').click();
    check(mobile === (getComputedStyle(button('sidebar')).display !== 'none'), 'sidebar toggle');
    if (mobile) button('sidebar-backdrop').click();
    else button('menu-button').click();
    button('question').value='unsent new';
    button('question').dispatchEvent(new Event('input'));
    await selectSession('first');
    check(button('question').value === '', 'draft leaked into history');
    button('question').value='unsent history';
    button('question').dispatchEvent(new Event('input'));
    button('new-chat').click();
    check(button('question').value === 'unsent new', 'new draft lost');
    await selectSession('first');
    check(button('question').value === 'unsent history', 'history draft lost');
    button('files-toggle').focus(); button('files-toggle').click();
    await wait(20);
    check(getComputedStyle(button('reference-panel')).display !== 'none','preview missing');
    if (innerWidth <= 1190) {
      check(getComputedStyle(button('preview-backdrop')).display !== 'none','preview backdrop missing');
      check(document.querySelector('main').inert && document.activeElement === button('close-references'),
        'overlay owns keyboard focus');
      button('artifact-content').focus();
      document.activeElement.dispatchEvent(new KeyboardEvent('keydown',{key:'Tab',bubbles:true,cancelable:true}));
      const first = mobile ? button('close-references') : button('right-resizer');
      check(document.activeElement === first, 'preview keyboard wrap');
      button('preview-backdrop').click();
    } else button('files-toggle').click();
    check(getComputedStyle(button('reference-panel')).display === 'none','preview did not close');
    check(!document.querySelector('main').inert && document.activeElement === button('files-toggle'),
      'closing preview restores focus');
    const revision = designCard({design_id:'rerouted', title:'两页接线板', kind:'kicad_revision',
      status:'verified', files:[{key:'comparison', label:'网表核验报告'}]});
    button('messages').append(revision);
    [...revision.querySelectorAll('button')].find(node => node.textContent === '改线差异').click();
    for(let i=0;i<50 && !button('artifact-content').querySelector('table');i++) await wait(10);
    const diff = button('artifact-content');
    check(diff.querySelector('tbody tr')?.textContent === 'TP3.1/Signals/A/Signals/B', 'actual pin/net delta');
    check(diff.textContent.includes('过孔 1 → 2') && diff.textContent.includes('未选中网络的铜箔核对一致'),
      'board change audit');
    const design = {design_id:'graph',title:'双通道',kind:'topology_pcb',status:'verified',circuit_ir:{version:1},
      files:[{key:'ir',label:'Circuit IR'},{key:'selection',label:'芯片采购'}],
      electrical:{rail_sources:{P:'external'}},fact_sources:{manuals:{U1:{functions:{1:'OUT'}}}}};
    const card = designCard(design);
    check([...card.querySelectorAll('button')].some(b=>b.textContent==='引脚与网络'),'IR action missing');
    await openDesignFile(design,'ir');
    check(diff.textContent.includes('P · 3.3 V · 外部供电') && diff.textContent.includes('U1.1OUTSIG') &&
      diff.textContent.includes('未连接') && diff.scrollWidth<=diff.clientWidth+2,'Circuit IR readback');
    await openDesignFile(design,'selection');
    check(diff.textContent.includes('需要 2 件'),'IR purchase display');
    const failure = document.createElement('section');
    renderNetlistChanges(failure,{passed:false,changed_pins:[{pin:'TP5.1',before:'B',after:'B',expected:'A'}]});
    check(failure.textContent.includes('引脚连接相同') && failure.textContent.includes('预期为 A') &&
      failure.textContent.includes('未通过'), 'unfulfilled plan is not counted as an actual move');
    button('close-references').click();
    revision.remove();
    check(document.documentElement.scrollWidth <= innerWidth,'horizontal overflow');
    check(!document.querySelector('#tasks-dialog > h3'),'removed task heading');
    check(Boolean(button('task-list')),'task records preserved');
    openSettings();
    check([...button('model-provider').options].map(o=>o.textContent).join('/')==='其他模型/本地模型','two model categories');
    check(!button('model-profile')&&!button('new-model-profile')&&!button('model-tools'),'removed extra settings');
    check(button('model-provider').value==='other','legacy API category');
    check(settingsProvider('other','https://api.deepseek.com',{})==='deepseek','DeepSeek protocol retained');
    check(settingsProvider('other','https://example.com/v1',{})==='openai_compatible','generic API protocol');
    check(settingsProvider('local','http://localhost:11434/v1',{})==='local','local protocol');
    button('model-provider').value='local';button('model-provider').dispatchEvent(new Event('change'));
    check(button('api-model').value==='local-fixture','local model referenced');
    check(button('model-key-field').hidden,'local key hidden');
    check(settingsPayload().profile_id==='local','local config retained');
    button('model-provider').value='other';button('model-provider').dispatchEvent(new Event('change'));
    check(button('api-base').value==='https://api.deepseek.com','API values restored');
    check(settingsPayload().provider==='deepseek','DS protocol restored');
    check(!('supports_tools' in settingsPayload()),'tool control removed');
    button('close-settings').click();
    check(!button('memory-button') && !button('memory-dialog'), 'no separate memory UI');
    check(!button('cleanup-memory-option'), 'session cleanup has no memory controls');
    renderReplyPreview('第一段 <img src=x onerror=alert(1)>');
    check(button('reply-preview').lastElementChild.textContent.startsWith('第一段'), 'model text preview shown');
    check(!button('reply-preview').querySelector('img'), 'preview renders as text');
    renderReplyPreview('');
    check(!button('reply-preview'), 'tool phase clears preview');
    openSessionCleanup('delete','first','历史');
    check(button('session-clean-dialog').open,'delete confirmation visible');
    check(button('session-clean-description').textContent.includes('不可撤销'),'delete consequence shown');
    button('cancel-session-clean').click();
    check(state.sessions.length===1,'cancel keeps history');
    const originalApi=api;let resolveStale;
    api=(address,...args)=>address==='/api/sessions/first'?new Promise(resolve=>{resolveStale=resolve;}):originalApi(address,...args);
    const pendingHistory=selectSession('first');
    openSessionCleanup('clear','first');await confirmSessionCleanup();
    check(state.sessionId==='first'&&state.messages.length===0,'clear keeps thread with empty history');
    resolveStale({messages:[{role:'assistant',content:'stale history'}],status:'completed'});await pendingHistory;
    check(state.messages.length===0,'stale history must not restore cleared messages');
    api=originalApi;
    openSessionCleanup('delete','first','历史');await confirmSessionCleanup();
    check(state.sessionId===null&&state.sessions.length===0,'delete returns to new chat');
    check(localStorage.getItem(sessionStorageKey())===null,'deleted selection forgotten');
    parent.document.body.dataset.viewport=innerWidth+'×'+innerHeight;
    parent.document.body.dataset.result='passed';
  } catch (error) { parent.document.body.dataset.result=error.message; }
}
async function run() {
  const server = http.createServer((req,res) => {
    const url = new URL(req.url,'http://localhost');
    if (url.pathname === '/viewport') {
      const width = Number(url.searchParams.get('width'));
      const mode = encodeURIComponent(url.searchParams.get('mode'));
      res.setHeader('Content-Type','text/html; charset=utf-8');
      return res.end('<!doctype html><body style="margin:0"><iframe title="工作区" width="'+width+
        '" height="773" style="border:0" src="/?'+mode+'"></iframe></body>');
    }
    if (url.pathname.startsWith('/api/')) {
      if(url.pathname.startsWith('/api/designs/graph/files/')) {
        res.setHeader('Content-Type','application/json');
        return res.end(JSON.stringify(url.pathname.endsWith('/ir') ?
          {rails:[{net:'P',v:3.3}],parts:[{ref:'U1',value:'AMP',pins:['SIG','NC']}]} :
          {purchase:{AMP:{mpn:'AMP',required:2,buy:2,unit:1,total:2,code:'C1',stock:20,checked:'today'}}}));
      }
      if(url.pathname === '/api/designs/rerouted/files/comparison') {
        res.setHeader('Content-Type','application/json');
        return res.end(JSON.stringify({passed:true,changed_pins:[
          {pin:'TP3.1',before:'/Signals/A',after:'/Signals/B',expected:'/Signals/B'}],
          routing:{unchanged_copper:true,selected:{'/Signals/B':{geometry_changed:true,
            before:{segments:2,vias:1},after:{segments:5,vias:2}}}}}));
      }
      if(url.pathname==='/api/sessions/manage') {
        let body='';req.on('data',chunk=>{body+=chunk;});req.on('end',()=>{
          const value=JSON.parse(body);
          res.setHeader('Content-Type','application/json');
          res.end(JSON.stringify({changed:[value.session_id||'first'],skipped:[],sessions:value.action==='clear'?[{session_id:'first',title:'历史'}]:[],workspace_id:'default'}));
        });return;
      }
      const payload = url.pathname === '/api/bootstrap' ? {
        workspace:{id:'default',name:'演示',directory:''}, workspaces:[],session_management:true,settings:{provider:'deepseek',api_base:'https://api.deepseek.com',model:'demo',active_model_profile:'default',
          model_categories:{other:{profile_id:'default',provider:'deepseek',api_base:'https://api.deepseek.com',model:'demo',has_api_key:true},
            local:{profile_id:'local',provider:'local',api_base:'http://localhost:11434/v1',model:'local-fixture'}}},tasks:[],active_jobs:[],
        sessions:[{session_id:'first',title:'历史'}],knowledge:{vault:'notes',documents:3,chunks:6}
      } : {messages:[],status:'completed'};
      res.setHeader('Content-Type','application/json');return res.end(JSON.stringify(payload));
    }
    if (url.pathname === '/') {
      res.setHeader('Content-Type','text/html; charset=utf-8');
      return res.end(html.replace('</body>', '<script>window.addEventListener("load",'+exercise.toString()+')</script></body>'));
    }
    const name=url.pathname.slice(1);
    if (!['app.js','tasks.js','monitor.js','style.css'].includes(name)) {res.statusCode=404;return res.end();}
    res.setHeader('Content-Type',name.endsWith('.css')?'text/css':'text/javascript');
    res.end(fs.readFileSync(path.join(web,name)));
  });
  await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));
  try {
    for (const [width,mode] of [[1340,'desktop'],[1190,'overlay-edge'],[1000,'tablet'],[477,'mobile'],[375,'compact']]) {
      const profile=fs.mkdtempSync(path.join(os.tmpdir(),'eg-ui-'));
      try {
        const child=spawn(browser,['--headless','--disable-gpu','--disable-extensions','--no-first-run',
          '--user-data-dir='+profile,'--window-size='+width+',800','--virtual-time-budget=5000','--dump-dom',
          'http://127.0.0.1:'+server.address().port+'/viewport?width='+width+'&mode='+mode],{windowsHide:true,stdio:['ignore','pipe','pipe']});
        let output='',errors='';child.stdout.on('data',chunk=>{output+=chunk.toString();});
        child.stderr.on('data',chunk=>{errors+=chunk.toString();});
        await new Promise((resolve,reject)=>{child.on('error',reject);child.on('close',code=>code===0?resolve():reject(Error('Edge exit '+code)));});
        const result=/<body[^>]*data-result="([^"]*)"/.exec(output)?.[1];
        if(result!=='passed') {
          const debug=path.resolve(__dirname,'../runtime/ui-checks');fs.mkdirSync(debug,{recursive:true});
          fs.writeFileSync(path.join(debug,mode+'.html'),output);
          fs.writeFileSync(path.join(debug,mode+'.stderr.log'),errors);
        }
        assert.equal(result,'passed',mode+' layout');
        console.log(mode+' browser flow passed', /data-viewport="([^"]*)"/.exec(output)?.[1]);
      } finally {
        const target=path.resolve(profile), temporary=path.resolve(os.tmpdir())+path.sep;
        if (!target.startsWith(temporary)||!path.basename(target).startsWith('eg-ui-')) throw Error('Unexpected browser profile path');
        try {fs.rmSync(target,{recursive:true,force:true,maxRetries:8,retryDelay:200});}
        catch(error) {
          // Edge may retain a Windows file lock after the headless parent exits.
          if (!['EPERM','EBUSY'].includes(error.code)) throw error;
          console.warn('Retained locked temporary Edge profile; layout assertions completed.');
        }
      }
    }
  } finally {server.close();}
}
run().catch(error=>{console.error(error);process.exitCode=1;});
