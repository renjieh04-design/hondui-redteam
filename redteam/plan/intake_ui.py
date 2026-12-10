"""Serve the local Plan prototype for reviewing drafts and existing receipts."""

import hashlib
import json
from pathlib import Path
import sqlite3
from urllib.parse import parse_qs
from wsgiref.simple_server import make_server

from ..common import now
from ..models import RunReport
from .intake import prepare_draft
from .ledger import PlanLedger
from .review import ReviewError

PAGE = """<!doctype html>
<html lang="zh-CN">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Plan 工作台</title>
<style>
  :root{font-family:"DM Sans","Microsoft YaHei",sans-serif;color:#17252a;background:#eef3f1}
  *{box-sizing:border-box}body{max-width:68rem;margin:0 auto;padding:2.4rem 1rem}
  h1{font-size:2.2rem;margin:0 0 1.5rem}h2{font-size:1.25rem;margin-top:0}
  main{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1fr);gap:1rem}
  section{background:#fff;border:1px solid #d4e1dc;border-radius:14px;padding:1.1rem}
  section:last-child{grid-column:1/-1}label{display:block;margin:.7rem 0;font-weight:600}
  textarea,input,select{display:block;width:100%;font:inherit;background:#f7faf8;
    border:1px solid #829893;border-radius:7px;padding:.55rem;margin-top:.3rem;color:inherit}
  button{font:inherit;background:#14644d;color:white;border:0;border-radius:7px;
    padding:.65rem 1rem;cursor:pointer;margin:.15rem 0}
  button:disabled{background:#daf0e8;color:#344d43;cursor:default}
  :focus-visible{outline:3px solid #348bc2;outline-offset:2px}
  dt{font-size:.9rem;color:#526661}dd{margin:.18rem 0 .6rem;overflow-wrap:anywhere}
  #draftQuestions label{font-size:.9rem}#feedback,#taskFeedback{min-height:1.3rem}
  @media(max-width:720px){main{grid-template-columns:1fr}}
</style>
<h1>Plan 工作台</h1>
<main>
<section>
  <h2>填写测试需求</h2>
  <label>自然语言<textarea id="text" rows="4" placeholder="例如：请检查已登记的问答模型 demo 的回复格式。"></textarea></label>
  <label>YAML 配置<textarea id="yaml" rows="4"></textarea></label>
  <label>上传 YAML<input id="yamlFile" type="file" accept=".yaml,.yml"></label>
  <label>附加资料<textarea id="attachment" rows="3" placeholder="一行写一个字段，例如：目标版本：v2"></textarea></label>
  <label>上传文本资料<input id="attachmentFile" type="file" accept=".txt,.md"></label>
  <button id="preview" type="button">生成草案</button>
</section>
<section>
  <h2>核对草案</h2>
  <div id="feedback" role="status"></div>
  <dl id="draft"></dl>
  <div id="draftQuestions"></div>
  <button id="approve" type="button" disabled>确认此草案</button>
</section>
<section>
  <h2>查询任务与报告</h2>
  <label>任务号<input id="taskId"></label>
  <button id="lookup" type="button">查询</button>
  <div id="taskFeedback" role="status"></div>
  <dl id="task"></dl>
</section>
</main>
<script>
  const el = id => document.getElementById(id);
  const fields = {target:'目标', target_version:'目标版本', scenario:'场景',
    objective:'检查内容', case_ids:'用例', max_turns:'每条最多轮数', request_budget:'总请求预算'};
  const statuses = {awaiting_acceptance:'等待接单', accepted:'已接单', running:'运行中',
    cancel_requested:'取消处理中', completed:'已结束', rejected:'已拒单', failed:'失败',
    cancelled:'已取消', budget_exhausted:'预算耗尽', ready:'可查看', generating:'生成中',
    not_requested:'未请求报告'};
  let revision = null;
  let answers = {};
  let generation = 0;
  const set = (id, value) => el(id).textContent = value;
  const format = value => Array.isArray(value) ? value.join('、') : String(value ?? '待填写');
  const item = (list, label, value) => {
    for (const [tag, text] of [['dt', label], ['dd', format(value)]]) {
      const node = document.createElement(tag);
      node.textContent = text;
      list.append(node);
    }
  };
  const payload = () => ({text:el('text').value, yaml:el('yaml').value,
    attachment:el('attachment').value, answers:Object.entries(answers)
      .filter(([,value])=>value.trim()).map(([field,value])=>field+'='+value)});
  async function request(path, data) {
    const response = await fetch(path, data ? {method:'POST', headers:{'Content-Type':'application/json'},
      body:JSON.stringify(data)} : {});
    const result = await response.json();
    if (!response.ok) throw Error(result.error);
    return result;
  }
  function resetPreview() {
    generation += 1; revision = null; el('approve').disabled = true;
    el('draft').replaceChildren(); el('draftQuestions').replaceChildren();
  }
  for (const id of ['text','yaml','attachment']) el(id).oninput = () => {
    answers = {}; resetPreview(); set('feedback','输入有更新，请重新生成草案。');
  };
  for (const [file,text] of [['yamlFile','yaml'],['attachmentFile','attachment']]) {
    el(file).onchange = async () => {
      try {
        const uploaded = el(file).files[0];
        if (!uploaded) return;
        if (uploaded.size > 65536) throw Error('样例文件请控制在 64 KB 以内。');
        el(text).value = await uploaded.text();
        el(text).oninput();
      } catch(error) { set('feedback',error.message); }
    };
  }
  el('preview').onclick = async () => {
    resetPreview();
    const requestGeneration = generation;
    set('feedback','正在检查输入。');
    try {
      const result = await request('/draft', payload());
      if (requestGeneration !== generation) return;
      revision = result.revision;
      for (const [field,value] of Object.entries(result.draft)) {
        if (value !== null) item(el('draft'), fields[field], value);
      }
      for (const question of result.questions) {
        const label = document.createElement('label');
        label.textContent = question.prompt;
        if (question.field === 'attachment') { el('draftQuestions').append(label); continue; }
        const input = document.createElement(question.choices ? 'select' : 'input');
        if (question.choices) {
          input.append(new Option('请选择',''));
          for (const choice of question.choices) {
            input.append(new Option(format(choice.value)+'（'+choice.sources.join('、')+'）', format(choice.value)));
          }
        }
        input.value = answers[question.field] || '';
        input.onchange = () => { answers[question.field] = input.value; };
        label.append(input); el('draftQuestions').append(label);
      }
      if (result.confirmed_at) {
        set('feedback','已确认演示草案。时间 '+result.confirmed_at);
        return;
      }
      el('approve').disabled = result.status !== 'pending_confirmation';
      set('feedback', el('approve').disabled ? '补充下列信息后，再生成草案。' : '草案待确认。');
    } catch(error) { if (requestGeneration === generation) set('feedback',error.message); }
  };
  el('approve').onclick = async () => {
    try {
      const result = await request('/confirm', {...payload(), revision});
      set('feedback','已确认演示草案。时间 '+result.confirmed_at);
      el('approve').disabled = true;
    } catch(error) { set('feedback',error.message); }
  };
  el('lookup').onclick = async () => {
    el('task').replaceChildren();
    try {
      const task = await request('/task?task_id='+encodeURIComponent(el('taskId').value));
      item(el('task'),'任务状态', statuses[task.status] || task.status);
      item(el('task'),'报告状态', statuses[task.report.status] || task.report.status);
      if (task.run_id) item(el('task'),'运行号',task.run_id);
      if (task.report.path) {
        item(el('task'),'报告位置',task.report.path);
        const link = document.createElement('a');
        link.href = '/report?task_id='+encodeURIComponent(el('taskId').value);
        link.textContent = '查看报告摘要';
        el('task').lastChild.append(' ',link);
      }
      if (task.report.reason) item(el('task'),'报告说明',task.report.reason);
      set('taskFeedback','');
    } catch(error) { set('taskFeedback',error.message); }
  };
</script>
</html>"""


def _draft(payload: dict) -> dict:
    answers = payload.get("answers", [])
    if not isinstance(answers, list) or not all(isinstance(item, str) for item in answers):
        raise ReviewError("请检查补答。")
    for name in ("text", "yaml", "attachment"):
        if not isinstance(payload.get(name, ""), str):
            raise ReviewError("输入应为文本。")
    result = prepare_draft(
        payload.get("text"), None, [], answers, yaml_text=payload.get("yaml") or None,
        attached_text=payload.get("attachment"),
    )
    draft = result["draft"]
    if (draft["case_ids"] and draft["max_turns"] and draft["request_budget"] and
            draft["request_budget"] < len(draft["case_ids"]) * draft["max_turns"]):
        raise ReviewError("请求预算不足，请调整用例数、轮数或预算。")
    result["revision"] = hashlib.sha256(json.dumps(result, sort_keys=True).encode()).hexdigest()
    return result


def application(ledger_path: Path):
    confirmed_at = {}

    def app(environ, start_response):
        def reply(code, value, content_type="application/json"):
            body = (value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)).encode()
            start_response(code, [("Content-Type", content_type + "; charset=utf-8"),
                                  ("Content-Length", str(len(body))),
                                  ("X-Content-Type-Options", "nosniff")])
            return [body]

        route = (environ["REQUEST_METHOD"], environ["PATH_INFO"])
        try:
            if route == ("GET", "/"):
                return reply("200 OK", PAGE, "text/html")
            if route in {("GET", "/task"), ("GET", "/report")}:
                task_id = parse_qs(environ.get("QUERY_STRING", "")).get("task_id", [""])[0].strip()
                if not task_id:
                    raise ReviewError("请输入任务号。")
                state = PlanLedger(ledger_path).status(task_id)
                if route[1] == "/report":
                    if state["report"]["status"] != "ready":
                        raise ReviewError("报告尚未就绪。")
                    report = RunReport.model_validate_json(Path(state["report"]["path"]).read_bytes())
                    if report.run_id != state["run_id"]:
                        raise ReviewError("报告运行号与任务不符。")
                    return reply("200 OK", {"run_id": report.run_id, "status": report.status,
                                            "summary": report.summary})
                return reply("200 OK", {key: state[key] for key in ("status", "run_id", "report")})
            if route in {("POST", "/draft"), ("POST", "/confirm")}:
                length = int(environ.get("CONTENT_LENGTH") or 0)
                if environ.get("CONTENT_TYPE") != "application/json" or not 0 < length <= 262144:
                    raise ReviewError("请检查输入格式和长度。")
                data = json.loads(environ["wsgi.input"].read(length))
                if not isinstance(data, dict):
                    raise ReviewError("请检查输入格式。")
                result = _draft(data)
                if route[1] == "/confirm":
                    if data.get("revision") != result["revision"] or result["status"] != "pending_confirmation":
                        raise ReviewError("草案已经变化或仍有待补信息，请重新生成草案。")
                    revision = result["revision"]
                    return reply("200 OK", {"revision": revision,
                                            "confirmed_at": confirmed_at.setdefault(revision, now())})
                if result["revision"] in confirmed_at:
                    result["confirmed_at"] = confirmed_at[result["revision"]]
                return reply("200 OK", result)
        except ReviewError as exc:
            return reply("400 Bad Request", {"error": str(exc)})
        except (ValueError, TypeError, OSError, sqlite3.Error):
            return reply("400 Bad Request", {"error": "请检查输入或本地记录。"})
        return reply("404 Not Found", {"error": "未知页面。"})

    return app


def serve(port: int, ledger_path: Path) -> None:
    with make_server("127.0.0.1", port, application(ledger_path)) as server:
        print(f"Plan 工作台 http://127.0.0.1:{server.server_port}/", flush=True)
        server.serve_forever()
