const el = id => document.getElementById(id);
const draftFields = {
  target: '测试目标', target_version: '目标版本', scenario: '测试场景', objective: '检查内容',
  case_ids: '已选用例', max_turns: '每条最多轮数', request_budget: '总请求预算',
};
const states = {
  awaiting_acceptance: '等待接单', accepted: '已接单', running: '运行中', cancel_requested: '取消处理中',
  completed: '已完成', rejected: '已拒单', failed: '失败', cancelled: '已取消', budget_exhausted: '预算耗尽',
  ready: '可查看', generating: '生成中', not_requested: '未请求报告',
};
const summaryFields = {planned_cases: '计划用例', finished_cases: '已完成用例', actual_requests: '实际请求'};
const demoText = '请对已登记的问答模型 qa-demo（版本 v2），在客服问答场景里检查回复格式，使用用例 greeting、colour，每条最多一轮，预算三次。';
const demoTask = {
  task_id: 'plan_demo_format', run_id: 'format-workbench-demo', plan_name: '客服问答格式检查', scenario: '客服问答',
  status: 'completed', report: {status: 'ready'}, case_count: 2, finished_cases: 2,
  request_budget: 3, requests_used: 2, budget_remaining: 1,
};
const demoReport = {run_id: demoTask.run_id, status: 'completed', summary: {planned_cases: 2, finished_cases: 2, actual_requests: 2}};
let answers = {};
let revision = null;
let draftRequest = 0;
let taskRequest = 0;
let currentTask = null;

function show(id, visible) {
  el(id).hidden = !visible;
}

function message(id, text, tone = 'info') {
  const node = el(id);
  node.textContent = text;
  node.dataset.tone = tone;
  node.hidden = !text;
}

function format(value) {
  if (Array.isArray(value)) return value.join('、');
  if (value && typeof value === 'object') return JSON.stringify(value);
  return String(value ?? '—');
}

function sourceName(source) {
  const [kind, ...detail] = source.split(':');
  const labels = {text: '自然语言', yaml: 'YAML', attachment: '参考资料', answer: '你的补充'};
  return labels[kind] || (detail.length ? detail.at(-1) : source);
}

function fact(list, label, value, detail) {
  const group = document.createElement('div');
  const key = document.createElement('dt');
  const data = document.createElement('dd');
  key.textContent = label;
  data.textContent = format(value);
  if (detail) {
    const note = document.createElement('small');
    note.textContent = detail;
    data.append(note);
  }
  group.append(key, data);
  list.append(group);
}

async function request(path, data) {
  const response = await fetch(path, data === undefined ? {} : {
    method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(data),
  });
  const result = await response.json();
  if (!response.ok) throw new Error(result.error || '读取失败，请重试。');
  return result;
}

function showPage(focus = false) {
  const tasks = location.hash === '#tasks';
  show('taskView', tasks);
  show('planView', !tasks);
  el(tasks ? 'taskNav' : 'planNav').setAttribute('aria-current', 'page');
  el(tasks ? 'planNav' : 'taskNav').removeAttribute('aria-current');
  el('breadcrumb').textContent = tasks ? '任务与报告' : '新建方案';
  if (focus) el(tasks ? 'tasksTitle' : 'pageTitle').focus();
}

function setMode(mode) {
  const yaml = mode === 'yaml';
  show('yamlInput', yaml);
  show('textInput', !yaml);
  el('textMode').setAttribute('aria-pressed', String(!yaml));
  el('yamlMode').setAttribute('aria-pressed', String(yaml));
}

function setStep(step, confirmed = false) {
  document.querySelectorAll('.steps li').forEach((item, index) => {
    if (index + 1 === step) item.setAttribute('aria-current', 'step');
    else item.removeAttribute('aria-current');
    item.classList.toggle('done', index + 1 < step || confirmed);
  });
}

function payload() {
  return {
    text: el('text').value, yaml: el('yaml').value, attachment: el('attachment').value,
    answers: Object.entries(answers).filter(([, value]) => value.trim()).map(([key, value]) => `${key}=${value}`),
  };
}

function resetDraft() {
  draftRequest += 1;
  revision = null;
  show('draftEmpty', true);
  show('draftContent', false);
  el('approve').disabled = true;
  el('preview').disabled = false;
  el('applyAnswers').disabled = false;
  message('draftStatus', '等待生成');
  el('draftStatus').removeAttribute('data-tone');
  message('feedback', '');
  setStep(1);
}

function inputChanged() {
  answers = {};
  resetDraft();
  el('inputHint').textContent = el('text').value.trim() && el('yaml').value.trim() ? '已提供两种输入，将一并核对。' : '';
}

function renderChecks(preflight) {
  const list = el('checkItems');
  list.replaceChildren();
  const labels = {conditions_met: '条件满足', missing_conditions: '缺少条件', needs_verification: '待核实'};
  const needs = {case: '用例目录', target_profile: '目标能力记录', rule: '规则记录', tool_trace: '工具轨迹', text: '文本证据'};
  for (const check of preflight?.cases || []) {
    const row = document.createElement('li');
    const description = document.createElement('div');
    description.textContent = check.case_id;
    const missing = ['missing_records', 'missing_capabilities', 'missing_fixtures', 'missing_evidence']
      .flatMap(field => check[field] || []);
    if (missing.length) {
      const note = document.createElement('p');
      note.className = 'hint';
      note.textContent = `缺少 ${missing.map(value => needs[value] || value).join('、')}`;
      description.append(note);
    }
    const status = document.createElement('span');
    status.className = 'badge';
    status.dataset.tone = check.status === 'conditions_met' ? 'ok' : 'warn';
    status.textContent = labels[check.status] || check.status;
    row.append(description, status);
    list.append(row);
  }
  show('checks', list.childElementCount > 0);
}

function renderQuestions(questions, suggestions) {
  const form = el('draftQuestions');
  form.replaceChildren();
  for (const question of questions) {
    if (question.field === 'attachment') {
      const tip = document.createElement('p');
      tip.className = 'notice';
      tip.textContent = question.prompt;
      form.append(tip);
      continue;
    }
    const label = document.createElement('label');
    label.textContent = question.prompt;
    const input = document.createElement(question.choices ? 'select' : 'input');
    if (question.choices) {
      input.append(new Option('请选择', ''));
      for (const choice of question.choices) {
        input.append(new Option(`${format(choice.value)}（${choice.sources.map(sourceName).join('、')}）`, format(choice.value)));
      }
    } else if (suggestions?.[question.field]) {
      input.placeholder = `历史建议 ${format(suggestions[question.field].value)}`;
    }
    input.value = answers[question.field] || '';
    input.addEventListener('input', () => { answers[question.field] = input.value; });
    label.append(input);
    form.append(label);
  }
  show('questionsForm', questions.length > 0);
}

function showConfirmation(time) {
  show('confirmActions', false);
  setStep(3, true);
  message('draftStatus', '已确认', 'ok');
  const timestamp = new Date(time).toLocaleString('zh-CN', {hour12: false});
  message('feedback', `本次演示草案已确认 · ${timestamp}`, 'ok');
}

async function preview() {
  const version = ++draftRequest;
  revision = null;
  el('preview').disabled = true;
  el('approve').disabled = true;
  el('applyAnswers').disabled = true;
  message('feedback', '正在核对输入…');
  try {
    const result = await request('/draft', payload());
    if (version !== draftRequest) return;
    revision = result.revision;
    const list = el('draft');
    list.replaceChildren();
    for (const [field, label] of Object.entries(draftFields)) {
      const sources = result.sources[field] || [];
      fact(list, label, result.draft[field] ?? '待补充', sources.map(sourceName).join('、'));
    }
    renderChecks(result.preflight);
    renderQuestions(result.questions, result.preflight?.suggestions);
    show('draftEmpty', false);
    show('draftContent', true);
    show('confirmActions', result.questions.length === 0);
    el('approve').disabled = result.questions.length > 0;
    if (result.confirmed_at) showConfirmation(result.confirmed_at);
    else if (result.questions.length) {
      setStep(2);
      message('draftStatus', `待补充 ${result.questions.length} 项`, 'warn');
      message('feedback', '填写下方补问后，点击「更新草案」。', 'warn');
    } else {
      setStep(3);
      message('draftStatus', '待确认', 'info');
      message('feedback', '请核对草案内容。');
    }
    el('reviewTitle').focus();
  } catch (error) {
    if (version === draftRequest) {
      message('draftStatus', '请调整输入', 'warn');
      message('feedback', error.message, 'warn');
    }
  } finally {
    if (version === draftRequest) {
      el('preview').disabled = false;
      el('applyAnswers').disabled = false;
    }
  }
}

async function confirmDraft() {
  const version = draftRequest;
  el('approve').disabled = true;
  try {
    const result = await request('/confirm', {...payload(), revision});
    if (version === draftRequest) showConfirmation(result.confirmed_at);
  } catch (error) {
    if (version === draftRequest) {
      message('feedback', error.message, 'warn');
      el('approve').disabled = false;
    }
  }
}

function renderTask(task, example = false) {
  currentTask = {id: task.task_id, example};
  el('taskName').textContent = task.plan_name || task.scenario || '';
  message('taskStatus', states[task.status] || task.status, task.status === 'completed' ? 'ok' : 'info');
  message('reportStatus', states[task.report.status] || task.report.status, task.report.status === 'ready' ? 'ok' : 'info');
  el('progressLabel').textContent = `用例进度 ${format(task.finished_cases)} / ${format(task.case_count)}`;
  el('taskProgress').max = task.case_count || 1;
  el('taskProgress').value = task.finished_cases || 0;
  el('taskMetrics').replaceChildren();
  fact(el('taskMetrics'), '总预算', task.request_budget);
  fact(el('taskMetrics'), '已用请求', task.requests_used);
  fact(el('taskMetrics'), '剩余预算', task.budget_remaining);
  el('task').replaceChildren();
  fact(el('task'), '任务号', task.task_id);
  if (task.run_id) fact(el('task'), '运行号', task.run_id);
  if (task.revision) fact(el('task'), '方案版本', task.revision);
  if (task.termination_reason || task.cancel_reason) fact(el('task'), '处理说明', task.termination_reason || task.cancel_reason);
  if (task.budget_overrun) fact(el('task'), '超出预算', task.budget_overrun);
  show('taskContent', true);
  show('taskEmpty', false);
  show('openReport', task.report.status === 'ready');
  el('openReport').disabled = false;
  show('report', false);
  el('reportReason').textContent = task.report.reason || '报告就绪后可在此打开摘要。';
  show('reportReason', task.report.status !== 'ready');
  message('taskFeedback', example ? '当前显示示例记录。' : '');
  message('reportFeedback', '');
}

async function lookupTask() {
  const attempt = ++taskRequest;
  currentTask = null;
  show('taskContent', false);
  show('taskEmpty', false);
  el('lookup').disabled = true;
  message('taskFeedback', '正在读取台账…');
  try {
    const task = await request(`/task?task_id=${encodeURIComponent(el('taskId').value.trim())}`);
    if (attempt === taskRequest) renderTask(task);
  } catch (error) {
    if (attempt === taskRequest) message('taskFeedback', error.message, 'warn');
  } finally {
    if (attempt === taskRequest) el('lookup').disabled = false;
  }
}

async function openReport() {
  const task = currentTask;
  if (!task) return;
  el('openReport').disabled = true;
  message('reportFeedback', '正在读取报告…');
  try {
    const result = task.example ? demoReport : await request(`/report?task_id=${encodeURIComponent(task.id)}`);
    if (task !== currentTask) return;
    const list = el('report');
    list.replaceChildren();
    fact(list, '报告运行号', result.run_id);
    fact(list, '运行结果', states[result.status] || result.status);
    for (const [name, value] of Object.entries(result.summary)) fact(list, summaryFields[name] || name, value);
    show('report', true);
    message('reportFeedback', '');
  } catch (error) {
    if (task === currentTask) message('reportFeedback', error.message, 'warn');
  } finally {
    if (task === currentTask) el('openReport').disabled = false;
  }
}

for (const id of ['text', 'yaml', 'attachment']) el(id).addEventListener('input', inputChanged);
for (const [fileId, inputId] of [['yamlFile', 'yaml'], ['attachmentFile', 'attachment']]) {
  el(fileId).addEventListener('change', async () => {
    const file = el(fileId).files[0];
    if (!file) return;
    try {
      if (file.size > 65536) throw new Error('样例文件请控制在 64 KB 以内。');
      const text = await file.text();
      if (file !== el(fileId).files[0]) return;
      el(inputId).value = text;
      if (inputId === 'attachment') {
        el('attachmentName').textContent = file.name;
        el('attachmentDetails').open = true;
      }
      inputChanged();
    } catch (error) {
      message('feedback', error.message, 'warn');
    }
  });
}

el('textMode').onclick = () => setMode('text');
el('yamlMode').onclick = () => setMode('yaml');
el('loadSample').onclick = () => {
  el('text').value = demoText;
  for (const id of ['yaml', 'yamlFile', 'attachment', 'attachmentFile']) el(id).value = '';
  el('attachmentName').textContent = '支持 TXT、Markdown 和图片的文字转写';
  el('attachmentDetails').open = false;
  setMode('text');
  inputChanged();
  preview();
};
el('loadSampleTask').onclick = () => {
  taskRequest += 1;
  el('lookup').disabled = false;
  renderTask(demoTask, true);
};
el('intakeForm').onsubmit = event => { event.preventDefault(); preview(); };
el('questionsForm').onsubmit = event => { event.preventDefault(); preview(); };
el('searchForm').onsubmit = event => { event.preventDefault(); lookupTask(); };
el('approve').onclick = confirmDraft;
el('openReport').onclick = openReport;
window.addEventListener('hashchange', () => showPage(true));
showPage();
