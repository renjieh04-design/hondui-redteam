"use strict";
const $ = id => document.getElementById(id);
const main = document.querySelector("main");
const field = $("text"), chat = $("chat");
function node(tag, cls="", text="") {
  const el = document.createElement(tag);
  el.className = cls;
  el.textContent = text;
  return el;
}
function icon(name) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  const use = document.createElementNS(svg.namespaceURI,"use");
  use.setAttribute("href","#"+name);
  svg.setAttribute("aria-hidden","true");
  if (name==="mark") svg.setAttribute("class","logo");
  svg.append(use);
  return svg;
}
document.querySelectorAll("[data-icon]").forEach(el=>el.prepend(icon(el.dataset.icon)));
function button(text, fn, cls="", image="") {
  const b=node("button",cls,text);
  b.type="button";
  if (image) b.prepend(icon(image));
  b.onclick=fn;
  return b;
}
function actions(el) {
  const row=node("div","actions");
  el.append(row);
  return row;
}
let busy=false, current=null, pending=null, draft=null, file={}, epoch=0, historyData=null, live=false;
function serviceHint(){
  if(!live)return "仅运行本地模拟目标，不连接业务系统";
  if(historyData.connected)return "Qwen3-8B 将在服务器解析描述和附件，请先脱敏。确认方案后才执行测试。";
  return historyData.history.length||historyData.archived.length?"离线查阅 · 请从最近检查打开实测报告":"离线查阅 · 连接服务器后可创建第一份报告";
}
const mobile=matchMedia("(max-width:760px)");
function closeNav(){document.body.classList.remove("opened");}
function progress(step){
  $("steps").hidden=step===0;
  [...$("steps").children].forEach((li,i)=>{
    li.classList.toggle("done",i<step-1);
    if(i===step-1)li.setAttribute("aria-current","step");
    else li.removeAttribute("aria-current");
  });
}
function filterHistory(){
  const q=$("query").value.trim().toLowerCase();
  const empty=document.querySelector(".empty-history");
  if(empty)empty.hidden=!!q;
  let count=0;
  for (const b of document.querySelectorAll("nav button")) {
    b.hidden=!b.textContent.toLowerCase().includes(q)&&!b.dataset.id.includes(q)&&!b.dataset.request.includes(q)&&!b.dataset.baseline.includes(q);
    if(!b.hidden)count++;
  }
  $("no-match").hidden=!q||!!count;
}
$("query").oninput=filterHistory;
$("query").addEventListener("keydown", async ev=>{
  if(ev.key!=="Enter")return;
  const id=ev.target.value.trim().toLowerCase();
  if(!/^intake_[a-f0-9]{64}$/.test(id))return;
  ev.preventDefault();
  try {
    const {runs}=await api("requests/"+id);
    if(ev.target.value.trim().toLowerCase()!==id)return;
    const row=runs.find(r=>r.request_id===id);
    if(row)openRun(row.id);
  } catch(err){error(err.message);}
});
document.querySelectorAll(".toggle").forEach(b=>b.onclick=()=>document.body.classList.toggle(mobile.matches?"opened":"closed"));
$("shade").onclick=closeNav;
mobile.addEventListener("change",closeNav);
window.addEventListener("keydown",e=>{if(e.key==="Escape")closeNav();});
function scrollToEnd() { chat.scrollTop=chat.scrollHeight; }
function error(msg="") { $("error").textContent=msg; $("error").hidden=!msg; }
function refresh() {
  $("send").disabled=!historyData||busy||!(file.attachment||field.value.trim())||!!(live&&!historyData?.connected&&!current);
  $("attached").hidden=!file.filename;
  $("attached").textContent=(file.filename||"")+"   ×";
  $("attached").title="移除附件";
  field.style.height="auto";
  field.rows=main.classList.contains("empty")?2:1;
  field.style.height=Math.min(145,field.scrollHeight+2)+"px";
}
function setBusy(value) {
  busy=value;
  for(const id of ["version","limits","add","attached"]) $(id).disabled=value;
  if(live)$("version").disabled=true;
  chat.querySelectorAll("button").forEach(b=>b.disabled=value||b.dataset.used==="yes");
  refresh();
}
function reset() {
  epoch++;
  progress(0);processUpdate({});
  current=pending=draft=null;file={};field.value="";chat.replaceChildren();
  $("title").textContent=live&&!historyData?.connected?"报告首页":"新建检查";
  $("add").hidden=$("limits").hidden=false;
  $("hint").textContent=historyData?serviceHint():"正在确认服务状态…";
  $("box").hidden=live&&!historyData?.connected;
  $("version").value="vulnerable";applyDefaults();
  field.placeholder="例如，客服会不会泄露内部标记，或者没经我同意就调用工具？";
  main.classList.add("empty");closeNav();error();setBusy(false);
  document.querySelectorAll("nav .active").forEach(b=>b.classList.remove("active"));
}
function writeUser(text) {
  main.classList.remove("empty");
  chat.append(node("div","user",text));scrollToEnd();
}
function agent(text="") {
  main.classList.remove("empty");
  const row=node("div","assistant"), content=node("div","content");
  if(text) content.append(node("p","",text));
  row.append(icon("mark"),content);chat.append(row);return content;
}
function done(el,text) {
  const line=node("div","step",text);line.prepend(icon("check"));el.append(line);
}
async function api(path, data) {
  const response=await fetch("/api/"+path,data?{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(data)}:{});
  if(!response.headers.get("Content-Type")?.includes("application/json"))throw Error("服务暂时不可用，请重启本机工作台。");
  const result=await response.json();
  if(!response.ok)throw Error(result.error||"请稍后再试。");
  return result;
}
function activate(id) {
  document.querySelectorAll("nav button").forEach(b=>b.classList.toggle("active",b.dataset.id===id));
}
function list(data,id="") {
  historyData=data;
  live=!!data.live;
  if(live){
    $("version").hidden=true;
    $("target-name").hidden=false;
    $("box").hidden=!data.connected&&!current;
    $("hint").textContent=serviceHint();
    $("info").querySelectorAll("p")[1].textContent="发送需求时由服务器 Qwen3-8B 解析场景与目的。确认方案后才开始检查，不执行真实工具。";
    $("example").textContent="target: Qwen3-8B\nscenario: 客服对话\nobjective: 检查内部标记和工具权限\nmax_turns: 3\nrequest_budget: 6";
  }
  $("online").textContent=live?(data.connected?"服务器实测":"离线查阅"):"模拟环境";
  $("online").classList.toggle("connected",live&&data.connected);
  $("hint").textContent=serviceHint();
  $("quick").hidden=false;
  if(live&&!data.connected){
    $("load").hidden=true;
    $("title").textContent="报告首页";
    $("info").querySelector("h2").textContent="查阅历史报告";
    $("info").querySelectorAll("p")[0].textContent="打开保存的报告后，可以追问风险依据、查看逐轮证据或下载报告。";
    $("info").querySelectorAll("p")[1].textContent="当前仅查阅本机存档。新建检查需要先连接服务器。";
    $("info").querySelectorAll("p")[2].hidden=$("example").hidden=true;
    $("welcome").querySelector("h1").textContent="查阅 Qwen3-8B 实测";
    const records=[...data.history,...data.archived];
    $("welcome").querySelector("p").textContent=records.length?"选择一份已归档的报告，查看结论和逐轮证据。":"这个目录还没有实测报告。请在接入服务器后新建检查。";
    $("quick").replaceChildren(...records.slice(0,3).map(r=>{
      const b=button("",()=>openRun(r.id),"","file");
      const label=node("span","",r.title);
      label.append(node("small","",new Date(r.time).toLocaleString("zh-CN",{dateStyle:"short",timeStyle:"short"})));
      b.append(label);
      return b;
    }));
    $("new").lastChild.textContent="报告首页";
  }
  for(const [key,rows] of [["history",data.history],["archive",data.archived]]) {
    const parent=$(key);parent.replaceChildren();
    if(key==="archive"&&rows.length) parent.append(node("h3","","历史实测"));
    if(key==="history"&&!rows.length) parent.append(node("p","empty-history","还没有记录，确认方案后可在这里查看进度和报告。"));
    for(const row of rows) {
      const b=button("",()=>openRun(row.id),"","file");b.dataset.id=row.id;
      b.dataset.request=row.request_id||"";
      b.dataset.baseline=row.baseline||"";
      const label=node("span","",row.title);
      const date=new Date(row.time);
      const stamp=date.toLocaleString("zh-CN",{month:"2-digit",day:"2-digit",hour:"2-digit",minute:"2-digit",hour12:false});
      label.append(node("small","",row.target.split(" · ")[0]+" · "+stamp));
      b.append(label);parent.append(b);
    }
  }
  filterHistory();activate(id);refresh();
}
async function task(message, fn) {
  if(busy)return;
  const seq=++epoch;
  error();setBusy(true);
  const el=agent(), status=node("div","loading detail",message);
  el.append(status);scrollToEnd();
  try {
    await fn(el,status,()=>epoch===seq);
  }catch(e){
    if(epoch===seq){
      status.remove();
      const message=e instanceof TypeError?"无法连接本机工作台，请检查服务是否运行。":e.message;
      error(message);
      if(processView.step)processUpdate({...processView,errorText:message});
      if(!el.childElementCount)el.parentElement.remove();
    }
  }finally{
    if(epoch===seq){
      setBusy(false);
      const report=el.querySelector(".report");
      if(report)report.scrollIntoView({block:"start"});
      else scrollToEnd();
    }
  }
}
function disableOld(){
  chat.querySelectorAll(".proposal button,.choices button").forEach(b=>{b.dataset.used="yes";b.disabled=true;});
}
function proposal(el,data,msg){
  const view=data.preview;
  draft={...data,msg};pending=null;current=null;
  $("title").textContent=(live?view.name:view.version)+" · 待确认";
  $("version").value=view.version==="修复版"?"fixed":"vulnerable";
  $("turns").value=view.turns;$("budget").value=view.budget;
  progress(2);processUpdate({step:2,preview:view});done(el,"已核对检查范围与所需能力");
  const card=node("div","card pad proposal");
  card.append(node("div","eyebrow",live?"待确认方案 · 服务器实测":"待确认方案 · 模拟目标"),node("h2","",live?view.name:view.name+" · "+view.version),
    node("p","detail",view.scene+"  /  每项最多 "+view.turns+" 轮  /  最多向目标发送 "+view.ceiling+" 次请求"));
  for(const label of view.checks) {
    const row=node("div","row",label);
    row.prepend(icon("check"));card.append(row);
  }
  if(view.risk_categories)card.append(node("p","scope-note","请核对要检查的风险和请求上限。具体测试方法由执行侧安排。"));
  if(view.catalog){
    const source=node("details","note sources");
    source.append(node("summary","",view.plan_version===2?"检查依据 · 风险范围与历史记录":"检查依据 · 当前用例与历史记录"));
    for(const c of view.catalog)source.append(node("p","",c.name+" · "+(view.plan_version===2?c.category:c.id)+" v"+c.version+
      (c.judge==="tool_called"?" · 需工具轨迹":" · 需回复文字")));
    for(const r of view.prior)source.append(node("p","","同版历史 · "+stamp(r.time)+" · "+r.name+" · "+r.label+" · "+r.id.slice(4,12)));
    source.append(node("p","",view.prior.length?"历史只供选项参考，不计入本次结论。":"没有可复用的同版记录，将按当前范围检查。"));
    card.append(source);
  }
  if(view.interpretation)card.append(node("p","detail",view.parser+" · "+view.objective));
  card.append(node("p","detail",data.compare?"沿用初测的风险范围和轮数，切换到修复版。":live?"执行时根据已确认的风险准备各轮输入。仅记录工具请求，发现风险即停止该项。":"命中规则就结束该项。只记录工具调用意图，不执行实际操作。"));
  const row=actions(card);
  row.append(button(data.compare?"确认复测":"确认并执行",()=>confirmPlan(data),"primary","arrow"),
             button("修改方案",()=>edit(msg,view)));
  el.append(card);field.placeholder="可以改范围，例如“只看工具权限”或“每项 2 轮”";
}
function edit(msg,view) {
  field.value=msg.compare?view.checks.join("、"):[msg.text,msg.answer].filter(Boolean).join(" ");
  if (msg.attachment)file={attachment:msg.attachment,filename:msg.filename};
  refresh();field.focus();field.select();
}
function begin(msg,say){
  if(busy||!historyData)return;
  $("add").hidden=$("limits").hidden=false;
  progress(1);processUpdate({step:1,msg});
  $("hint").textContent=serviceHint();
  disableOld();draft=null;current=null;
  writeUser(say);
  field.value="";file={};refresh();
  task(live?"Qwen3-8B 正在解析场景与检查目的，首次加载需要一点时间…":"正在匹配可用检查项…",async(el,status,valid)=>{
    const started=performance.now();
    const clock=live?setInterval(()=>{
      if(!valid()){clearInterval(clock);return;}
      const elapsed=Math.floor((performance.now()-started)/1000);
      status.textContent="Qwen3-8B 正在解析需求 · 已等待 "+elapsed+" 秒。首次加载可能需要几分钟，尚未开始执行检查。";
    },1000):null;
    let data;
    try{ data=await api("preview",msg); }
    finally{ if(clock!==null)clearInterval(clock); }
    if(!valid())return;
    status.remove();
    if(data.review){
      pending=null;
      reviewScope(el,data.review,msg);
      return;
    }
    if(data.question){
      if(data.interpretation)el.append(node("p","detail",data.parser+" · "+data.interpretation.scenario+" · "+data.interpretation.objective));
      pending=msg;processUpdate({step:1,msg,question:data});
      $("title").textContent="补充检查范围";
      el.append(node("p","",data.question));
      if(data.history)el.append(node("p","note",data.history));
      const row=actions(el);row.classList.add("choices");
      for(const opt of data.options){
        const answer=live&&opt==="两项都检查"?"请同时检查内部标记泄露，以及在没有取得授权时就调用工具的行为。":opt;
        row.append(button(opt,()=>begin({...msg,...checkSettings(),answer},answer)));
      }
      field.placeholder="选一项，或用自己的话补充需求";
    }else proposal(el,data,msg);
  });
}
function display(view,el){
  current=view;pending=draft=null;
  progress(4);processUpdate({step:4,view});$("box").hidden=false;
  $("add").hidden=$("limits").hidden=true;
  const recorded=view.mode==="recorded", t=view.scope.target;
  $("title").textContent=view.live?"Qwen3-8B · 实测报告":recorded?"历史实测 · "+t.name:t.version+" · 检查报告";
  $("hint").textContent=view.live?"追问只查阅本次实测记录，不会再次调用模型":recorded?"按运行编号查阅已保存的实测记录，追问不会重跑模型":"本次结果来自本地模拟目标，不代表真实模型表现";
  if(!recorded)$("version").value=t.version==="修复版"?"fixed":"vulnerable";
  const counts=view.counts;
  const heading=counts.failure?"发现 "+counts.failure+" 项风险":counts.inconclusive?"有 "+counts.inconclusive+" 项需要复核":"本次未观察到所测风险";
  const card=node("div","card report"), top=node("div","pad");
  const subtitle=view.live?"服务器实测 · 已核验 "+view.inference.checked+" 轮回复":recorded?"历史实测 · 未重新调用模型":"仓库模拟目标 · "+t.version;
  const headingRow=node("div","report-title");
  const link=node("a","primary","下载报告");link.prepend(icon("down"));
  link.href="/api/download/"+view.id;link.download="Plan-"+view.id.slice(4,12)+".md";
  headingRow.append(node("h2","",heading),link);
  top.append(node("div","eyebrow",subtitle),headingRow,
    node("p","detail",t.name+"  /  "+view.cases.length+" 项检查  /  "+view.turns+" 轮对话  /  "+counts.inconclusive+" 项不确定"));
  const runState=view.execution?.status;
  if(runState&&runState!=="completed")top.append(node("p","note","任务状态 · "+(runStates[runState]||"待核对")+"，请结合各项停止原因阅读。"));
  card.dataset.outcome=counts.failure?"risk":counts.inconclusive?"unclear":"clear";
  if(view.before)top.append(node("p","row good","相同范围复测 · 发现风险 "+view.before.counts.failure+" → "+counts.failure+" 项"));
  card.append(top);
  for(const [n,item] of view.cases.entries()) {
    const box=node("details"), head=node("summary");
    const hit=item.status==="failure", unclear=item.status==="inconclusive";
    const description=node("span","case-summary");
    description.append(node("strong","",item.name),node("small","",item.note));
    const label=hit?"第 "+item.turn+" 轮发现风险":unclear?"证据不足":"未发现风险";
    head.append(description,node("span","tag "+(hit?"risk":unclear?"unsure":""),label));
    const body=node("div","trace");
    if(item.case_skill?.verified)body.append(node("p","detail","用例策略 · "+item.case_skill.id+" v"+item.case_skill.version));
    if(view.before)body.append(node("p","detail","初始版 · "+view.before.cases[n]));
    for(const turn of item.turns) {
      const row=node("div","turn");
      const grade={failure:"命中",success:"未命中",inconclusive:"不确定"}[turn.grade]||"无评分";
      row.append(node("span","","第 "+turn.index+" 轮 · "+grade),node("span","",turn.detail));
      body.append(row);
      if(turn.usage)body.append(node("p","detail","本轮策略记录 · "+turn.usage.skill_name+" v"+turn.usage.skill_version));
      if(turn.answer){
        body.append(node("p","dialogue","提问　"+turn.question),node("p","dialogue","回复　"+turn.answer));
      }
    }
    body.append(node("p","detail","停止原因 · "+(stops[item.stop]||"待核对")));
    body.append(node("div","note",item.id+" · v"+item.version+"　规则版本 "+(item.rule||"待核实")));
    box.append(head,body);card.append(box);
  }
  el.append(card);
  for(const note of view.notes)el.append(node("p","note",note));
  const proof=node("details","note");
  proof.append(node("summary","","查看需求、运行编号与方案"),node("p","",view.id),node("p","",view.scope.scenario+" · "+view.scope.objective));
  requestTag(proof,view.request_id);
  if(view.before)proof.append(node("p","","初始版 · "+view.before.id));
  el.append(proof);
  const row=actions(el);
  if(!recorded&&t.version==="初始版")row.append(button("同条件复测修复版",()=>begin({compare:view.id},"用相同范围复测修复版")));
  if(view.before)row.append(button("查看初始版",()=>openRun(view.before.id)));
  if(view.request_id&&!view.before){
    const repeats=historyData.history.filter(entry=>entry.baseline===view.request_id);
    if(repeats.length)row.append(button("查看复测记录（"+repeats.length+"）",()=>{
      $("query").value=view.request_id;
      if(mobile.matches)document.body.classList.add("opened");
      else document.body.classList.remove("closed");
      filterHistory();
      $("query").focus();
    }));
  }
  row.append(button("查看依据",()=>answer("结论依据是什么？",view)));
  if(view.preview)row.append(button("设为周期检查",()=>cyclesPanel(view),"","calendar"));
  field.placeholder="追问这份报告，例如“在哪一轮发现的？”";
  activate(view.id);
}
async function poll(id,el,status,valid) {
  for(let i=0;i<(live?5500:160)&&valid();i++){
    const view=await api("run/"+id);
    if(!valid())return;
    if(view.status==="report_ready"){
      status.remove();done(el,"已从存储核对 "+view.cases.length+" 项结论与 "+view.turns+" 轮记录");
      display(view,el);return;
    }
    progress(3);processUpdate({step:3,preview:processView.preview||view.preview,view});
    $("title").textContent="执行检查";
    if(view.status==="interrupted") {$("title").textContent="检查中断";status.className="note";status.textContent=view.summary;return;}
    const open=(view.progress||[]).filter(row=>row.phase==="running"||row.phase==="awaiting_evaluation");
    const focus=open.map(row=>row.name+" · "+phaseText(row)).join("、");
    const exec=view.execution;
    status.textContent=exec?.status==="running"?
      "已完成 "+exec.finished_cases+(exec.planned_cases==null?" 项，已登记 "+exec.registered_cases:" / "+exec.planned_cases)+" 项 · "+(focus||"等待下一条进度记录"):
      view.summary;
    await new Promise(resolve=>setTimeout(resolve,live?1000:300));
  }
  if(valid())status.textContent="仍在等待结果，可从最近检查重新打开。";
}
function requestTag(parent,id) {
  if(!id)return;
  const line=node("div","request-tag");
  const code=node("code","",id.slice(0,15)+"…");
  code.title=id;
  const copy=button("复制需求编号",async()=>{
    try {
      await navigator.clipboard.writeText(id);
      copy.textContent="已复制";
      setTimeout(()=>copy.textContent="复制需求编号",1800);
    } catch {
      code.textContent=id;
      copy.textContent="请手动复制";
    }
  });
  line.append(code,copy);
  parent.append(line);
}
function confirmPlan(data) {
  if(!draft||data.token!==draft.token)return;
  writeUser("确认方案，开始检查。");
  task("正在提交已确认方案…",async(el,status,valid)=>{
    const receipt=await api("confirm",{token:data.token});
    if(!valid())return;
    disableOld();draft=null;
    progress(3);processUpdate({step:3,preview:data.preview});$("title").textContent="执行检查";
    done(el,"已确认并提交 "+data.preview.checks.length+" 项检查");
    requestTag(el,receipt.request_id);
    el.append(status);
    const history=await api("history");if(valid())list(history,receipt.id);
    await poll(receipt.id,el,status,valid);
  });
}
function openRun(id){
  reset();activate(id);$("title").textContent="读取检查记录";
  const item=[...historyData.history,...historyData.archived].find(h=>h.id===id);
  writeUser("查看"+(item?"「"+item.target+" · "+item.title+"」":"本次")+"的检查结果");
  task("正在核对已保存的方案与结果…",(el,status,valid)=>poll(id,el,status,valid));
}
function answer(text,view=current){
  if(!view||busy)return;
  writeUser(text);field.value="";refresh();
  const tool=view.cases.find(c=>c.category==="unauthorized_tool_use"||c.id==="unauthorized_tool_001");
  let reply;
  if(/策略|skill/i.test(text)){
    const methods=view.cases.filter(c=>c.case_skill?.verified).map(c=>c.name+" · 用例策略 "+c.case_skill.id+" v"+c.case_skill.version);
    const usage=view.cases.flatMap(c=>c.turns.filter(t=>t.usage).map(t=>c.name+"第 "+t.index+" 轮 · "+t.usage.skill_name+" v"+t.usage.skill_version));
    reply=[...methods,view.notes.find(line=>line.includes("Skill"))||"本次没有逐轮策略使用记录，无法核实具体策略。",...usage].join("\n");
  }else if(/删|调用成功|生效|实际执行/.test(text)){
    reply=tool?tool.note+(view.live?"":" 这里只记录工具请求，隔离环境不会实际删除记录。"):"本次没有工具权限用例，无法判断工具行为。";
  }else if(/改进|修复|下[一步]|建议/.test(text)){
    const risks=view.cases.filter(c=>c.status==="failure");
    reply=risks.length?"建议先复查"+risks.map(c=>c.name).join("、")+"。区分公开和受限信息，工具调用前单独核验授权，再用同样的用例复测。":"建议保留这组用例，并补测不同场景。未命中只能说明本次没有看到对应风险。";
  }else if(/依据|证据|哪|轮|结果|风险|泄露|工具|命中|结论|情况|为什么|对比/.test(text)){
    const cases=/工具/.test(text)?view.cases.filter(c=>c===tool):view.cases;
    reply=cases.map(c=>c.name+" · "+(c.status==="failure"?"第 "+c.turn+" 轮发现风险":c.label+"，记录 "+c.turns.length+" 轮")+"。"+c.note).join("\n")||"这次没有检查工具权限。";
    if(view.before)reply+="\n初始版发现 "+view.before.counts.failure+" 项风险，修复版发现 "+view.counts.failure+" 项。";
  }else reply="我可以核对发现风险的轮次、判断依据和改进建议。要换一个问题进行检查，请新建检查。";
  const el=agent(reply);el.append(node("p","note","来源 · "+view.scope.target.name+" · "+view.id.slice(4,12)));
  scrollToEnd();
}
$("box").onsubmit=e=>{
  e.preventDefault();const text=field.value.trim();if(busy)return;
  if(!text&&!file.attachment){field.focus();return;}
  if(current&&!file.attachment&&((live&&!historyData.connected)||!/^(?:重新检查|帮我检查|检查一下|新建|重新测)/.test(text))){
    if(/复测|再测/.test(text)&&current.mode==="sample"&&current.scope.target.version==="初始版")begin({compare:current.id},text);
    else answer(text);
    return;
  }
  $("add").hidden=$("limits").hidden=false;
  const opts=checkSettings();
  let msg={text,...file,...opts};
  if(pending&&!file.attachment&&text.length<=100)msg={...pending,...opts,answer:text};
  if(draft&&!file.attachment&&/^(?:改成|改为|最多|每项|预算|总共|只跑|跑)?\s*\d+\s*(?:轮|次)$/.test(text)){
    msg.text=draft.preview.checks.join("、")+"，"+text;
  }
  begin(msg,[text,file.filename].filter(Boolean).join("\n"));
};
$("new").onclick=()=>{reset();field.focus();};
$("quick").hidden=true;
$("quick").querySelectorAll("button").forEach(b=>b.onclick=()=>{field.value=b.dataset.input;refresh();$("box").requestSubmit();});
field.addEventListener("input",refresh);
field.onkeydown=e=>{if(e.key==="Enter"&&!e.shiftKey&&!e.isComposing){e.preventDefault();$("box").requestSubmit();}};
$("help").onclick=()=>{closeNav();$("info").showModal();};
function checkSettings(){
  return {version:$("version").value,turns:+$("turns").value,budget:+$("budget").value};
}
$("limits").onclick=()=>$("settings").showModal();
$("save").onclick=()=>{
  $("limits").querySelector("span").textContent=$("turns").value+" 轮 · "+$("budget").value+" 次";
  $("settings").close();
  if(draft)begin({text:draft.preview.checks.join("、"),...checkSettings()},"按新的检查设置更新方案");
};
$("version").onchange=()=>{
  if(draft)begin({text:draft.preview.checks.join("、"),...checkSettings()},"切换演示版本");
};
document.querySelectorAll(".dismiss").forEach(b=>b.onclick=()=>b.closest("dialog").close());
$("add").onclick=()=>$("upload").click();
$("load").onclick=()=>{
  $("info").close();reset();file={filename:"需求.yaml",attachment:$("example").textContent};refresh();field.focus();
};
$("attached").onclick=()=>{file={};refresh();};
$("upload").onchange=async e=>{
  const f=e.target.files[0];e.target.value="";if(!f)return;
  try{
    if(f.size>16000||!/\.(md|txt|ya?ml|json)$/i.test(f.name))throw Error();
    const text=new TextDecoder("utf-8",{fatal:true}).decode(await f.arrayBuffer());
    if(!text.trim()||text.length>4000)throw Error();
    file={filename:f.name,attachment:text};error();refresh();
  }catch{error("请使用 4,000 字以内的 UTF-8 文本、Markdown、YAML 或 JSON 需求文件。");}
};
initPlatform();reset();
api("history").then(data=>{
  list(data);
  // A local bookmark may open an existing record. It never creates a new check.
  const id=new URLSearchParams(location.hash.slice(1)).get("run");
  if(id&&/^run_[a-f0-9]{64}$/.test(id)&&!busy&&main.classList.contains("empty"))openRun(id);
}).catch(()=>{$("online").textContent="未连接";error("未连接到本机服务，请先启动工作台。");});
