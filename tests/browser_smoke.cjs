// Run explicitly with Node 22+ and MAA_TEST_CHROME pointing at a Chrome executable.
// The browser uses a new temporary profile and CDP pipes, never a running browser.
// No HTTP server: Fetch intercepts the entire origin, including scripts and mocks.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const os = require('node:os');
const {spawn} = require('node:child_process');
const {once} = require('node:events');

const chrome = process.env.MAA_TEST_CHROME;
assert.ok(chrome && path.isAbsolute(chrome) && fs.statSync(chrome).isFile(), 'Set MAA_TEST_CHROME to an absolute Chrome path');
const root = path.resolve(__dirname, '../web');
const origin = 'http://127.0.0.1:49195';
const prefix = path.join(os.tmpdir(), 'maa-web-browser-');
const profile = fs.mkdtempSync(prefix);
const browser = spawn(chrome, [
  '--headless=new', `--user-data-dir=${profile}`, '--remote-debugging-pipe', '--no-first-run',
  '--disable-background-networking', '--disable-sync', '--no-default-browser-check', '--disable-extensions',
  '--disable-default-apps', '--disable-component-update', '--disable-domain-reliability', '--disable-breakpad',
  '--disable-features=MediaRouter,OptimizationHints,Translate', '--disable-client-side-phishing-detection',
  '--host-resolver-rules=MAP * ~NOTFOUND', '--proxy-server=127.0.0.1:9', '--proxy-bypass-list=<-loopback>',
  '--metrics-recording-only', '--no-pings', '--disable-gpu', 'about:blank'
], {windowsHide: true, stdio: ['ignore', 'ignore', 'ignore', 'pipe', 'pipe']});
const closed = once(browser, 'exit');
const pending = new Map(), errors = [], requests = new Set();
let seq = 0, remaining = '', sessionId;
function send(method, params = {}, session = sessionId) {
  const id = ++seq;
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => { pending.delete(id); reject(Error('Timeout: ' + method)); }, 15000);
    pending.set(id, response => {
      clearTimeout(timer);
      if (response.error) reject(Error(method + ': ' + response.error.message));
      else resolve(response.result);
    });
    browser.stdio[3].write(JSON.stringify({id, method, params, sessionId:session || undefined}) + '\0');
  });
}
const tasks = ['StartUp', 'Recruit', 'Infrast', 'Fight', 'Mall', 'Award', 'Roguelike', 'Reclamation'].map(type => ({
  id:type.toLowerCase(), type, name:type, enabled:false,
  params:type === 'Fight' ? {stage:'', series:1, weekly_schedule:true, weekly_plan:{'0':['1-7']}, drop_count:3} : {}
}));
const fixture = {name:'offline', adb:{address:'emulator.invalid:5555',client_type:'Official'}, tasks};
function mockApi(url, request) {
  const query = url.pathname.slice(5);
  if (request.method !== 'GET') {
    if (query === 'profiles/offline' && request.method === 'PUT') return JSON.parse(request.postData);
    throw Error('Unexpected operation: ' + request.method + ' ' + query);
  }
  const data = {
    profiles:{profiles:['offline']}, 'profiles/offline':fixture,
    status:{state:'Idle',appended_tasks:0,total_tasks:0}, 'adb/devices':{available:false},
    'logs/cards':{cards:[]}, 'scheduler/history':[], scheduler:{slots:[],enabled:false},
    'post-action':{type:'none'}, 'runner/config':{task_timeout_minutes:0},
    'tools/state':{depot:{items:[{itemId:'30011',itemName:'源岩',count:23}],synced_at:'2026-01-02'}},
    version:{web_version:'test',core_version:'offline',resource_version:'offline',update:{}},
    options:{}, capabilities:{}, 'update/config':{}, adapter:{}, inference:{}, remote:{}, notifications:{}, 'execution/state':{}
  };
  if (!(query in data)) throw Error('Unmocked API: ' + query);
  return data[query];
}
async function respond({requestId,request}) {
  try {
    const url = new URL(request.url);
    assert.equal(url.origin, origin, 'Only the fixture origin may be requested');
    requests.add(url.pathname);
    let body, type;
    if (url.pathname.startsWith('/api/')) {
      type = 'application/json';
      body = Buffer.from(JSON.stringify(mockApi(url,request)));
    } else {
      const file = path.resolve(root, url.pathname === '/' ? 'index.html' : '.' + url.pathname);
      assert.ok(file.startsWith(root + path.sep));
      type = {'.html':'text/html','.css':'text/css','.js':'text/javascript','.ico':'image/x-icon','.png':'image/png'}[path.extname(file)];
      assert.ok(type, 'Unknown asset ' + file);
      body = fs.readFileSync(file);
    }
    await send('Fetch.fulfillRequest', {requestId, responseCode:200, responseHeaders:[
      {name:'Content-Type',value:type + (type.startsWith('image/') ? '' : '; charset=utf-8')},
      {name:'Cache-Control',value:'no-store'}
    ], body:body.toString('base64')});
  } catch(e) {
    errors.push(e.message);
    await send('Fetch.failRequest',{requestId,errorReason:'BlockedByClient'}).catch(()=>{});
  }
}
browser.stdio[4].setEncoding('utf8').on('data', chunk => {
  const parts = (remaining + chunk).split('\0');
  remaining = parts.pop();
  for (const part of parts) {
    const msg = JSON.parse(part), p = msg.params;
    if (msg.id) { pending.get(msg.id)?.(msg); pending.delete(msg.id); }
    if (msg.method === 'Fetch.requestPaused') void respond(p);
    if (msg.method === 'Runtime.exceptionThrown') errors.push(p.exceptionDetails.exception?.description || p.exceptionDetails.text);
    if (msg.method === 'Runtime.consoleAPICalled' && ['warning','error','assert'].includes(p.type)) errors.push(p.args.map(a=>a.value || a.description).join(' '));
    if (msg.method === 'Log.entryAdded' && p.entry.level === 'error') errors.push(p.entry.text);
  }
});
async function evaluate(expression) {
  const result = await send('Runtime.evaluate',{expression,returnByValue:true,awaitPromise:true});
  if (result.exceptionDetails) throw Error(result.exceptionDetails.exception?.description || result.exceptionDetails.text);
  return result.result.value;
}
async function exercise() {
  let hits=0;
  const click = selector => {
    const button = document.querySelector(selector);
    if (!button || button.disabled) throw Error('Missing control ' + selector);
    button.scrollIntoView({block:'center',inline:'nearest',behavior:'instant'});
    const r = button.getBoundingClientRect();
    const atCenter = document.elementFromPoint(r.left + r.width/2, r.top + r.height/2);
    if (!atCenter || !button.contains(atCenter)) issues.push(`Obscured: ${selector} by ${atCenter?.className}`);
    if (innerWidth<=640 && button.tagName==='BUTTON' && Math.min(r.width,r.height)<43.9)
      issues.push(`Small target: ${selector} (${r.width}x${r.height})`);
    hits++;
    button.click();
  };
  const frame = () => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
  let checks = 0;
  const issues = [];
  const inspect = async name => {
    await frame();
    checks++;
    for (const e of document.querySelectorAll('html,body,.windowShell,.content,.view.active,.view.active .toolsPanel,.view.active .settingsContent,.view.active #taskEditor')) {
      if (e.clientWidth && e.scrollWidth > e.clientWidth + 2) {
        const beyond = [...e.querySelectorAll('*')].filter(x=>x.getBoundingClientRect().right>e.getBoundingClientRect().right+2);
        issues.push(`${name}: ${e.id || e.className || e.tagName} ${e.scrollWidth}/${e.clientWidth} ${beyond.slice(0,3).map(x=>x.id || x.className || x.tagName)}`);
      }
    }
    for (const e of document.querySelectorAll('.view.active button,.view.active input,.view.active select,.view.active textarea')) {
      const r = e.getBoundingClientRect();
      if (!r.width || !r.height || (r.left >= -2 && r.right <= innerWidth + 2)) continue;
      let parent = e.parentElement;
      while (parent && !['auto','scroll'].includes(getComputedStyle(parent).overflowX)) parent = parent.parentElement;
      if (!parent) issues.push(`${name}: clipped ${e.id || e.className || e.tagName} ${Math.round(r.left)}..${Math.round(r.right)}`);
    }
  };
  if (SETTINGS_STATE.uiTheme !== 'system') throw Error('Expected the system theme by default');
  const preferred = matchMedia('(prefers-color-scheme: light)').matches ? 'light' : 'dark';
  for (const theme of ['dark','light','system']) {
    SETTINGS_STATE.uiTheme = theme;
    applyAppearance();
    if (document.documentElement.dataset.theme !== (theme === 'system' ? preferred : theme))
      throw Error('Unexpected theme: ' + theme);
  }
  click('[data-view="basement"]');
  click('[data-task-select="0"]');
  click('[data-setting-mode="general"]');
  if (!document.querySelector('#paramAccount')) throw Error('Missing startup form');
  await inspect('startup');
  click('#layoutToggle');
  if (!document.querySelector('.windowShell.pageFit')) throw Error('Fit toggle failed');
  await inspect('fit');
  click('#layoutToggle');
  for (let i=1; i<state.profile.tasks.length; i++) {
    click(`[data-task-select="${i}"]`);
    click('[data-setting-mode="general"]');
    const task = state.profile.tasks[i].type;
    if (task === 'Fight' && document.querySelector('#paramDropCount')?.value !== '3') throw Error('Lost saved material target');
    await inspect(task);
    if (!document.querySelector('[data-setting-mode="advanced"]').disabled) {
      click('[data-setting-mode="advanced"]');
      if (task==='Fight' && document.querySelector('#fightWeek0')?.value!=='1-7') throw Error('Lost weekly plan');
      await inspect(task + '-advanced');
    }
  }
  click('[data-view="copilot"]');
  await inspect('copilot');
  click('[data-view="tools"]');
  for (let i=0;i<TOOL_TABS.length;i++) {
    click(`[data-tools-tab="${i}"]`);
    await inspect('tools-' + i);
  }
  click('[data-view="settings"]');
  for (const section of SETTINGS_SECTIONS) {
    const selector = `[data-settings-toggle="${section.key}"]`;
    if (SETTINGS_STATE.expanded[section.key]) click(selector);
    if (!SETTINGS_STATE.expanded[section.key]) click(selector);
    if (document.querySelector(selector)?.nextElementSibling?.hidden) throw Error('Fold is still hidden: ' + section.key);
    await inspect('settings-' + section.key);
  }
  const scrollPanel = settingsScrollContainer();
  if (!scrollPanel.matches(innerWidth > 900 ? '.settingsContent' : '.content'))
    throw Error('Unexpected settings scroll container');
  const start = scrollPanel.scrollTop;
  scrollPanel.scrollTop = start > 0 ? 0 : 100;
  if (scrollPanel.scrollTop === start) throw Error('Cannot scroll settings');
  for (const log of state.logs) if (log.level === 'error') issues.push(log.message);
  return {viewport:[innerWidth,innerHeight],checks,hits,issues:[...new Set(issues)].slice(0,18)};
}
async function run() {
  const {targetId} = await send('Target.createTarget',{url:'about:blank'});
  ({sessionId} = await send('Target.attachToTarget',{targetId,flatten:true}));
  for (const method of ['Page.enable','Runtime.enable','Log.enable','Fetch.enable']) await send(method);
  await send('Page.addScriptToEvaluateOnNewDocument',{source:`
    window.WebSocket = class { send() { throw Error('Unexpected socket write') } close() {} };
    window.addEventListener('unhandledrejection', e=>console.error(String(e.reason)));
    window.open = ()=>{throw Error('Unexpected pop-up')};
  `});
  for (const [width,height] of [[1280,800],[800,600],[640,800],[390,844],[320,640]]) {
    await send('Emulation.setDeviceMetricsOverride',{width,height,deviceScaleFactor:1,mobile:width<=640});
    if (width===1280) {
      await send('Page.navigate',{url:origin + '/'});
      await evaluate(`new Promise((resolve,reject)=>{
        const end = performance.now()+7000;
        function ready(){
          if (document.querySelector('[data-task-select]') && SETTINGS_STATE.webVersion === 'test') resolve(true);
          else if (performance.now()>end) reject(Error('Console did not boot'));
          else requestAnimationFrame(ready);
        } ready();
      })`);
    }
    const result = await evaluate(`(${exercise.toString()})()`);
    assert.deepEqual(result.viewport,[width,height]);
    console.log(JSON.stringify(result));
    if (result.issues.length) process.exitCode=1;
  }
  console.log(`${requests.size} local fixture paths; ${errors.length} console/resource errors`);
  if (errors.length) process.exitCode=1;
}
run().catch(e=>{console.error(e);process.exitCode=1;}).finally(async()=>{
  if (errors.length) console.error([...new Set(errors)].slice(0,10));
  if (browser.exitCode === null) {
    const timeout = setTimeout(()=>browser.kill(),4000);
    browser.stdio[3].write(JSON.stringify({id:++seq,method:'Browser.close'}) + '\0');
    await closed;
    clearTimeout(timeout);
  }
  if (path.dirname(profile)===path.resolve(os.tmpdir()) && profile.startsWith(prefix) && profile.length===prefix.length+6)
    fs.rmSync(profile,{recursive:true,force:true,maxRetries:4});
});
