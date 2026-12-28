"use strict";
const locale = document.documentElement.lang;
const $ = id => document.getElementById(id);
const e = value => String(value ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"})[c]);
const Icons = {
  board:'<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M9 4v16m6-16v16"/>',
  list:'<path d="M8 6h12M8 12h12M8 18h12M4 6h.01M4 12h.01M4 18h.01"/>',
  agents:'<rect x="3.5" y="7" width="17" height="13" rx="3"/><path d="M12 7V4m-4 8h.01m8 0h.01m-7 4h6"/>',
  members:'<path d="M2 20v-2a4 4 0 0 1 4-4h4a4 4 0 0 1 4 4v2m8 0v-2a4 4 0 0 0-3-4m-4-10a4 4 0 0 1 0 8"/><circle cx="8" cy="8" r="4"/>',
  queued:'<circle cx="12" cy="12" r="8"/><path d="M12 7v5l3 2"/>',
  running:'<path d="M13 3 5 14h6l-1 7 9-11h-6l1-7Z"/>',
  review:'<path d="M2 12s3.5-6 10-6 10 6 10 6-3.5 6-10 6S2 12 2 12Z"/><circle cx="12" cy="12" r="2"/>',
  done:'<circle cx="12" cy="12" r="8"/><path d="m8 12 3 3 5-6"/>',
  blocked:'<circle cx="12" cy="12" r="8"/><path d="M12 8h.01M12 11v5"/>',
  add:'<path d="M12 5v14M5 12h14"/>',
  link:'<path d="M13 5h6v6m0-6-7 7m6 2v4a1 1 0 0 1-1 1H6a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1h4"/>',
};
const icon = name => '<svg class="ic" aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">' + Icons[name] + '</svg>';
const labels = {queued:gettext("Queued"),running:gettext("In progress"),review:gettext("In review"),done:gettext("Done"),blocked:gettext("Blocked")};
const work = Object.keys(labels);
const priorities = {1:gettext("High"),2:"Normal",3:gettext("Low")};
const zone = Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
const clock = new Intl.DateTimeFormat(locale,{dateStyle:"short",timeStyle:"medium",timeZone:zone});
const fmt = v => v && Number.isFinite(Date.parse(v)) ? clock.format(new Date(v)) : "—";
if ($("log-zone")) {
  $("log-zone").textContent = zone;
  document.querySelectorAll("time[datetime]").forEach(el => {el.textContent=fmt(el.dateTime);});
  $("log-timezone").value = zone;
}
const first = v => (v || "?").charAt(0).toLocaleUpperCase(locale);
const btn = (text, action, cls = "", glyph = "") => '<button type="button" class="button '+cls+'" data-action="'+e(action)+'">'+(glyph?icon(glyph):"")+e(text)+'</button>';
const opt = (v, text, selected = false) => '<option value="'+e(v)+'" '+(selected?"selected":"")+'>'+e(text)+'</option>';
const formErr = '<p class="form-error" role="alert" hidden></p>';
const info = (title, text) => text ? '<section><h3>'+e(title)+'</h3><p class="pre">'+e(text)+'</p></section>' : "";
let app, taskData, membersData = [], view = "board", query = "", toastTimer;
const pageSection = document.body.dataset.section, active = document.body.dataset.project;
const safeLink = v => {try {const u=new URL(v);return ["http:","https:"].includes(u.protocol)?u.href:"#";} catch (_) {return "#";}};
const purl = x => "/projects/"+encodeURIComponent(x)+"/";
const path = x => "/api/v1/" + x;
const projectLabel = id => app?.projects.find(p=>p.slug === id)?.name ?? id;
const profile = id => app.agents.find(a=>a.account === id);
const nav = (url, text, glyph, current) => '<a href="'+e(url)+'"'+(current?' aria-current="page"':'')+'>'+glyph+'<span class="nav-text">'+e(text)+'</span></a>';

async function api(endpoint, payload) {
  const opts = {headers:{Accept:"application/json"}, credentials:"same-origin", cache:"no-store"};
  if (payload !== undefined) {
    opts.method = "POST";
    Object.assign(opts.headers,{"Content-Type":"application/json","X-CSRFToken":document.querySelector("[name=csrfmiddlewaretoken]").value});
    opts.body = JSON.stringify(payload);
  }
  const res = await fetch(path(endpoint), opts);
  if (res.status === 401) location.assign("/login/");
  let data;
  try {data = await res.json();} catch (_) {throw new Error(gettext("The server returned an invalid response."));}
  if (!res.ok) throw new Error(data.error || gettext("Could not complete the operation."));
  return data;
}

function notify(msg) {
  clearTimeout(toastTimer);
  $("toast").textContent = msg;
  $("toast").hidden = false;
  toastTimer = setTimeout(()=>$("toast").hidden=true, 6500);
}
const dialog = $("modal");
let dirty=false, pending=0, outside=false;
function dismiss() {
  if (pending || (dirty && !confirm(locale.startsWith("tr") ? "Değişiklikler silinsin mi?" : "Discard unsaved changes?"))) return;
  closeModal();
}
dialog.addEventListener("input",()=>{dirty=true;});
dialog.addEventListener("cancel",ev=>{ev.preventDefault();dismiss();});
function backdrop(ev) {
  const r=dialog.getBoundingClientRect();
  return ev.target===dialog && (ev.clientX<r.left || ev.clientX>r.right || ev.clientY<r.top || ev.clientY>r.bottom);
}
dialog.addEventListener("pointerdown",ev=>{outside=backdrop(ev);});
dialog.addEventListener("click",ev=>{if(outside && backdrop(ev)) dismiss();outside=false;});
function setModal(title, lead, content) {
  dirty=false;
  $("modal-inner").innerHTML = '<div class="modal-head"><div><h2 id="modal-title">'+e(title)+'</h2><p>'+e(lead)+'</p></div>'+btn(gettext("Close"),"close","ghost")+'</div><div class="modal-content">'+content+'</div>';
  const x=dialog.querySelector('[data-action="close"]');
  x.setAttribute("aria-label",gettext("Close"));
  x.textContent="×";
  if (!dialog.open) dialog.showModal();
  else x.focus();
  $("modal").scrollTop = 0;
}
function closeModal() { $("modal").close(); }
$("modal").addEventListener("close", () => {if (!dialog.open) $("modal-inner").replaceChildren();});
function wireForm(id, send) {
  $(id).addEventListener("submit",async ev=>{
    ev.preventDefault();
    const form = ev.currentTarget, button = ev.submitter, err = form.querySelector(".form-error");
    const inDialog=dialog.contains(form);
    if(inDialog && pending) return;
    if(inDialog) pending++;
    err.hidden = true;
    if (button) button.disabled = true;
    try {await send(Object.fromEntries(new FormData(form)), button);}
    catch (exc) {err.textContent = exc.message; err.hidden = false;}
    finally {if(inDialog) pending--;if (button) button.disabled = false;}
  });
}

function drawNav() {
  $("global-nav").innerHTML = nav("/", gettext("All tasks"),icon("board"),pageSection==="board"&&!active)
    +nav("/archives/",archiveTitle,icon("list"),pageSection==="archives")
    +nav("/review/",gettext("Review workspace"),icon("review"),pageSection==="review")
    +(app.user.manage_agents ? nav("/agents/",gettext("Agents"),icon("agents"),pageSection==="agents") : "")
    +(app.user.admin ? nav("/members/",gettext("Users"),icon("members"),pageSection==="members") : "");
  $("project-nav").innerHTML = app.projects.map(p=>nav(purl(p.slug),p.name,'<span class="project-dot">'+e(first(p.name))+'</span>',active===p.slug && pageSection==="board")+(p.can_admin ? nav(purl(p.slug)+"settings/",gettext("Project settings"),icon("agents"),active===p.slug && pageSection==="settings") : "")).join("");
  $("add-project-side").hidden = !app.user.admin;
  $("avatar").textContent = first(app.user.name);
  $("username").textContent = app.user.name;
  $("role").textContent = app.user.admin ? gettext("Administrator") : gettext("Project member");
}

function hero(label, title, subtitle, action) {
  return '<section class="hero"><div><div class="eyebrow">'+e(label)+'</div><h1>'+e(title)+'</h1><p>'+e(subtitle)+'</p></div><div class="hero-actions">'+action+'</div></section>';
}
function empty(title, description) {return '<div class="empty"><strong>'+e(title)+'</strong><p>'+e(description)+'</p></div>';}

const archiveTitle=locale.startsWith("tr")?"Arşiv":"Archives";
function archiveButton(t) {
  if (!canOperate(t.project) || t.state!=="done") return "";
  const tr=locale.startsWith("tr");
  return t.archived_at ? btn(tr?"Geri al":"Restore","restore:"+t.id) : btn(tr?"Arşivle":"Archive","archive:"+t.id);
}
function activity(r) {
  if (!r?.activity_at) return "";
  const stages=locale.startsWith("tr")
    ? {command_execution:"Komut",file_change:"Dosya değişikliği",agent_message:"Ajan mesajı",output:"CLI çıktısı"}
    : {command_execution:"Command",file_change:"File change",agent_message:"Agent message",output:"CLI output"};
  return '<p class="quiet">'+e(stages[r.activity])+' · '+e(fmt(r.activity_at))+'</p>';
}
function runActions(t) {
  if (t.state==="done") return archiveButton(t);
  if (!canOperate(t.project)) return activity(t.run);
  const r=t.run;
  if (!r && !t.startable) return "";
  const states={requested:gettext("Requested"),running:gettext("Running"),blocked:gettext("Blocked"),
    failed:gettext("Failed"),cancelled:gettext("Cancelled"),finished:gettext("Finished")};
  let actions="";
  if (r && ["requested","running"].includes(r.state)) {
    if (!r.stopping) actions+=btn(gettext("Stop"),"stop:"+t.id,"danger");
    if (t.lease_expired && t.run.can_release) actions+=btn(gettext("Release lock"),"release:"+t.id);
  } else if (t.startable) actions=btn(gettext("Start"),"start:"+t.id,"primary");
  return activity(r)+'<div class="run-actions"><span>'+e(r?(r.stopping?gettext("Stopping"):states[r.state]):t.target)+'</span>'+actions+'</div>';
}

function machinePanel(machines) {
  return '<div class="board-head"><h2>'+gettext("Remote workers")+'</h2>'+btn(gettext("Add machine"),"machine-create")+'</div>'
    +'<div class="agent-grid">'+machines.map(m=>{
      const status=!m.enabled?gettext("Disabled"):!m.keyed?gettext("Revoked"):m.online?gettext("Online"):gettext("Offline");
      const profiles=m.profiles.map(p=>'<span class="badge">'+e(p.account)+' · '+(p.available?gettext("Available"):gettext("Unavailable"))+'</span>').join("");
      return '<article class="agent-card"><div class="agent-heading"><h3>'+e(m.name)+'</h3><span class="badge '+(m.online?"green":"expired")+'">'+status+'</span></div>'
        +'<p class="quiet">'+e([m.platform,m.version,m.seen?gettext("Last seen")+" "+fmt(m.seen):gettext("Never connected")].filter(Boolean).join(" · "))+'</p>'
        +'<div class="agent-projects">'+profiles+'</div><div class="card-actions">'
        +btn(gettext("Profiles"),"profiles:"+m.id)+btn(m.enabled?gettext("Disable"):gettext("Enable"),"machine:"+m.id+":"+(m.enabled?"disable":"enable"))
        +btn(gettext("New key"),"machine:"+m.id+":rotate")+(m.keyed?btn(gettext("Revoke"),"machine:"+m.id+":revoke","danger"):"")+'</div></article>';
    }).join("")+'</div>';
}

async function changeMachine(data) {
  const result=await api("machines/",data);
  if (!result.token) {closeModal();return refresh();}
  setModal(gettext("Machine key"),gettext("Copy it now. You will not see it again."),
    '<label>'+gettext("Machine token")+'<input id="one-time-key" readonly autocomplete="off" value="'+e(result.token)+'"></label>'
    +'<div class="form-actions">'+btn(gettext("Back to agents"),"refresh-close")+btn(gettext("Copy"),"copy","primary")+'</div>');
}

function card(t) {
  const project = active ? (t.agent_name || t.target || gettext("Unassigned")) : projectLabel(t.project);
  return '<button type="button" class="task" data-action="detail:'+t.id+'"><span class="task-top"><strong>#'+t.id+'</strong><span class="badge priority-'+t.priority+'">'+priorities[t.priority]+'</span></span><h3>'+e(t.title)+'</h3><span class="task-meta"><span title="'+e(project)+'">'+e(project)+'</span><span>'+(t.lease_expired?gettext("Expired"):t.blocked_on.length?gettext("Waiting on dependencies"):t.attempt ? gettext("Attempt")+" "+t.attempt:"")+'</span></span></button>';
}
function drawTasks() {
  const list = taskData.tasks.filter(t=>!query || [t.title, t.id, projectLabel(t.project), t.agent_name].some(v=>String(v ?? "").toLocaleLowerCase(locale).includes(query)));
  if (view === "list") {
    $("task-results").innerHTML = list.length ? '<div class="table-wrap"><table class="task-table"><thead><tr><th>'+gettext("Task")+'</th><th>'+gettext("Project")+'</th><th>'+gettext("Status")+'</th><th>'+gettext("Priority")+'</th><th>'+gettext("Agent")+'</th></tr></thead><tbody>'
      +list.map(t=>'<tr><td><button class="task-row-title" type="button" data-action="detail:'+t.id+'">#'+t.id+' · '+e(t.title)+'</button></td><td>'+e(projectLabel(t.project))+'</td><td>'+labels[t.state]+'</td><td><span class="badge priority-'+t.priority+'">'+priorities[t.priority]+'</span></td><td>'+e(t.agent_name||t.target||"—")+runActions(t)+'</td></tr>').join("")+'</tbody></table></div>' : empty(gettext("No tasks found"),gettext("Try another search or project."));
  } else {
    $("task-results").innerHTML = '<div class="board">'+work.filter(k=>k !== "blocked" || taskData.counts[k]).map(k=>{
      const lane = list.filter(t=>t.state===k);
      const count = query ? lane.length : taskData.counts[k];
      return '<section class="lane tone-'+k+(k==="blocked"?" lane-blocked":"")+'"><h3 class="lane-header"><span class="little-dot"></span>'+labels[k]+'<span class="count">'+count+'</span></h3><div class="lane-tasks">'
        +(lane.length ? lane.map(t=>'<div>'+card(t)+runActions(t)+'</div>').join("") : '<p class="lane-empty">'+gettext("No tasks")+'</p>')+'</div></section>';
    }).join("")+'</div>';
  }
}

function drawBoard() {
  const p = app.projects.find(p=>p.slug===active);
  const head = p ? p.name : gettext("Task board");
  $("breadcrumbs").innerHTML = gettext("Workspace")+" <span>/</span> <b>"+e(head)+"</b>";
  let actions = (p ? p.can_operate : app.projects.some(p=>p.can_operate)) ? btn(gettext("New task"),"new-task","primary","add") : "";
  if (p?.can_admin) actions += '<a class="button" href="'+purl(p.slug)+'settings/">'+gettext("Project settings")+'</a>';
  if (p?.repo) actions += '<a class="button" target="_blank" rel="noopener noreferrer" href="'+e(safeLink(p.repo))+'">'+icon("link")+' Repo</a>';
  if (!p && app.user.admin) actions += btn(gettext("New project"),"new-project","","add");
  $("main").innerHTML = hero(p?gettext("PROJECT")+" · "+p.slug.toUpperCase():"AGENTDESK · "+gettext("WORKSPACE"), head, p ? (p.description || gettext("Project tasks and agent submissions.")) : gettext("Plan projects, assign tasks to agents and review submissions in one place."),actions)
    + (p ? '<p class="quiet project-role">'+gettext("Role")+' · '+e(roleLabel(p.role))+' · '+e(roleDescription(p.role))+'</p>' : "")
    + (!app.projects.length ? empty(gettext("Create your first project"),gettext("Create a project to see tasks, agents and reviews here.")) :
    '<div class="stats">'+work.slice(0,4).map(k=>'<div class="stat tone-'+k+'"><span class="status-icon">'+icon(k)+'</span><span class="label">'+labels[k]+'</span><strong>'+taskData.counts[k]+'</strong></div>').join("")
    +'</div><div class="board-head"><h2>'+gettext("Tasks")+'</h2><div class="board-tools"><input type="search" id="filter" placeholder="'+gettext("Search tasks…")+'" aria-label="'+gettext("Search tasks")+'" value="'+e(query)+'"><div class="segment">'+["board","list"].map(k=>'<button type="button" data-action="view:'+k+'" aria-pressed="'+(k===view)+'">'+icon(k)+' '+(k==="board"?gettext("Board"):gettext("List"))+'</button>').join("")+'</div></div></div><div id="task-results"></div>');
  if ($("filter")) {
    $("filter").oninput = ev=>{query=ev.target.value.toLocaleLowerCase(locale).trim();drawTasks();};
    drawTasks();
  }
}

function drawAgents(machines) {
  $("breadcrumbs").innerHTML = gettext("Workspace")+" <span>/</span> <b>"+gettext("Agents")+"</b>";
  $("main").innerHTML = hero(gettext("ACCESS · AGENT PROFILES"),gettext("Agents"),gettext("Each tool and model profile has its own identity, keys and project permissions."),btn(gettext("New agent"),"new-agent","primary","add"))
    +machinePanel(machines)
    +'<div class="board-head"><h2>'+gettext("Registered agents")+' · '+app.agents.length+'</h2></div>'
    +(app.agents.length ? '<div class="agent-grid">'+app.agents.map(a=>{
      const tool = app.tools.find(([id])=>id===a.tool)?.[1] ?? a.tool;
      const n = a.tokens.filter(k=>!k.revoked && Date.parse(k.expires)>Date.now()).length;
      return '<article class="agent-card"><div class="agent-heading"><span class="status-icon">'+icon("agents")+'</span><div><h3>'+e(a.name)+'</h3><p>'+e(a.account)+' · '+e(tool)+'</p></div></div>'
        +'<div class="agent-details"><div><span>Model</span><b>'+e(a.model||gettext("Default"))+'</b></div><div><span>'+gettext("Effort")+'</span><b>'+e(a.effort)+'</b></div><div><span>'+gettext("Machine")+'</span><b>'+e(a.machine||"—")+'</b></div><div><span>'+gettext("Owner")+'</span><b>'+e(a.owner)+'</b></div></div>'
        +'<div class="agent-projects"><span class="badge '+(a.enabled?"green":"expired")+'">'+(a.enabled?gettext("Enabled"):gettext("Disabled"))+'</span>'+a.projects.map(p=>'<span class="badge">'+e(projectLabel(p))+'</span>').join("")+'</div>'
        +'<div class="card-actions">'+btn(gettext("Edit"),"edit-agent:"+a.account)+btn(gettext("Keys")+" · "+n,"keys:"+a.account)+'</div></article>';
    }).join("")+'</div>' : empty(gettext("No agents yet"),gettext("Create a profile such as Codex Luna Low, select a project and issue a key for that profile.")));
}

function drawMembers() {
  crumb(gettext("Users"));
  $("main").innerHTML = hero(gettext("ACCESS · HUMAN ACCOUNTS"),gettext("Users"),gettext("Manage accounts and project roles."),btn(gettext("New user"),"new-member","primary","add"))
    +'<p class="quiet">'+gettext("Credential management also requires an Operator or Project Admin role.")+'</p>'
    +'<div class="people-grid">'+membersData.map(m=>'<article class="person-card"><div class="agent-heading"><span class="status-icon">'+icon("members")+'</span><div><h3>'+e(m.name)+'</h3><p>'+(m.admin?gettext("Administrator · all projects"):gettext("Project member"))+'</p></div></div>'
      +'<div class="agent-projects"><span class="badge '+(m.active?"green":"expired")+'">'+(m.active?gettext("Active"):gettext("Inactive"))+'</span>'
      +Object.entries(m.roles||{}).map(([slug,role])=>'<span class="badge">'+e(projectLabel(slug))+' · '+e(roleLabel(role))+'</span>').join("")+'</div>'
      +'<p class="quiet">'+gettext("Machine and agent credentials")+' · '+(m.credentials?gettext("Allowed"):gettext("Not allowed"))+'</p>'
      +'<div class="card-actions">'+(!m.admin && app.projects.length?btn(gettext("Project permissions"),"access:"+m.id):"")
      +(!m.admin?btn(m.active?gettext("Deactivate"):gettext("Activate"),"member-active:"+m.id):"")
      +(!m.admin?btn(gettext("Change password"),"member-password:"+m.id):"")
      +(!m.admin?btn(m.credentials?gettext("Revoke credentials"):gettext("Allow credentials"),"member-credentials:"+m.id):"")+'</div></article>').join("")+'</div>';
}
function passwordForm(id) {
  const m=membersData.find(m=>String(m.id)===id);
  setModal(gettext("Change password"),m.name,'<form class="form-grid" id="password-form"><label>'+gettext("New password")+'<input type="password" name="password" minlength="12" maxlength="1024" autocomplete="new-password" required></label>'+formErr+'<button class="button primary">'+gettext("Save")+'</button></form>');
  wireForm("password-form",async d=>{await api("members/"+id+"/",d);closeModal();await refresh();notify(gettext("Password changed."));});
}
async function memberAction(cmd,id) {
  const m=membersData.find(m=>String(m.id)===id);
  if (cmd==="member-password") return passwordForm(id);
  if (cmd==="member-active") await api("members/"+id+"/",{active:!m.active});
  if (cmd==="member-credentials" && m.credentials && !confirm(gettext("Revoke all machine and agent keys for this user?"))) return;
  if (cmd==="member-credentials") await api("members/"+id+"/",{credentials:!m.credentials});
  await refresh();
}

async function refresh() {
  app = await api("state/");
  drawNav();
  if (pageSection==="logs") return;
  if (pageSection==="archives") return drawReview((await api("review/?archived=1")).tasks);
  if (pageSection==="review") return active ? drawReviewDetail(active) : drawReview((await api("review/")).tasks);
  if (pageSection==="settings") return drawSettings(await api("projects/"+encodeURIComponent(active)+"/settings/"));
  if (pageSection==="agents") return drawAgents((await api("machines/")).machines);
  if (pageSection==="members") {membersData=(await api("members/")).members;return drawMembers();}
  taskData = await api("tasks/"+(active?"?project="+encodeURIComponent(active):""));
  drawBoard();
}

function projectForm() {
  setModal(gettext("New project"),gettext("Keep projects separate and grant agents access later."),
    '<form class="form-grid" id="project-form"><div class="form-row"><label>'+gettext("Project name")+'<input required name="name" maxlength="80"></label><label>'+gettext("Slug")+'<input required name="slug" maxlength="48" placeholder="timber-factory"></label></div><label>'+gettext("Git repository URL (optional)")+'<input name="repo" type="url" maxlength="500" placeholder="https://…"></label><label>'+gettext("Description")+'<textarea name="description" maxlength="1500"></textarea></label>'+formErr+'<div class="form-actions"><button class="button primary" type="submit">'+gettext("Create project")+'</button></div></form>');
  wireForm("project-form",async d=>{const p=await api("projects/",d);location.assign(purl(p.slug));});
}

async function taskForm() {
  setModal(gettext("New task"),gettext("Queue the task or assign it to a specific agent."),
    '<form class="form-grid" id="task-form"><label>'+gettext("Project")+'<select name="project" id="task-project" required>'+app.projects.filter(p=>p.can_operate).map(p=>opt(p.slug,p.name,p.slug===active)).join("")+'</select></label>'
    +'<label>'+gettext("Title")+'<input required name="title" maxlength="130"></label><label>'+gettext("Description")+'<textarea name="description" maxlength="10000"></textarea></label><label>'+gettext("Acceptance criteria")+'<textarea name="acceptance" maxlength="6000"></textarea></label>'
    +'<div class="form-row"><label>'+gettext("Priority")+'<select name="priority">'+Object.entries(priorities).map(([k,v])=>opt(k,v,k==="2")).join("")+'</select></label><label>'+gettext("Target agent")+'<select name="target" id="task-agent"><option value="">'+gettext("Any authorized agent")+'</option></select></label></div>'
    +'<div class="form-row"><label>'+gettext("Branch / workspace")+'<input name="branch" maxlength="200" placeholder="feature/..."></label><label>'+gettext("Prerequisite task IDs")+'<input name="deps" placeholder="12, 15"></label></div>'
    +formErr+'<div class="form-actions"><button class="button primary" type="submit">'+gettext("Add to queue")+'</button></div></form>');
  async function sync() {
    const select=$("task-project"), key=select.value;
    $("task-agent").innerHTML=opt("",gettext("Any authorized agent"));
    const data=await api("projects/"+encodeURIComponent(key)+"/agents/");
    if ($("task-project")?.value===key) $("task-agent").innerHTML+=data.agents.map(a=>opt(a.account,a.name)).join("");
  }
  $("task-project").onchange=()=>sync().catch(err=>notify(err.message));
  wireForm("task-form",async d=>{
    const prerequisites=d.deps.trim()?d.deps.split(",").map(s=>Number(s.trim())):[];
    await api("tasks/",{...d,priority:Number(d.priority),prerequisites});closeModal();await refresh();notify(gettext("Task added to the queue."));
  });
  await sync();
}

async function detail(id) {
  const t = await api("tasks/"+id+"/");
  const retry = t.run?.state!=="running" && canOperate(t.project) && (t.state==="blocked" || t.state==="running"&&t.lease_expired);
  const decision = (t.state==="review" && canReview(t.project)) || retry
    ? '<form class="form-grid" id="review-form"><label>'+gettext("Review note")+'<textarea name="note" maxlength="5000"></textarea></label>'
      +formErr+'<div class="form-actions">'+(retry?'<button type="submit" name="recover" class="button primary">'+gettext("Requeue")+'</button>':'<button type="submit" name="changes" class="button">'+gettext("Request changes")+'</button><button type="submit" name="approve" class="button primary">'+gettext("Approve")+'</button>')+'</div></form>' : "";
  setModal("#"+t.id+" · "+t.title,projectLabel(t.project)+" · "+labels[t.state],
    '<div class="bad-states"><span class="badge priority-'+t.priority+'">'+priorities[t.priority]+' '+gettext("priority")+'</span>'
    +(t.agent_name||t.target ? '<span class="badge">'+e(t.agent_name||t.target)+'</span>' : "")+(t.lease_expired ? '<span class="badge expired">'+gettext("Lease expired")+'</span>' : "")+'</div>'
    +(t.branch ? '<div class="info"><strong>Branch:</strong> '+e(t.branch)+'</div>' : "")
    +activity(t.run)+archiveButton(t)
    +'<p class="quiet">'+gettext("Created on")+' · '+e(fmt(t.created))+'</p>'
    +(t.lease_until ? '<div class="info"><strong>'+gettext("Lease ends:")+'</strong> '+e(fmt(t.lease_until))+'</div>' : "")
    +(t.prerequisites.length ? '<div class="info"><strong>'+gettext("Dependencies:")+'</strong> '+t.prerequisites.map(x=>"#"+x).join(", ")+'</div>' : "")
    +info(gettext("Task summary"),t.description)+info(gettext("Acceptance criteria"),t.acceptance)+info(gettext("Agent report"),t.report)+info(gettext("Review note"),t.review_note)
    +(t.evidence?'<a class="file-link" href="'+e(safeLink(t.evidence))+'" rel="noopener noreferrer" target="_blank">'+gettext("Evidence link")+' '+icon("link")+'</a>':"")
    +(t.local_path?'<div class="info"><strong>'+gettext("File on the agent machine:")+'</strong> '+e(t.local_path)+'</div>':"")
    +(t.artifacts.length?'<section><h3>'+gettext("Attachments")+'</h3>'+t.artifacts.map(a=>'<a class="file-link" href="/files/'+encodeURIComponent(a.id)+'/"><strong>'+e(a.name)+'</strong><span>'+Math.ceil(a.size/1024)+' KB · '+gettext("Attempt")+' '+a.attempt+'</span></a>').join("")+'</section>':"")
    +'<div class="card-actions"><a class="button" href="'+reviewUrl(t.id)+'">'+gettext("Open review workspace")+'</a>'+(t.state==="queued"&&canOperate(t.project)?btn(gettext("Edit task"),"edit-task:"+t.id):"")+'</div>'
    +decision);
  if (decision) wireForm("review-form",async (d, b)=>{
    if (b?.name==="changes" && !d.note.trim()) throw new Error(gettext("A reason is required."));
    if (b?.name==="recover") {await api("tasks/"+id+"/review/",{action:"recover",attempt:t.attempt,note:d.note});closeModal();await refresh();return;}
    await api("tasks/"+id+"/review/",{attempt:t.attempt,action:b?.name||"approve",note:d.note});closeModal();await refresh();notify(gettext("Task status updated."));
  });
}

async function editTask(id) {
  const t=await api("tasks/"+id+"/");
  setModal(gettext("Edit task"),"#"+id,'<form class="form-grid" id="edit-task-form"><label>'+gettext("Title")+'<input name="title" required maxlength="130" value="'+e(t.title)+'"></label>'
    +'<label>'+gettext("Description")+'<textarea name="description" maxlength="10000">'+e(t.description)+'</textarea></label>'
    +'<label>'+gettext("Acceptance criteria")+'<textarea name="acceptance" maxlength="6000">'+e(t.acceptance)+'</textarea></label>'
    +'<div class="form-row"><label>'+gettext("Branch / workspace")+'<input name="branch" maxlength="200" value="'+e(t.branch)+'"></label>'
    +'<label>'+gettext("Priority")+'<select name="priority">'+Object.entries(priorities).map(([k,v])=>opt(k,v,Number(k)===t.priority)).join("")+'</select></label></div>'
    +'<label>'+gettext("Target agent")+'<select name="target" id="edit-target">'+opt("",gettext("Any authorized agent"))+'</select></label>'
    +formErr+'<button class="button primary">'+gettext("Save")+'</button></form>');
  const data=await api("projects/"+encodeURIComponent(t.project)+"/agents/");
  if ($("edit-target")) $("edit-target").innerHTML+=data.agents.map(a=>opt(a.account,a.name,t.target===a.account)).join("");
  wireForm("edit-task-form",async d=>{await api("tasks/"+id+"/edit/",{...d,priority:Number(d.priority)});closeModal();await refresh();notify(gettext("Task status updated."));});
}

async function agentForm(account,preset,owners) {
  const a = account ? profile(account) : null;
  const s = a || {name:preset?.[0]||"",account:"",tool:preset?.[1]||"codex",model:preset?.[2]||"",effort:preset?.[3]||"default",enabled:true,projects:[]};
  const people = owners ?? (!a && app.user.admin ? (await api("members/")).members : []);
  setModal(a?gettext("Edit agent"):gettext("New agent"),gettext("Identity, tool profile and project permissions are managed separately."),
    (!a?'<div class="preset-strip">'+app.presets.map((p,i)=>btn(p[0],"preset:"+i)).join("")+'</div>':"")
    +'<form class="form-grid" id="agent-form"><div class="form-row"><label>'+gettext("Display name")+'<input required name="name" maxlength="80" value="'+e(s.name)+'"></label><label>'+gettext("Agent ID")+'<input required name="account" maxlength="48" placeholder="codex-luna-low" value="'+e(s.account)+'" '+(a?"readonly":"")+'></label></div>'
    +'<div class="form-row"><label>'+gettext("Tool")+'<select name="tool">'+app.tools.map(([k,v])=>opt(k,v,s.tool===k)).join("")+'</select></label><label>'+gettext("Machine")+'<input name="machine" maxlength="100" placeholder="MacBook" value="'+e(s.machine)+'"></label></div>'
    +'<div class="form-row"><label>'+gettext("Default model")+'<input name="model" maxlength="120" value="'+e(s.model)+'" placeholder="gpt-6-luna"></label><label>'+gettext("Effort")+'<select name="effort">'+app.efforts.map(k=>opt(k,k,s.effort===k)).join("")+'</select></label></div>'
    +(people.length?'<label>'+gettext("Owner")+'<select name="owner" id="agent-owner">'+people.map(p=>opt(p.id,p.name,p.name===app.user.name)).join("")+'</select></label>':"")
    +'<fieldset class="check-group" id="agent-projects"></fieldset>'
    +'<label class="check"><input type="checkbox" name="enabled" '+(s.enabled?"checked":"")+'>'+gettext("Enabled")+'</label>'
    +(a?'<p class="quiet">'+gettext("Disabling this agent revokes its existing keys.")+'</p>':"")
    +formErr+'<div class="form-actions"><button class="button primary" type="submit">'+gettext("Save")+'</button></div></form>');
  for (const button of document.querySelectorAll(".preset-strip button")) {
    button.onclick = event => {
      event.stopPropagation();
      agentForm(null, app.presets[Number(button.dataset.action.split(":")[1])], people);
    };
  }
  function holder() {
    const owner = people.find(p=>p.id===Number($("agent-owner")?.value));
    const projects = owner && !owner.admin ? app.projects.filter(p=>["operator","admin"].includes((owner.roles||{})[p.slug])) : app.projects.filter(p=>p.can_operate);
    $("agent-projects").innerHTML = '<legend>'+gettext("Allowed projects")+'</legend>'+(projects.map(p=>'<label class="check"><input type="checkbox" name="projects" value="'+e(p.slug)+'" '+(s.projects.includes(p.slug)?"checked":"")+'>'+e(p.name)+'</label>').join("")||'<p class="quiet">'+gettext("No projects available.")+'</p>');
  }
  if ($("agent-owner")) $("agent-owner").onchange=holder;
  holder();
  wireForm("agent-form",async d=>{
    const form=$("agent-form");
    const data = {...d,enabled:form.elements.enabled.checked,projects:new FormData(form).getAll("projects")};
    if (d.owner) data.owner=Number(d.owner);
    await api("agents/"+(a?encodeURIComponent(a.account)+"/":""),data);closeModal();await refresh();notify(gettext("Agent profile saved."));
  });
}

function keyForm(account) {
  const a=profile(account);
  setModal(gettext("Agent keys"), a.name+" · "+a.account,
    '<p class="quiet">'+gettext("The key is shown only once. Store it in an environment variable and keep it out of the repository.")+'</p>'
    +a.tokens.map(k=>'<div class="key-row"><div><strong>'+e(k.label)+'</strong><br><span class="quiet">'+(k.revoked?gettext("Revoked"):Date.parse(k.expires)<=Date.now()?gettext("Expired"):gettext("Expires:")+" "+e(fmt(k.expires)))+'</span></div>'
      +(!k.revoked&&Date.parse(k.expires)>Date.now()?btn(gettext("Revoke"),"revoke:"+account+":"+k.id,"danger"):"")+'</div>').join("")
    +(a.enabled?'<form id="key-form" class="form-grid"><div class="form-row"><label>'+gettext("Key label")+'<input required name="label" maxlength="80" placeholder="MacBook CLI"></label><label>'+gettext("Validity (days)")+'<input name="days" type="number" min="1" max="365" value="90" required></label></div>'
    +formErr+'<div class="form-actions"><button type="submit" class="button primary">'+gettext("Create key")+'</button></div></form>':'<p class="quiet">'+gettext("Enable the profile to create a key.")+'</p>'));
  if (a.enabled) wireForm("key-form",async d=>{
    const result=await api("agents/"+encodeURIComponent(account)+"/keys/",{label:d.label,days:Number(d.days)});
    setModal(gettext("Key created"),gettext("Copy it now. You will not see it again."),
      '<label>'+gettext("Agent token")+'<input id="one-time-key" type="text" readonly autocomplete="off" spellcheck="false" value="'+e(result.token)+'"></label>'
      +'<div class="form-actions">'+btn(gettext("Back to agents"),"refresh-close")+btn(gettext("Copy"),"copy","primary")+'</div>');
    $("one-time-key").select();
  });
}

function memberForm() {
  setModal(gettext("New user"),gettext("Grant project access separately for this user."),
    '<form class="form-grid" id="member-form"><label>'+gettext("Username")+'<input name="username" required maxlength="80" autocomplete="off"></label><label>'+gettext("Initial password")+'<input name="password" type="password" minlength="12" maxlength="1024" autocomplete="new-password" required></label>'+formErr+'<div class="form-actions"><button class="button primary" type="submit">'+gettext("Create account")+'</button></div></form>');
  wireForm("member-form",async d=>{await api("members/",d);closeModal();await refresh();notify(gettext("User created."));});
}

function accessForm(id) {
  const m=membersData.find(p=>p.id===Number(id));
  setModal(gettext("Project permissions"),m.name,
    '<form class="form-grid" id="access-form"><label>'+gettext("Project")+'<select name="project" id="member-project">'+app.projects.map(p=>opt(p.slug,p.name+((m.roles||{})[p.slug]?" · "+gettext("Has access"):""))).join("")+'</select></label>'
    +'<label>'+gettext("Action")+'<select name="action"><option value="grant">'+gettext("Grant access")+'</option><option value="revoke">'+gettext("Remove access")+'</option></select></label>'
    +'<label>'+gettext("Role")+'<select name="role">'+roleOptions("viewer")+'</select></label>'
    +'<p class="quiet">'+gettext("Removing access also removes project access for this user’s agents.")+'</p>'
    +formErr+'<div class="form-actions"><button class="button primary" type="submit">'+gettext("Apply")+'</button></div></form>');
  wireForm("access-form",async d=>{await api("projects/"+encodeURIComponent(d.project)+"/members/",{user:m.id,action:d.action,role:d.role});closeModal();await refresh();notify(gettext("Project permissions updated."));});
}


const projectFor = slug => app.projects.find(p=>p.slug===slug);
function canOperate(slug) {return !!projectFor(slug)?.can_operate;}
function canReview(slug) {return !!projectFor(slug)?.can_review;}
function roleOptions(selected) {
  return [["viewer",gettext("Viewer")],["reviewer",gettext("Reviewer")],["operator",gettext("Operator")],["admin",gettext("Project Admin")]].map(([k,v])=>opt(k,v,k===selected)).join("");
}
let reviewTasks=[], settingsData, settingsTab="overview", reviewFilters={};
const reviewUrl = id => "/review/"+encodeURIComponent(id)+"/";
const panel = (title,body) => '<section class="surface"><h2>'+e(title)+'</h2>'+body+'</section>';
const crumb = title => {$("breadcrumbs").innerHTML=gettext("Workspace")+' <span>/</span> <b>'+e(title)+'</b>';};
const reviewFilterKeys=["project","task","agent","model","effort","attempt","status","time","updated"];
function drawReview(tasks) {
  reviewTasks=tasks;

  const archived=pageSection==="archives";
  const heading=archived?archiveTitle:gettext("Review workspace");
  crumb(heading);
  const options=(key,values)=>opt("",gettext("All"))+Array.from(new Set(values.filter(v=>v!==null&&v!==undefined&&v!=="").map(String))).sort((a,b)=>a.localeCompare(b,locale)).map(v=>opt(v,key==="project"?projectLabel(v):key==="status"?(labels[v]||v):v,reviewFilters[key]===v)).join("");
  if (!Object.keys(reviewFilters).length) reviewFilters.status=archived?"":"review";
  const select=(key,label,values)=>'<label>'+e(label)+'<select id="review-'+key+'" data-filter="'+key+'">'+options(key,values)+'</select></label>';
  const date=(key,label)=>'<label>'+e(label)+'<input type="date" id="review-'+key+'" data-filter="'+key+'" value="'+e(reviewFilters[key]||"")+'"></label>';
  $("main").innerHTML=hero(gettext("WORKSPACE"),heading,gettext("Inspect deliveries, reports and review decisions."),"")
    +'<div class="surface"><div class="board-head"><h2>'+(archived?labels.done:gettext("Review queue"))+'</h2>'+btn(gettext("Clear filters"),"clear-review")+'</div><div class="filter-grid">'
    +select("project",gettext("Project"),tasks.map(t=>t.project))
    +'<label>'+gettext("Task")+'<input type="search" id="review-task" data-filter="task" value="'+e(reviewFilters.task||"")+'"></label>'
    +select("agent",gettext("Agent"),tasks.map(t=>t.agent_name||t.agent))
    +select("model",gettext("Model"),tasks.map(t=>t.model))
    +select("effort",gettext("Effort"),tasks.map(t=>t.effort))
    +select("attempt",gettext("Attempt"),tasks.map(t=>t.attempt))
    +select("status",gettext("Status"),Object.keys(labels))
    +date("time",gettext("Created on"))+date("updated",gettext("Updated on"))
    +'</div></div><div id="review-results"></div>';
  $("main").querySelectorAll("[data-filter]").forEach(el=>el.addEventListener("input",()=>{
    reviewFilters[el.dataset.filter]=el.value;drawReviewResults();
  }));
  drawReviewResults();
}
function dateKey(v) {
  if (!v) return "";
  const d=new Date(v);
  if (Number.isNaN(d.getTime())) return "";
  return d.getFullYear()+"-"+String(d.getMonth()+1).padStart(2,"0")+"-"+String(d.getDate()).padStart(2,"0");
}
function drawReviewResults() {
  const f=reviewFilters;
  const list=reviewTasks.filter(t=>
    (!f.project||t.project===f.project)&&(!f.task||[t.id,t.title].some(v=>String(v).toLocaleLowerCase(locale).includes(f.task.toLocaleLowerCase(locale))))&&
    (!f.agent||[t.agent_name,t.agent].includes(f.agent))&&(!f.model||String(t.model)===f.model)&&(!f.effort||String(t.effort)===f.effort)&&
    (!f.attempt||String(t.attempt)===f.attempt)&&(!f.status||t.state===f.status)&&(!f.time||dateKey(t.created)===f.time)&&(!f.updated||dateKey(t.modified)===f.updated));
  $("review-results").innerHTML=list.length?'<div class="review-grid">'+list.map(t=>
    '<article class="surface review-card"><div class="bad-states"><span class="badge">'+e(projectLabel(t.project))+'</span><span class="badge">'+e(labels[t.state]||t.state)+'</span></div>'
    +'<h2><a class="review-link" href="'+reviewUrl(t.id)+'">#'+t.id+' · '+e(t.title)+'</a></h2>'
    +'<p class="quiet">'+e([t.agent_name||t.agent,t.model,t.effort].filter(Boolean).join(" · "))+'</p>'
    +'<p class="quiet">'+gettext("Attempt")+' '+e(t.attempt)+' · '+e(fmt(t.modified))+'</p>'+(pageSection==='archives'?archiveButton(t):'')+'</article>').join("")+'</div>'
    :empty(gettext("No tasks found"),gettext("Try another search or project."));
}
function attachments(t) {
  const groups=Array.from(new Set((t.artifacts||[]).map(a=>a.attempt))).sort((a,b)=>b-a);
  return panel(gettext("Attachments"),groups.length?groups.map(n=>{
    const rows=(t.artifacts||[]).filter(a=>a.attempt===n).map(a=>
      '<div class="artifact-row"><div><strong>'+e(a.name)+'</strong><p class="quiet">'+e(Math.ceil(a.size/1024)+' KB · '+(a.agent||"—")+' · '+fmt(a.created))+'</p></div>'
      +'<a class="button" href="/files/'+encodeURIComponent(a.id)+'/">'+gettext("Download")+'</a></div>').join("");
    const label=gettext("Attempt")+' '+e(n);
    return n===t.attempt?'<div class="artifact-group"><h3>'+label+' · '+gettext("Latest")+'</h3>'+rows+'</div>'
      :'<details class="artifact-group"><summary>'+label+'</summary>'+rows+'</details>';
  }).join(""):'<p class="quiet">'+gettext("No attachments")+'</p>');
}
async function drawReviewDetail(id) {
  const t=await api("tasks/"+encodeURIComponent(id)+"/");
  crumb(gettext("Review workspace"));
  const decision=t.state==="review"&&canReview(t.project);
  const history=(t.history||[]).map(h=>'<div class="history-row"><strong>'+e(h.action==="changes"?gettext("Request changes"):gettext("Approve"))+' · '+gettext("Attempt")+' '+e(h.attempt)+'</strong><p class="quiet">'+e([h.user,fmt(h.created)].join(" · "))+'</p>'+(h.note?'<p class="pre">'+e(h.note)+'</p>':"")+(h.report?'<p class="pre">'+e(h.report)+'</p>':"")+'</div>').join("");
  const runs=(t.runs||[]).map(r=>'<div class="history-row"><strong>'+e(r.state)+'</strong><p class="quiet">'+e([r.agent,r.model,r.effort,fmt(r.created),r.ended?fmt(r.ended):""].filter(Boolean).join(" · "))+'</p>'+activity(r)+'</div>').join("");
  $("main").innerHTML='<a class="back-link" href="/review/">← '+gettext("Review queue")+'</a>'
    +hero(projectLabel(t.project), "#"+t.id+" · "+t.title,labels[t.state]||t.state,"")
    +'<div class="detail-grid"><div class="detail-main">'
    +panel(gettext("Task summary"),'<p class="pre">'+e(t.description||"—")+'</p>'+info(gettext("Acceptance criteria"),t.acceptance)
      +'<div class="detail-meta"><span><b>'+gettext("Branch / workspace")+'</b> '+e(t.branch||"—")+'</span><span><b>'+gettext("Repository")+'</b> '+e(t.repo||"—")+'</span></div>')
    +(t.review_note?panel(gettext("Review note"),'<p class="pre">'+e(t.review_note)+'</p>'):"")
    +panel(gettext("Agent report"),'<p class="pre">'+e(t.report||gettext("No report yet"))+'</p>')
    +attachments(t)
    +(decision?panel(gettext("Review decision"),'<form class="form-grid" id="review-form"><label>'+gettext("Review note")+'<textarea name="note" maxlength="5000"></textarea></label>'+formErr
      +'<div class="form-actions"><button type="submit" name="changes" class="button">'+gettext("Request changes")+'</button><button type="submit" name="approve" class="button primary">'+gettext("Approve")+'</button></div></form>'):"")
    +'</div><aside class="detail-side">'
    +archiveButton(t)+panel(gettext("Delivery"),'<p class="quiet">'+gettext("Created on")+' · '+e(fmt(t.created))+'</p>'+'<div class="detail-meta"><span>'+gettext("Role")+' <b>'+e(roleLabel(projectFor(t.project)?.role))+'</b></span><span>'+gettext("Attempt")+' <b>'+e(t.attempt)+'</b></span><span>'+gettext("Agent")+' <b>'+e(t.agent_name||t.agent||"—")+'</b></span><span>'+gettext("Model")+' <b>'+e(t.model||"—")+'</b></span><span>'+gettext("Effort")+' <b>'+e(t.effort||"—")+'</b></span><span>'+gettext("Last updated")+' <b>'+e(fmt(t.modified))+'</b></span></div>')
    +panel(gettext("Worker runs"),runs||'<p class="quiet">'+gettext("No runs yet")+'</p>')
    +panel(gettext("Review history"),history||'<p class="quiet">'+gettext("No review history yet")+'</p>')
    +'</aside></div>';
  if (decision) wireForm("review-form",async(d,b)=>{
    if (b?.name==="changes"&&!d.note.trim()) throw new Error(gettext("A reason is required."));
    await api("tasks/"+id+"/review/",{attempt:t.attempt,action:b?.name||"approve",note:d.note});
    notify(gettext("Task status updated."));await drawReviewDetail(id);
  });
}
function drawSettings(data) {
  settingsData=data;
  const p=data.project;
  crumb(gettext("Project settings"));
  $("main").innerHTML=hero(projectLabel(p.slug),gettext("Project settings"),gettext("Manage project details, access and workers."),"")
    +'<div class="settings-tabs" role="tablist">'+[["overview",gettext("Overview")],["members",gettext("Members & Access")],["agents",gettext("Agents & Workers")]].map(([k,v])=>
      '<button class="button" role="tab" aria-selected="'+(settingsTab===k)+'" data-tab="'+k+'">'+e(v)+'</button>').join("")+'</div><div id="settings-content"></div>';
  $("main").querySelectorAll("[data-tab]").forEach(b=>b.onclick=()=>{settingsTab=b.dataset.tab;drawSettings(settingsData);});
  const content=$("settings-content"), endpoint="projects/"+encodeURIComponent(p.slug)+"/";
  if (settingsTab==="overview") {
    content.innerHTML=panel(gettext("Overview"),'<form class="form-grid" id="settings-overview-form"><label>'+gettext("Project name")+'<input name="name" required maxlength="80" value="'+e(p.name)+'"></label>'
      +'<label>'+gettext("Slug")+'<input readonly value="'+e(p.slug)+'"></label><label>'+gettext("Description")+'<textarea name="description" maxlength="1500">'+e(p.description)+'</textarea></label>'
      +'<label>'+gettext("Git repository URL (optional)")+'<input type="url" name="repo" maxlength="500" value="'+e(p.repo||"")+'"></label>'+formErr+'<div class="form-actions"><button class="button primary">'+gettext("Save")+'</button></div></form>');
    wireForm("settings-overview-form",async d=>{await api(endpoint+"settings/",d);await refresh();notify(gettext("Project settings saved."));});
  } else if (settingsTab==="members") {
    content.innerHTML=panel(gettext("Members & Access"),'<form class="form-grid" id="settings-member-form"><div class="form-row"><label>'+gettext("Username")+'<input name="username" required maxlength="80"></label>'
      +'<label>'+gettext("Role")+'<select name="role">'+roleOptions("viewer")+'</select></label></div>'+formErr+'<div class="form-actions"><button class="button primary" name="action" value="grant">'+gettext("Grant access")+'</button></div></form>'
      +'<div class="settings-list">'+(data.members||[]).map(m=>'<div class="artifact-row"><div><strong>'+e(m.name)+'</strong><p class="quiet">'+e(roleLabel(m.role))+'</p></div>'
      +'<div class="card-actions">'+(m.name===app.user.name?"":btn(gettext("Change role"),"settings-role:"+m.id)+btn(gettext("Remove access"),"settings-remove:"+m.id,"danger"))+'</div></div>').join("")+'</div>');
    wireForm("settings-member-form",async d=>{await api(endpoint+"members/",{username:d.username,role:d.role,action:"grant"});await refresh();notify(gettext("Project permissions updated."));});
  } else {
    content.innerHTML=panel(gettext("Agents & Workers"),'<div class="settings-list">'+(data.agents||[]).map(a=>
      '<div class="artifact-row"><div><strong>'+e(a.name)+'</strong><p class="quiet">'+e(a.account)+' · '+(a.online?gettext("Online"):gettext("Offline"))+'</p></div>'
      +btn(a.allowed?gettext("Remove access"):gettext("Grant access"),"agent-access:"+a.account)+'</div>').join("")+'</div>');
  }
}
function roleDescription(role) {
  return ({viewer:gettext("Read tasks and download files"), reviewer:gettext("Read, download and review submissions"),
    operator:gettext("Review, edit and run tasks"),admin:gettext("Operate tasks and manage project access")})[role]||"";
}
function roleLabel(role) {
  return ({viewer:gettext("Viewer"),reviewer:gettext("Reviewer"),operator:gettext("Operator"),admin:gettext("Project Admin")})[role]||role;
}
async function settingsAction(cmd,key) {
  const p=settingsData.project, endpoint="projects/"+encodeURIComponent(p.slug)+"/";
  if (cmd==="agent-access") {
    const a=settingsData.agents.find(a=>a.account===key);
    await api(endpoint+"settings/",{agent:key,allowed:!a.allowed});await refresh();
  } else {
    const m=settingsData.members.find(m=>String(m.id)===key);
    if (cmd==="settings-remove") {
      if (!confirm(gettext("Remove access?"))) return;
      await api(endpoint+"members/",{user:m.id,action:"revoke",role:m.role});await refresh();
    } else {
      setModal(gettext("Change role"),m.name,'<form class="form-grid" id="settings-role-form"><label>'+gettext("Role")+'<select name="role">'+roleOptions(m.role)+'</select></label>'+formErr+'<button class="button primary">'+gettext("Save")+'</button></form>');
      wireForm("settings-role-form",async d=>{await api(endpoint+"members/",{user:m.id,action:"grant",role:d.role});closeModal();await refresh();});
    }
  }
}

document.addEventListener("click",async ev=>{
  const el=ev.target.closest("[data-action]");
  if (!el) return;
  const [cmd,key,extra]=el.dataset.action.split(":");
  const modalAction=dialog.contains(el) && !["close","refresh-close"].includes(cmd);
  if(dialog.contains(el) && pending) return;
  if(modalAction) pending++;
  try {
    if (["archive","restore"].includes(cmd)) {
      await api("tasks/"+key+"/archive/",{action:cmd});
      if(dialog.open) closeModal();
      await refresh();
    }
    if (cmd==="clear-review") {reviewFilters={status:""};drawReview(reviewTasks);}
    if (["settings-role","settings-remove","agent-access"].includes(cmd)) await settingsAction(cmd,key);
    if (["start","stop","release"].includes(cmd)) {
      if (cmd==="release" && !confirm(gettext("Confirm the old process has stopped before releasing this lock."))) return;
      const task=taskData.tasks.find(t=>String(t.id)===key);
      await api("tasks/"+key+"/run/",{action:cmd,run:task.run?.id});
      await refresh();
    }
    if (cmd==="machine-create") {
      setModal(gettext("Add machine"),gettext("One worker can run several profiles."),
        '<form id="machine-form" class="form-grid"><label>'+gettext("Machine name")+'<input required name="name" maxlength="80"></label>'+formErr+'<button class="button primary">'+gettext("Create machine")+'</button></form>');
      wireForm("machine-form",d=>changeMachine({...d,action:"create"}));
    }
    if (cmd==="profiles") {
      const m=(await api("machines/")).machines.find(m=>String(m.id)===key);
      setModal(m.name,gettext("Choose a profile to attach or detach."),app.agents.filter(a=>a.owner===app.user.name).map(a=>
        '<div class="key-row">'+e(a.account)+btn(m.profiles.some(p=>p.account===a.account)?gettext("Detach"):gettext("Attach"),"bind:"+key+":"+a.account)+'</div>').join(""));
    }
    if (cmd==="bind") await changeMachine({id:Number(key),action:"bind",account:extra});
    if (cmd==="machine" && confirm(gettext("Apply this machine change? Active runs may lose access.")))
      await changeMachine({id:Number(key),action:extra});
    if (cmd==="new-project") projectForm();
    if (cmd==="new-task") await taskForm();
    if (cmd==="new-agent") await agentForm();
    if (cmd==="edit-agent") await agentForm(key);
    if (cmd==="keys") keyForm(key);
    if (cmd==="new-member") memberForm();
    if (["member-active","member-password","member-credentials"].includes(cmd)) await memberAction(cmd,key);
    if (cmd==="access") accessForm(key);
    if (cmd==="detail") await detail(key);
    if (cmd==="edit-task") await editTask(key);
    if (cmd==="close") dismiss();
    if (cmd==="refresh-close") {closeModal();await refresh();}
    if (cmd==="view") {
      view=key;
      document.querySelectorAll(".segment button").forEach(b=>b.setAttribute("aria-pressed",String(b===el)));
      drawTasks();
    }
    if (cmd==="copy") {
      await navigator.clipboard.writeText($("one-time-key").value);
      el.textContent=gettext("Copied");
    }
    if (cmd==="revoke" && confirm(gettext("This key will stop working immediately. Continue?"))) {
      await api("agents/"+encodeURIComponent(key)+"/keys/"+encodeURIComponent(extra)+"/revoke/",{});
      await refresh();keyForm(key);
    }
  } catch (err) {notify(err.message);}
  finally {if(modalAction) pending--;}
});
$("add-project-side").addEventListener("click",projectForm);
$("reload").addEventListener("click",()=>pageSection==="logs" ? location.reload() : refresh().then(()=>notify(gettext("Data refreshed."))).catch(err=>notify(err.message)));
$("nav-toggle").addEventListener("click",ev=>{
  const open=$("rail").classList.toggle("open");
  ev.currentTarget.setAttribute("aria-expanded",String(open));
  ev.currentTarget.setAttribute("aria-label",open?gettext("Close menu"):gettext("Open menu"));
});
refresh().catch(err=>{$("main").innerHTML=empty(gettext("Could not load the workspace"),err.message);});
if (pageSection==="board") setInterval(async ()=>{
  if (document.hidden || dialog.open || !taskData?.tasks.some(t=>t.run?.state==="running")) return;
  try {
    const data=await api("tasks/"+(active?"?project="+encodeURIComponent(active):""));
    if (!dialog.open && !$("task-results").contains(document.activeElement)) {
      taskData=data;
      drawTasks();
    }
  } catch(err) {notify(err.message);}
}, 600000);
