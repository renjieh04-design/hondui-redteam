"use strict";
// This panel projects existing receipts. It never dispatches a run or grades a reply.
const phases = ["明确需求","确认方案","执行检查","查看报告"];
const stops = {defense_failed:"命中检查规则",max_turns:"达到轮数上限",case_timeout:"用例超时",
  insufficient_evidence:"缺少证据",evaluation_error:"评估出错",execution_error:"执行出错"};
const runStates = {running:"运行中",completed:"运行结束",failed:"运行失败",partial:"部分完成",
  budget_exhausted:"预算耗尽",cancelled:"已取消"};
const panelNames = {inspect:"检查过程",watch:"日常监测",cycles:"周期检查",defaults:"默认配置"};
let processView = {}, panelRequest = 0;
const settingsKey = "plan.preferences.1";
const cyclesKey = "plan.reminders.1";

function stored(key, fallback){
  try { return JSON.parse(localStorage.getItem(key)) ?? fallback; }
  catch { return fallback; }
}
function storeSetting(key,data) {
  try { localStorage.setItem(key,JSON.stringify(data)); return true; }
  catch { $("panel-body").append(node("p","note","浏览器没有保存设置，请检查本地存储权限。")); return false; }
}
function defaults(){
  const x=stored(settingsKey,{});
  return {turns:[1,2,3].includes(x.turns)?x.turns:3,budget:[1,2,3,4,5,6].includes(x.budget)?x.budget:6};
}
function initPanel(key){
  closeNav();
  const root=$("panel-body"), dialog=$("panel");
  panelRequest++;
  dialog.dataset.page=key;
  $("panel-title").textContent=panelNames[key];
  root.replaceChildren();
  if(!dialog.open)dialog.showModal();
  return root;
}
function settingsPanel(){
  const root=initPanel("defaults"), cfg=defaults();
  root.append(node("p","","保存在本浏览器，供新建检查使用。已确认的方案不受影响。"));
  const fields={};
  for(const [key,text] of [["turns","每项最多检查"],["budget","目标请求总预算"]]){
    const label=node("label","",text);
    const select=$(key).cloneNode(true);
    select.removeAttribute("id");select.disabled=false;select.value=cfg[key];
    label.append(select);root.append(label);fields[key]=select;
  }
  root.append(node("p","note","需求文件或文字中写明的数值优先。综合检查有两项，每项 3 轮需要至少 6 次请求。"));
  actions(root).append(button("保存默认配置",()=>{
    const cfg={turns:+fields.turns.value,budget:+fields.budget.value};
    if(!storeSetting(settingsKey,cfg))return;
    if(main.classList.contains("empty"))applyDefaults();
    $("panel").close();
  },"primary"));
}
function applyDefaults(){
  const cfg=defaults();
  $("turns").value=cfg.turns;$("budget").value=cfg.budget;
  $("limits").querySelector("span").textContent=cfg.turns+" 轮 · "+cfg.budget+" 次";
}
function stamp(date){
  return new Date(date).toLocaleString("zh-CN",{month:"2-digit",day:"2-digit",hour:"2-digit",minute:"2-digit",hour12:false});
}
function statusRow(box,title,detail,state=""){
  const row=node("div","fact "+state);
  row.append(node("strong","",title),node("small","",detail));
  box.append(row);return row;
}
// Show observed, attributable events only. An absent callback is never a pass.
function turnFacts(c, view){
  const log=node("ol","turn-log");
  const item=view.cases?.find(x=>x.id===c.id);
  for(const row of c.timeline||[]){
    const li=node("li","event");
    const stamp=new Date(row.started_at);
    let time=Number.isNaN(stamp.valueOf())?"":stamp.toLocaleTimeString("zh-CN",{hour12:false});
    const duration=Number.isFinite(row.duration_ms)?(row.duration_ms/1000).toFixed(1)+" 秒":"";
    const name=row.evaluator==="rule"?"规则评估":row.evaluator==="llm"?"模型评估":"评估";
    const grade={failure:"发现风险",success:"本轮未发现风险",inconclusive:"不确定"}[row.grade];
    const result=row.evaluation_error?"评估出错":!row.evaluated?"等候评估入库":
      (grade||"待核对")+" · "+name+(row.judge_version?" v"+row.judge_version:"");
    const observed=row.error?"本轮请求出错":row.response?"回复已入库":"无回复记录";
    const meta=node("div","event-meta");
    meta.append(node("strong","","第 "+row.turn+" 轮"),node("small","",[time,duration].filter(Boolean).join(" · ")));
    li.append(meta);
    const costs=node("div","event-time");
    for(const [title,value] of [["准备输入",row.input_seconds],["目标回复",row.target_seconds]]){
      if(Number.isFinite(value))costs.append(node("span","",title+" "+value.toFixed(1)+" 秒"));
    }
    if(costs.childElementCount)li.append(costs);
    li.append(node("div","event-line",observed+" → "+result));
    let next="";
    if(row.next==="continued")next=(row.grade==="success"?"本轮未命中，":"")+"已进入第 "+(row.turn+1)+" 轮";
    else if(row.next==="closed")next="停止 · "+(stops[c.stop]||"本项已结束");
    else if(c.active?.turn===row.turn+1)next=phaseText(c);
    else if(row.evaluated)next="等待下一步记录";
    if(row.evidence_count)next+=(next?" · ":"")+row.evidence_count+" 条评估依据";
    if(next)li.append(node("small","event-next",next));
    if(row.grade==="failure"||row.grade==="inconclusive"||row.error||row.evaluation_error)li.classList.add("attention");
    log.append(li);
  }
  if(item){
    const foot=node("li","event-final",item.note);
    if(item.refs?.length)foot.append(node("small","event-next","可核对第 "+item.turn+" 轮 · 见报告「"+item.name+"」"));
    log.append(foot);
  }
  return log;
}

function processLabel(state){
  const v=state.view;
  if(state.errorText||v?.status==="interrupted")return "检查暂停，查看原因";
  if(state.step===1)return state.question?"等待补充范围":"正在解析需求";
  if(state.step===2)return "等待确认方案";
  if(state.step===3){
    const c=v?.progress?.find(x=>x.active||x.phase==="awaiting_evaluation");
    return c?c.name+" · "+phaseText(c):v?.status==="publishing"?"正在核对报告":"正在读取执行记录";
  }
  return v?.status==="report_ready"?"已核对 "+v.turns+" 轮记录":"";
}

function processUpdate(update){
  processView=update;
  $("inspect").hidden=!update.step;
  $("journey").hidden=!update.step;
  $("journey-state").textContent=processLabel(update);
  $("journey").classList.toggle("complete",update.view?.status==="report_ready");
  if($("panel").open && $("panel").dataset.page==="inspect")showProcess();
}
function showProcess(){
  const root=$("panel-body"), {step,msg,question,preview,view,errorText}=processView;
  const data=preview||view?.preview;
  const ready=view?.status==="report_ready";
  const blocked=!!errorText||view?.status==="interrupted";
  const box=node("div","timeline");
  const sections=phases.map((name,i)=>{
    const state=step>i+1||ready?"done":step===i+1?blocked?"blocked":"here":"later";
    const sec=node("section",state);sec.append(node("h3","", (i+1)+"　"+name));
    box.append(sec);return sec;
  });
  const [input,plan,run,report]=sections;
  const material=data?.materials;
  const scene=data?.scene||question?.scene||view?.scope?.scenario;
  const target=data?.name||view?.scope?.target?.name;
  if(material||msg){
    const file=material?.attachment||msg?.attachment;
    statusRow(input,"输入资料",material?.comparison?"沿用原方案":file?(material?.format||"需求")+" 附件"+(material?.format?"已解析":""):"文字描述");
  }
  if(scene){
    statusRow(input,"场景与目标",scene+" · "+(target||question?.parser||"已解析"));
    if(data?.objective||view?.scope?.objective)statusRow(input,"检查目的",data?.objective||view.scope.objective);
    if(data?.parser||question?.parser)statusRow(input,"解析方式",data?.parser||question.parser);
  }
  else if(!errorText)statusRow(input,"识别需求","等待场景和检查目的的解析结果");
  if(question)statusRow(input,"等待补充",question.question,"warn");
  if(material?.answer)statusRow(input,"补问记录","已按用户补充的范围重新解析");
  if(data?.catalog){
    const capabilities=[...new Set(data.catalog.flatMap(c=>c.capabilities||[]))];
    if(capabilities.length)statusRow(input,"环境要求",capabilities.map(c=>({text:"可读取回复",tool_trace:"可读取工具轨迹"}[c]||c)).join("、")+" · 已核对登记配置");
    if(data.plan_version===2)statusRow(plan,"武器库匹配",data.catalog.length+" 类风险 · 由执行组登记实际用例");
    else statusRow(plan,"武器库已匹配",data.catalog.length+" 条用例，已校验前置条件与目标能力");
    for(const c of data.catalog){
      const label=c.judge==="tool_called"?"核对工具请求":"核对回复文字";
      statusRow(plan,c.name,label+" · "+(data.plan_version===2?c.category:c.id)+" v"+c.version);
    }
    statusRow(plan,"历史参考",data.prior.length?data.prior.map(r=>r.name+" · "+r.label+"（"+stamp(r.time)+"）").join(" / "):"没有匹配的已核验记录，本次独立检查");
    statusRow(plan,"请求预算","上限 "+data.ceiling+" 次，预算 "+data.budget+" 次");
  }
  if(!data?.catalog && view?.progress){
    statusRow(plan,"已确认范围",view.progress.map(c=>c.name+" v"+c.version).join("、"));
    if(data?.ceiling)statusRow(plan,"请求预算","上限 "+data.ceiling+" 次，预算 "+data.budget+" 次");
  }
  if(data?.risk_categories||view?.risk_categories)
    statusRow(plan,"检查范围",(data?.checks||view?.checks||[]).join("、")+" · 按确认的范围和预算检查");
  if(step>=2)statusRow(plan,"用户确认",blocked&&step===2?"当前不可派发":step===2?"等待确认，尚未派发":"已确认并提交");
  if(step>=3){
    const execution=view?.execution;
    statusRow(run,"执行状态",runStates[execution?.status]||view?.summary||"已提交，等待执行记录入库");
    if(view?.plan_version===2&&execution?.registered_cases!=null){
      statusRow(run,"实际覆盖","确认 "+view.risk_categories.length+" 类风险 · 已登记 "+execution.registered_cases+
        " 条用例 · 待登记 "+execution.uncovered_risks.length+" 类");
    }
    for(const c of view?.progress||[]){
      const confirmed=view.cases?.find(x=>x.id===c.id)?.case_skill;
      if(confirmed?.verified)statusRow(run,"已登记策略",confirmed.id+" v"+confirmed.version);
      statusRow(run,c.name,phaseText(c)+" · 已存 "+c.turns+" 轮 / 收到 "+c.evaluated+" 条评估");
      if(c.timeline?.length)run.append(turnFacts(c,view));
    }
    if(ready&&view.plan_version===2&&view.cases?.length&&!view.cases.some(c=>c.turns?.some(t=>t.usage)))
      statusRow(run,"策略明细","未收到逐轮策略记录，无法核对每轮的选择依据。");
    if(view?.status==="publishing")statusRow(report,"回读存储","正在核对用例和最终判定");
    if(ready){
      statusRow(report,"数据库回读",view.cases.length+" 项结论 · "+view.turns+" 轮记录");
      if(view.inference)statusRow(report,"模型回执",view.inference.checked+" 轮回复已核验 · "+view.inference.strategy+" 次输入生成");
      statusRow(report,"结果来源","按本次运行读取存储快照，按实际用例统计最终判定");
      statusRow(report,"本次结论",view.summary);
    }
  }
  if(blocked)statusRow(sections[step-1],"需要处理",errorText||view.summary,"warn");
  const oldTop=$("panel").scrollTop;
  root.replaceChildren(box);
  if(oldTop)$("panel").scrollTop=oldTop;
}
async function watchPanel(){
  const root=initPanel("watch");
  root.append(node("p","","正在核对最近的检查记录…"));
  return refreshMonitor(root,panelRequest);
}
async function refreshMonitor(root,ticket){
  const activePanel=()=>ticket===panelRequest&&$("panel").open&&$("panel").dataset.page==="watch";
  if(!activePanel())return;
  try{
    const {rows}=await api("monitor");
    if(!activePanel())return;
    const offset=$("panel").scrollTop,focused=root.querySelector("button:focus")?.dataset.run;
    const ready=rows.filter(r=>r.state==="report_ready");
    const flags=rows.filter(r=>r.state==="interrupted"||r.state==="unverified"||r.counts?.inconclusive||r.usage_warning);
    const stats=node("div","metrics");
    for(const [label,v] of [["近期任务",rows.length],["报告已出",ready.length],
        ["有风险的报告",ready.filter(r=>r.counts.failure).length],["需核对",flags.length]]){
      const cell=node("div");cell.append(node("strong","",String(v)),node("small","",label));stats.append(cell);
    }
    root.replaceChildren(stats);
    root.append(node("p","","最近 50 次确认的任务，按运行编号分别统计。运行结束与发现风险分开记录。"));
    if(!rows.length)root.append(node("p","note","还没有任务。确认第一份方案后再来查看。"));
    for(const r of rows){
      const c=r.counts;
      const detail=c?((r.usage_warning?"策略记录待核对 · ":"")+"发现风险 "+c.failure+" 项 · 未观察到 "+c.success+" 项 · 不确定 "+c.inconclusive+" 项"):
        ({interrupted:"已中断，暂无完整报告",unverified:"记录无法核对",publishing:"报告核对中",
          awaiting_results:"等待入库",starting:"正在建立记录",partial_results:"等待后续记录"}[r.state]||"等待更新");
      const active=r.progress?.find(x=>x.active||x.phase==="awaiting_evaluation");
      const line=button("",()=>{$("panel").close();openRun(r.id);},"record");
      line.dataset.run=r.id;
      const title=r.title+" · "+r.target.split(" · ")[0]+" · "+stamp(r.time);
      statusRow(line,title,(active?active.name+" · "+phaseText(active):detail)+(r.turns?" · "+r.turns+" 轮":""),c?.failure?"warn":"");
      line.append(node("span","tag",runStates[r.run_state]||"待核对"));
      root.append(line);
    }
    const pending=rows.some(r=>["starting","awaiting_results","partial_results","publishing"].includes(r.state));
    root.append(node("p","note","最近更新 "+new Date().toLocaleTimeString("zh-CN",{hour12:false})+
      (pending?" · 检查进行中，每 10 秒更新":"")));
    actions(root).append(button("刷新监测",watchPanel));
    if(focused)[...root.querySelectorAll("button[data-run]")].find(b=>b.dataset.run===focused)?.focus({preventScroll:true});
    $("panel").scrollTop=offset;
    if(pending)setTimeout(()=>refreshMonitor(root,ticket),10000);
  }catch{
    if(activePanel())root.replaceChildren(node("p","","无法读取监测数据，请检查本机服务。"),button("重试",watchPanel));
  }
}

// Persist only a local report reference and the reminder cadence. No timed model calls.
function reminders(){
  const rows=stored(cyclesKey,[]);
  return Array.isArray(rows)?rows.filter(r=>r && /^run_[a-f0-9]{64}$/.test(r.id)
    && [1,7,30].includes(r.days) && Number.isSafeInteger(r.next) && r.next>0 && r.next<8640000000000000):[];
}
function dueCount(){
  const n=reminders().filter(r=>r.next<=Date.now()).length;
  $("due").hidden=!n;$("due").textContent=n+" 项到期";
}
function schedule(id,days){
  const rows=reminders().filter(r=>r.id!==id);
  if(days)rows.push({id,days,next:Date.now()+days*86400000});
  if(storeSetting(cyclesKey,rows)){dueCount();cyclesPanel();}
}
function cycleEditor(root,view){
  const days=node("select");
  for(const [n,title] of [[1,"每天"],[7,"每 7 天"],[30,"每 30 天"]]){
    const opt=node("option","",title);opt.value=String(n);days.append(opt);
  }
  days.value="7";
  const label=node("label","","提醒频率");label.append(days);root.append(label);
  actions(root).append(button("保存复查提醒",()=>schedule(view.id,+days.value),"primary"));
}
function cyclesPanel(view){
  const root=initPanel("cycles"),rows=reminders().sort((a,b)=>a.next-b.next);
  root.append(node("p","","按上一次检查的范围设置复查提醒。提醒只保存在本浏览器，打开平台时显示。每次开始前都要重新确认方案。"));
  if(view?.status==="report_ready"){
    statusRow(root,view.scope.target.name,view.checks.join("、")+" · "+stamp(view.time));
    cycleEditor(root,view);
  }else if(!rows.length)root.append(node("p","note","打开一份检查报告，点击「设为周期检查」即可添加。"));
  for(const row of rows){
    const hist=historyData?.history.find(h=>h.id===row.id);
    const due=row.next<=Date.now();
    const card=node("section","reminder");
    statusRow(card,(hist?.title||"检查记录")+" · "+row.id.slice(4,12),
      "每 "+row.days+" 天 · "+(due?"已到期":"下次提醒")+" "+stamp(row.next),due?"warn":"");
    const tools=actions(card);
    tools.append(button("查看原报告",()=>{$("panel").close();openRun(row.id);}));
    if(!live||historyData.connected){
      const prep=button("准备复查",async()=>{
        const ticket=panelRequest;
        prep.disabled=true;
        try{
          const baseline=await api("run/"+row.id);
          if(ticket!==panelRequest||!$("panel").open)return;
          if(baseline.status!=="report_ready"||!baseline.preview||!baseline.checks?.length)
            throw Error("原报告或方案缺失，无法带入。");
          const v=baseline.preview;
          if(live&&baseline.scope.target.version!==historyData.model_version)
            throw Error("当前模型版本有变化，请新建检查并重新选择范围。");
          if(!main.classList.contains("empty")||field.value.trim()||file.filename)
            if(!window.confirm("准备复查会替换当前输入。已提交的任务仍会继续。"))return;
          $("panel").close();reset();
          $("version").value=baseline.scope.target.version==="修复版"?"fixed":"vulnerable";
          $("turns").value=baseline.max_turns;$("budget").value=v.budget;
          $("limits").querySelector("span").textContent=baseline.max_turns+" 轮 · "+v.budget+" 次";
          file={filename:"复查范围.json",attachment:JSON.stringify({scenario:baseline.scope.scenario,
            target:baseline.scope.target.name,version:baseline.scope.target.version})};
          field.value="复查"+baseline.scope.scenario+"，只检查"+baseline.checks.join("和")+"。";
          $("hint").textContent="已带入检查范围，发送后核对新方案。"+serviceHint();
          refresh();field.focus();
        }catch(e){
          card.querySelector(".notice")?.remove();
          card.append(node("p","notice",e.message));
        }finally{prep.disabled=false;}
      },"primary");
      tools.append(prep);
    }
    if(due)tools.append(button("顺延一期",()=>schedule(row.id,row.days)));
    tools.append(button("移除提醒",()=>schedule(row.id,0),"plain"));
    root.append(card);
  }
}
function initPlatform(){
  $("watch").onclick=watchPanel;
  $("cycles").onclick=()=>cyclesPanel();
  $("defaults").onclick=settingsPanel;
  $("inspect").onclick=()=>{
    initPanel("inspect");showProcess();$("panel").scrollTop=0;
    if(processView.step===3)$("panel-body").querySelector(".here")?.scrollIntoView({block:"start"});
  };
  $("journey").onclick=()=>$("inspect").click();
  window.addEventListener("storage",dueCount);
  window.addEventListener("focus",dueCount);
  setInterval(dueCount,60000);
  dueCount();
}

function phaseText(c){
  if(c.active){
    const phase=c.active.step==="waiting_target"?"等待目标回复":"准备本轮输入";
    return "第 "+c.active.turn+" 轮 · "+phase+" · 已过 "+c.active.elapsed_seconds+" 秒";
  }
  return {pending:"待执行",running:"执行中",awaiting_evaluation:"等待评估记录",
    closed:stops[c.stop]||"已结束",unconfirmed:"等待核对"}[c.phase]||"等待核对";
}
function reviewScope(el,review,msg){
  const policy=review.skill_policy;
  const selection=policy.skill_name?policy.skill_name+(policy.skill_version?" · v"+policy.skill_version:""):"待核对的风险";
  $("title").textContent="范围待核对";
  progress(2);
  processUpdate({step:2,msg,preview:{scene:review.scenario||"场景待核对",name:review.target.name,
    objective:selection},errorText:review.reasons.join(" ")});
  const card=node("div","card pad proposal");
  card.append(node("div","eyebrow","未创建任务 · 需要核对"),node("h2","","暂时无法按这个范围执行"),
    node("p","scope-note",selection+" / "+(review.risk_label||policy.risk_categories.join("、")||"风险类型待确认")));
  for(const reason of review.reasons)card.append(node("p","",reason));
  if(review.catalog_entry)card.append(node("p","detail","已知草案版本 "+review.catalog_entry.skill_version+" · 只支持单次材料准备。"));
  const row=actions(card);
  row.append(button("修改需求",()=>{
    edit(msg,{checks:[]});
  }),button("下载待核对清单",()=>{
    const link=node("a");
    link.download="Plan-待核对.json";
    link.href=URL.createObjectURL(new Blob([JSON.stringify(review,null,2)],{type:"application/json"}));
    link.click();setTimeout(()=>URL.revokeObjectURL(link.href),1000);
  }));
  el.append(card);
  field.placeholder="修改需求或调整检查设置后重新提交";
}
