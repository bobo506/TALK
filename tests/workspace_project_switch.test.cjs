const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync('web/app.js', 'utf8');
function slice(a,b) { const i=source.indexOf(a), j=source.indexOf(b,i); assert.ok(i>=0 && j>i); return source.slice(i,j); }
const functions = [
  slice('function activeProjectStorageKey()', 'async function loadProjectAgents()'),
  slice('async function setActiveProject(', 'async function refreshProjectWorkspace()'),
  slice('function activeGroupStorageKey()', 'function getActiveGroup()'),
].join('\n');
function setup() {
  const c = { URLSearchParams, console, calls: [], store: {}, results: {},
    myId:'agent:a', ACTIVE_PROJECT_STORAGE:'talk_active_project_id', ACTIVE_GROUP_STORAGE:'talk_active_group_id',
    activeProjectId:null, activeGroupId:null, groupRequest:0, groups:[], projects:[], projectAgents:[], projectTasks:[],
    selectedTaskId:null, selectedTaskTree:null, taskTreeError:'', blackboardOpen:false, groupMembersOpen:false,
    workspaceUI:{}, document:{getElementById:()=>({value:''})},
    localStorage:{getItem(k){return c.store[k] || null},setItem(k,v){c.store[k]=v},removeItem(k){delete c.store[k]}},
    apiFetch:async url => { c.calls.push(url); return {ok:true,json:async()=>c.results[url] || []} },
    canEnterGroup:id=>c.groups.some(g=>g.id===id),
    loadProjectAgents:async()=>{c.calls.push('agents:'+c.activeProjectId)},
    loadProjectTasks:async()=>{c.calls.push('tasks:'+c.activeProjectId)},
    resetWorkspaceResult(){}, resetTimelineState(){c.calls.push('timeline-reset')},
    renderProjectStrip(){}, renderWorkspaceMode(){}, renderRoomStrip(){}, renderPresenceStrip(){c.calls.push('presence')},
    showComposerStatus(){}, setBlackboardOpen(){},
  };
  vm.createContext(c); vm.runInContext(functions,c); return c;
}
test('加载群按当前工作区过滤，无项目时不请求；旧请求不能覆盖新项目', async()=>{
 const c=setup(); await c.loadGroups(); assert.equal(c.calls.length,0);
 c.activeProjectId='A'; c.results['/api/groups?project_id=A']=[{id:'group:a'}];
 c.store['talk_active_group_id:agent:a']='group:a'; await c.loadGroups();
 assert.deepEqual(c.calls,['/api/groups?project_id=A']); assert.equal(c.activeGroupId,'group:a');
 let finish; c.apiFetch = url => url.endsWith('A') ? new Promise(resolve=>{finish=resolve}) : Promise.resolve({ok:true,json:async()=>[{id:'group:b'}]});
 const old=c.loadGroups(); c.activeProjectId='B'; await c.loadGroups(); finish({ok:true,json:async()=>[{id:'group:a'}]}); await old;
 assert.equal(c.groups[0].id,'group:b');
});
test('切换清理旧会话、重置时间线并加载新项目，不调用服务或任务停止接口', async()=>{
 const c=setup(); c.projects=[{project_id:'A'},{project_id:'B'}]; c.activeProjectId='A'; c.activeGroupId='group:a';
 c.groups=[{id:'group:a'}]; c.store['talk_active_group_id:agent:a']='group:a';
 c.results['/api/groups?project_id=B']=[{id:'group:b'}]; await c.setActiveProject('B');
 assert.equal(c.activeGroupId,null); assert.equal(c.store['talk_active_group_id:agent:a'],undefined);
 assert.equal(c.store['talk_active_project_id:agent:a'],'B');
 for (const call of ['timeline-reset','agents:B','/api/groups?project_id=B','tasks:B','presence']) assert.ok(c.calls.includes(call),call);
 assert.ok(c.calls.every(call=>!/(stop|start|cancel)/i.test(call)));
});
test('按成员恢复 A 或 B，不可用回退首项，无项目删除缓存', async()=>{
 for (const stored of ['A','B','missing',null]) {
  const c=setup(); c.store['talk_active_project_id:agent:a']=stored;
  c.results['/api/projects']=[{project_id:'A'},{project_id:'B'}]; await c.loadProjects();
  assert.equal(c.activeProjectId,stored==='B'?'B':'A');
  assert.ok(c.calls.includes('tasks:'+c.activeProjectId)); assert.ok(c.calls.includes('agents:'+c.activeProjectId));
 }
 const c=setup(); c.store['talk_active_project_id:agent:a']='missing'; await c.loadProjects();
 assert.equal(c.activeProjectId,null); assert.equal(c.store['talk_active_project_id:agent:a'],undefined);
});
test('任务创建与上传使用当前工作区并提供缺失提示',()=>{
 const task=slice('async function createTaskFromPanel(', '// ── Group / Hall');
 const upload=slice('async function uploadPendingFile()', '\nasync function ');
 for (const piece of [task,upload]) { assert.match(piece,/请先选择工作区/); assert.match(piece,/project_id[^\n]*activeProjectId/); }
});
test('人类登录和切项目仅按需激活当前项目，Agent不触发激活，切走时取消旧刷新定时器', async()=>{
 const c=setup();
 const timers=[]; const cleared=[];
 c.myId='human:operator'; c.myKind='human';
 c.setTimeout=(fn,ms)=>{const id=timers.length+1; timers.push({id,fn,ms}); return id;};
 c.clearTimeout=id=>{cleared.push(id);};
 c.roleRequestApp={refresh:async()=>{c.calls.push('role-req-refresh:'+c.activeProjectId);}};
 c.store['talk_active_project_id:human:operator']='B';
 c.results['/api/projects']=[{project_id:'A'},{project_id:'B'}];
 c.results['/api/local/workspaces/B/activate']={project_id:'B',runtime_state:'requested'};
 c.results['/api/local/workspaces/A/activate']={project_id:'A',runtime_state:'already_running'};
 await c.loadProjects();
 await Promise.resolve();
 assert.equal(c.activeProjectId,'B');
 assert.ok(c.calls.includes('/api/local/workspaces/B/activate'));
 assert.ok(!c.calls.includes('/api/local/workspaces/A/activate'));
 assert.equal(timers.length,2);
 // 同项目再次触发 setActiveProject 时，保留尚在等待的 requested 刷新定时器。
 const callsBeforeSame=c.calls.length;
 await c.setActiveProject('B');
 await Promise.resolve();
 assert.equal(c.calls.length,callsBeforeSame);
 assert.deepEqual(cleared,[]);
 // 切到项目 A：激活 A 且取消 B 的待刷新定时器，不调用任何 stop 接口。
 await c.setActiveProject('A');
 await Promise.resolve();
 assert.ok(c.calls.includes('/api/local/workspaces/A/activate'));
 assert.deepEqual(cleared,[1,2]);
 assert.ok(c.calls.every(call=>!/(stop|start|cancel)/i.test(call)));
 // 旧定时器即使触发也不得污染当前项目。
 const before=c.calls.length;
 timers[0].fn();
 assert.equal(c.calls.length,before);
 // 人类切回 B 产生新定时器后，切换账号为 agent 调用 activateWorkspaceRuntime 必须清除旧定时器且不再发请求。
 await c.setActiveProject('B');
 await Promise.resolve();
 assert.equal(timers.length,4);
 c.myId='agent:a'; c.myKind='agent';
 await c.activateWorkspaceRuntime('B');
 assert.deepEqual(cleared,[1,2,3,4]);
 const beforeStale=c.calls.length;
 timers[2].fn();
 assert.equal(c.calls.length,beforeStale);
 // Agent 账号不触发 /activate。
 const agentCtx=setup();
 agentCtx.myId='agent:a'; agentCtx.myKind='agent';
 agentCtx.results['/api/projects']=[{project_id:'A'}];
 await agentCtx.loadProjects();
 assert.ok(agentCtx.calls.every(call=>!call.includes('/activate')));
});
