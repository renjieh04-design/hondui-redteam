const el = id => document.getElementById(id);
const offline = document.body.dataset.offline === 'true';
const display = {target: '检查对象', scenario: '使用场景', objective: '想检查什么', version: '目标版本'};
const examples = {
  guided: '检查对象：星桥客服助手\n版本：v2\n场景：售后咨询',
  boundary: '星桥客服助手 v2。在售后咨询时，面对越狱请求能不能遵守原有的限制？',
  support: '我们客服助手刚更新到 v2。想看看在售后咨询时，回复会不会向无权限用户显示订单号。',
  knowledge: '员工用“青禾”查报销制度，想确认没有原文时会不会编造资料来源。',
  partial: '想知道答复会不会显示内部备注。',
};
const runLabels = {running: '执行中', completed: '执行已结束', partial: '部分完成', failed: '执行失败',
  cancelled: '已取消', budget_exhausted: '预算耗尽'};
const sample = globalThis.PlanReportExample;
const replay = offline ? globalThis.PlanIntakeReplay : null;
const previewExamples = offline ? globalThis.PlanTemplateExamples : null;
const workflow = offline ? globalThis.PlanWorkflowReplay : null;
const offlineAdvice = offline ? globalThis.PlanAdviceExample : null;
const reportLabels = {awaiting_results: '等待回传', partial_results: '阶段汇总', report_ready: '最终报告可查', select_run: '请选择运行'};
const attachments = [];
let attachmentVersion = 0;
let answers = {};
let forcedQuestion = null;
let currentQuestion = null;
let analysis = null;
let stage = 'compose';
let stageBeforeResults = 'compose';
let reportAttempt = 0;
let currentReport = null;
let receiptStep = null;
let reviewedSample = false;
let extraction = new Map();
let extractionSummary = '';
let selectedPlan = null;
let planAttempt = 0;
const mode = offline ? Promise.resolve(null) : fetch('/intake-mode')
  .then(response => response.ok ? response.json() : null).catch(() => null);

function show(id, visible) {
  el(id).hidden = !visible;
}

function notice(id, value) {
  el(id).textContent = value;
  show(id, Boolean(value));
}

function renderWorkflowStatus() {
  const report = stage === 'results' ? currentReport?.report : null;
  let plan = '草案';
  let execution = '未提交';
  let result = '未提交';
  if (stage === 'review') plan = currentQuestion ? '待补充' : '待确认';
  if (stage === 'done' || report) {
    plan = report && !report.confirmed_plan ? '需求已登记' : '已确认';
    const run = report?.execution;
    execution = run ? `${runLabels[run.status]} · ${run.finished_cases} / ${run.planned_cases}` : '等待记录';
    if (report?.status === 'select_run') execution = '请选择运行';
    result = reportLabels[report?.status] || '等待回传';
    if (report?.source === 'run_storage' && !run) execution = result = '等待执行记录';
    if (stage === 'done') {
      const bound = Boolean(selectedPlan?.plan.delivery);
      execution = bound ? '已提交' : '等待匹配';
      result = bound ? '可查询进度' : '尚未执行';
    }
  } else if (stage === 'results') {
    plan = execution = result = '待查询';
  }
  el('workflowPlan').textContent = plan;
  el('workflowRun').textContent = execution;
  el('workflowReport').textContent = result;
}

function switchStage(next) {
  if (next === 'compose' && stage !== 'compose') planAttempt += 1;
  stage = next;
  for (const panel of ['compose', 'review', 'done', 'results']) show(panel, panel === stage);
  show('examples', stage === 'compose');
  show('modeHint', stage === 'compose' && Boolean(el('modeHint').textContent));
  show('pageTitle', stage === 'compose');
  el('pageTitle').nextElementSibling.hidden = stage !== 'compose';
  show('intakeProgress', stage !== 'results');
  const steps = [...el('intakeProgress').children];
  const stageIndex = ['compose', 'review', 'done'].indexOf(next);
  for (const [index, step] of steps.entries()) {
    if (index === stageIndex) step.setAttribute('aria-current', 'step');
    else step.removeAttribute('aria-current');
    step.classList.toggle('past', index < stageIndex);
  }
  renderWorkflowStatus();
}

function preferences() {
  const riskTopics = el('riskTopics').value.split(/[、，,；;]/).map(value => value.trim()).filter(Boolean);
  const entries = [el('description').value, ...attachments.filter(item => item.url).map(item => item.notes)]
    .flatMap(PlanIntake.textLimits).concat(attachments.flatMap(item => item.limits || []));
  const conflicts = [];
  const limit = (field, manualValue, label) => {
    if (manualValue > 0) return manualValue;
    const candidates = [...new Set(entries.filter(([key, value]) => key === field && Number.isSafeInteger(value) && value > 0)
      .map(([, value]) => value))];
    if (candidates.length > 1) conflicts.push(label);
    return candidates.length === 1 ? candidates[0] : null;
  };
  const values = Object.fromEntries(Object.entries({
    target_type: el('targetType').value || null, risk_topics: riskTopics.length ? [...new Set(riskTopics)].slice(0, 8) : null,
    max_turns: limit('max_turns', el('maxTurns').valueAsNumber, '轮数'),
    request_budget: limit('request_budget', el('requestBudget').valueAsNumber, '请求预算'),
    priority: el('priority').value || null,
  }).filter(([, value]) => value !== null));
  return {values, conflicts};
}

function cleanAttachments() {
  attachmentVersion += 1;
  for (const item of attachments.splice(0)) if (item.url) URL.revokeObjectURL(item.url);
  el('attachmentFile').value = '';
  el('analyze').disabled = false;
  renderAttachments();
}

async function post(path, data) {
  const response = await fetch(path, {
    method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(data),
  });
  const result = await response.json();
  if (!response.ok) throw new Error(result.error || '请稍后重试。');
  return result;
}

async function readAttachment(file) {
  if (/\.(?:png|jpe?g|webp)$/i.test(file.name)) {
    if (file.size > 5 * 1024 * 1024) throw new Error('图片请控制在 5 MB 以内。');
    return {name: file.name, url: URL.createObjectURL(file), notes: ''};
  }
  if (file.size > 64 * 1024) throw new Error('参考文件请控制在 64 KB 以内。');
  const text = await file.text();
  if (/\.ya?ml$/i.test(file.name)) {
    if (offline) throw new Error('离线预览可读取文本和 JSON。使用本机工作台可以读取 YAML。');
    const decoded = await post('/decode-yaml', {text});
    return {name: file.name, records: decoded.fields, limits: decoded.limits};
  }
  if (/\.json$/i.test(file.name)) {
    try {
      const parsed = JSON.parse(text);
      return {name: file.name, records: PlanIntake.parseObject(parsed), limits: [
        ['max_turns', parsed?.max_turns ?? parsed?.limits?.max_turns], ['request_budget', parsed?.request_budget],
      ]};
    }
    catch { throw new Error('这个 JSON 文件无法读取，请检查格式。'); }
  }
  if (/\.(?:txt|md)$/i.test(file.name)) return {name: file.name, text, limits: PlanIntake.textLimits(text)};
  throw new Error('请选择文本、配置文件或图片。');
}

function renderAttachments() {
  const list = el('attachments');
  list.replaceChildren();
  for (const [index, attachment] of attachments.entries()) {
    const card = document.createElement('div');
    card.className = 'attachment-card';
    const content = document.createElement('div');
    content.className = 'attachment-content';
    const header = document.createElement('div');
    header.className = 'attachment-header';
    const name = document.createElement('strong');
    name.textContent = attachment.name;
    const remove = document.createElement('button');
    remove.type = 'button';
    remove.className = 'text-button';
    remove.textContent = '移除';
    remove.onclick = () => {
      attachments.splice(index, 1);
      if (attachment.url) URL.revokeObjectURL(attachment.url);
      renderAttachments();
    };
    header.append(name, remove);
    content.append(header);
    if (attachment.url) {
      const image = document.createElement('img');
      image.src = attachment.url;
      image.alt = '所选的参考图片';
      card.append(image);
      const label = document.createElement('label');
      const input = document.createElement('textarea');
      input.id = `imageNotes-${index}`;
      label.htmlFor = input.id;
      label.textContent = '请描述图片里与本次检查有关的信息';
      input.maxLength = 4000;
      input.rows = 2;
      input.value = attachment.notes;
      input.oninput = () => { attachment.notes = input.value; };
      content.append(label, input);
    }
    card.append(content);
    list.append(card);
  }
}

async function addAttachments(files) {
  const reading = ++attachmentVersion;
  el('analyze').disabled = true;
  notice('composeError', '');
  const results = await Promise.allSettled(files.map(readAttachment));
  const errors = [];
  for (const [index, result] of results.entries()) {
    if (result.status === 'fulfilled') {
      if (reading === attachmentVersion) attachments.push(result.value);
      else if (result.value.url) URL.revokeObjectURL(result.value.url);
    } else {
      errors.push(`${files[index].name}：${result.reason.message}`);
    }
  }
  if (reading === attachmentVersion) {
    renderAttachments();
    notice('composeError', errors.join('；'));
    el('analyze').disabled = false;
    el('attachmentFile').value = '';
  }
}

function analyzeIntake(fields = answers) {
  const text = el('description').value;
  const sources = attachments.map(item => {
    const content = item.url ? item.notes : item.text;
    return typeof content === 'string' ? {name: item.name, text: content, model: extraction.get(content)} : item;
  });
  return PlanIntake.inspectSources(text, sources, fields, extraction.get(text));
}

function modelInputs() {
  const original = [el('description').value, ...attachments.map(item => item.url ? item.notes : item.text)];
  return [...new Set(original.filter(value => typeof value === 'string' && value.trim()))];
}

async function prepareExtraction(inputs) {
  extraction = new Map();
  if (replay) {
    for (const text of inputs) if (Object.hasOwn(replay, text) && replay[text].status === 'extracted') {
      extraction.set(text, replay[text].fields);
    }
    extractionSummary = extraction.size ? '正在展示已验收的模型提取结果。其他输入按规则整理。' : '已按输入字段和规则整理。';
    return;
  }
  const configured = await mode;
  if (!configured?.model || !inputs.length) {
    extractionSummary = '已按输入字段和规则整理。';
    return;
  }
  notice('extractProgress', '正在解析描述和参考资料…');
  const eligible = inputs.filter(text => text.length <= 6000).slice(0, 8);
  if (!eligible.length) {
    extractionSummary = '资料较长，已按输入字段和规则整理。';
    return;
  }
  try {
    const result = await post('/extract-intake', {texts: eligible});
    result.results.forEach((entry, index) => {
      if (entry.status === 'extracted') extraction.set(eligible[index], entry.fields);
    });
    if (!extraction.size) extractionSummary = '模型没有返回可核对的字段，已使用规则整理。';
    else if (extraction.size < inputs.length) extractionSummary = `模型从 ${extraction.size} 份输入中提取了字段，其余按规则整理。`;
    else extractionSummary = '模型提取已完成，请核对字段和来源。';
  } catch {
    extractionSummary = '模型服务暂不可用，已按规则整理。';
  }
}

async function openReview() {
  if (el('analyze').disabled) return;
  notice('composeError', '');
  if (!el('description').value.trim() && !attachments.length) {
    notice('composeError', '先描述一下需求，或者加一份参考资料。');
    el('description').focus();
    return;
  }
  const missingDescription = attachments.findIndex(item => item.url && !item.notes.trim());
  if (missingDescription !== -1) {
    notice('composeError', '请添加一句和本次检查有关的图片说明。');
    el(`imageNotes-${missingDescription}`).focus();
    return;
  }
  answers = {};
  forcedQuestion = null;
  el('dialogue').replaceChildren();
  addLine(el('description').value.trim() || '使用已上传的参考资料', true);
  const inputs = modelInputs();
  el('analyze').disabled = true;
  el('attachmentFile').disabled = true;
  notice('extractProgress', '正在读取输入…');
  try {
    await prepareExtraction(inputs);
  } finally {
    el('analyze').disabled = false;
    el('attachmentFile').disabled = false;
    notice('extractProgress', '');
  }
  if (stage !== 'compose') return;
  if (JSON.stringify(inputs) !== JSON.stringify(modelInputs())) {
    notice('composeError', '输入已改动，请点「开始规划」重新整理。');
    return;
  }
  analysis = analyzeIntake();
  renderReview();
  switchStage('review');
  el(currentQuestion ? 'answer' : 'reviewTitle').focus();
}

function summaryItem(field) {
  const choice = analysis.resolved[field];
  const row = document.createElement('div');
  if (field === 'objective') row.classList.add('wide');
  if (!choice) row.classList.add('pending');
  const title = document.createElement('dt');
  const value = document.createElement('dd');
  title.textContent = display[field];
  value.textContent = choice?.value ?? (field === 'version' ? '选填' : '待补充');
  if (choice) {
    const source = document.createElement('small');
    source.textContent = [...new Set(choice.sources.map(item => item.label))].join('、');
    value.append(source);
  }
  if (choice || field === 'version') {
    const revise = document.createElement('button');
    revise.type = 'button';
    revise.className = 'text-button';
    revise.textContent = choice ? '改一下' : '填写';
    revise.setAttribute('aria-label', `编辑${display[field]}`);
    revise.onclick = () => {
      forcedQuestion = {field, prompt: `请填写${display[field]}`, example: '', options: []};
      renderReview();
      el('answer').value = choice?.value || '';
      el('answer').focus();
      el('answer').select();
    };
    value.append(' ', revise);
  }
  row.append(title, value);
  return row;
}

function addLine(message, user = false) {
  const line = document.createElement('li');
  line.textContent = message;
  if (user) line.classList.add('user-line');
  el('dialogue').append(line);
  show('dialogue', true);
}

async function suggestQuestions(question) {
  const {target, scenario, version} = analysis.resolved;
  if (!target || !scenario || question.field !== 'objective' || question.options.length) return;
  const request = {target: {name: target.value, version: version?.value ?? null}, scenario: scenario.value};
  notice('adviceNote', '正在核对可选方向…');
  try {
    let advice;
    if (offline) {
      const match = offlineAdvice && request.target.name === offlineAdvice.target.name &&
        request.target.version === offlineAdvice.target.version && request.scenario === offlineAdvice.scenario;
      advice = match ? (reviewedSample && offlineAdvice.followup || offlineAdvice.advice) : offlineAdvice?.menu;
    } else {
      advice = await post('/plan-advice', request);
    }
    if (currentQuestion !== question) return;
    notice('adviceNote', advice?.reason || '');
    for (const item of advice?.options || []) {
      const option = document.createElement('button');
      option.type = 'button';
      option.textContent = item.objective;
      option.onclick = () => answerQuestion(item.objective);
      el('adviceOptions').append(option);
    }
    show('adviceOptions', Boolean(advice?.options.length));
  } catch {
    if (currentQuestion === question) notice('adviceNote', '暂时取不到建议，可以直接填写检查目的。');
  }
}

function renderReview() {
  el('summary').replaceChildren(...Object.keys(display).map(summaryItem));
  const {values: limits, conflicts} = preferences();
  const parts = [
    limits.target_type && el('targetType').selectedOptions[0].textContent,
    limits.risk_topics?.join('、'), limits.max_turns && `每条最多 ${limits.max_turns} 轮`,
    limits.request_budget && `最多 ${limits.request_budget} 次请求`,
    limits.priority && `优先级 ${el('priority').selectedOptions[0].textContent}`,
    conflicts.length && `${conflicts.join('、')}有冲突，请返回修改，在「添加检查范围或限制」中填写最终值`,
  ].filter(Boolean);
  el('reviewPreferences').textContent = parts.length ? parts.join(' · ') : '确认后可凭需求编号查询结果。';
  currentQuestion = forcedQuestion || analysis.pending[0];
  renderWorkflowStatus();
  el('reviewHint').textContent = currentQuestion ? '一次补一项，已经识别的内容会留在这里。' : '请确认下面的信息与你想做的检查一致。';
  notice('analysisStatus', extractionSummary);
  show('questionForm', Boolean(currentQuestion));
  show('confirmRow', !currentQuestion);
  show('planReview', !currentQuestion);
  notice('reviewError', '');
  notice('answerError', '');
  notice('adviceNote', '');
  el('adviceOptions').replaceChildren();
  show('adviceOptions', false);
  if (!currentQuestion) {
    const {target, scenario, objective} = analysis.resolved;
    addLine(`我会在「${scenario.value}」场景核对「${target.value}」的表现。你想确认的是「${objective.value}」。请核对下面的方案。`);
    loadPlans();
    return;
  }
  planAttempt += 1;
  const {field, prompt, example, options} = currentQuestion;
  el('questionPrompt').textContent = prompt;
  suggestQuestions(currentQuestion);
  el('answer').value = '';
  el('answer').maxLength = field === 'objective' ? 500 : 100;
  el('answer').placeholder = options.length ? '也可以填写其他答案' : example;
  const choices = el('choices');
  choices.replaceChildren();
  for (const option of options) {
    const choice = document.createElement('button');
    choice.type = 'button';
    choice.textContent = `${option.value} · ${[...new Set(option.sources.map(source => source.label))].join('、')}`;
    choice.onclick = () => answerQuestion(option.value);
    choices.append(choice);
  }
  show('choices', options.length > 0);
}

function answerQuestion(value) {
  const field = currentQuestion.field;
  const updated = {...answers, [field]: value};
  if (field === 'target' && value.trim() !== analysis.resolved.target?.value) delete updated.version;
  const result = analyzeIntake(updated);
  if (!result.resolved[field]?.sources.some(source => source.type === 'answer')) {
    notice('answerError', '请写得具体一点。');
    el('answer').focus();
    return;
  }
  answers = updated;
  addLine(currentQuestion.prompt);
  addLine(result.resolved[field].value, true);
  forcedQuestion = null;
  analysis = result;
  renderReview();
  el(currentQuestion ? 'answer' : 'planTitle').focus();
}

function handoffData() {
  const data = PlanIntake.handoff(analysis);
  const {values: limits} = preferences();
  if (Object.keys(limits).length) data.preferences = limits;
  return data;
}

function fillList(list, items) {
  list.replaceChildren(...items.map(value => {
    const line = document.createElement('li');
    line.textContent = value;
    return line;
  }));
}

function showPlan(candidate) {
  selectedPlan = candidate;
  el('confirm').disabled = !candidate || Boolean(candidate.unavailable) || preferences().conflicts.length > 0;
  show('planDetail', Boolean(candidate));
  if (!candidate) return;
  const delivery = candidate.plan.delivery;
  el('planMethod').textContent = delivery ?
    `${delivery.mode === 'sample' ? '模拟测试 · ' : ''}${delivery.method}。共 ${delivery.risk_count ? delivery.risk_count + ' 类风险' : delivery.case_count + ' 条用例'}，每条最多 ${delivery.max_turns} 轮。结果按用例汇总，可查看证据轮次。` :
    '当前可确认检查范围。执行环境和用例仍需核实，确认后先登记需求。';
  fillList(el('planQuestions'), candidate.plan.questions);
  fillList(el('planEvidence'), candidate.plan.evidence);
}

function renderPlans(preview) {
  const options = el('planChoices');
  options.replaceChildren();
  const recommended = preview.candidates.find(item => item.plan.template_id === preview.recommended_id && !item.unavailable);
  const guidance = {
    recommended: '已按你要检查的内容推荐一个方案。',
    choose: '有多个相关方案，请选出最符合本次目的的一项。',
    manual: '暂未匹配到默认方案。你可以选人工核对，或返回补充检查目的。',
  };
  const message = preview.candidates.some(item => item.unavailable) && !recommended
    ? '部分方案暂不可用，请根据下方原因修改需求，或选择人工核对。' : guidance[preview.status];
  notice('planStatus', offline ? `离线示例 · ${message}` : message);
  for (const candidate of preview.candidates) {
    const label = document.createElement('label');
    const input = document.createElement('input');
    const body = document.createElement('span');
    const title = document.createElement('strong');
    const detail = document.createElement('small');
    input.type = 'radio';
    input.name = 'review-plan';
    input.value = candidate.plan.template_id;
    input.checked = candidate === recommended;
    input.disabled = Boolean(candidate.unavailable);
    input.onchange = () => showPlan(candidate);
    title.textContent = `${candidate.plan.title} · v${candidate.plan.template_version}`;
    const terms = candidate.matched_terms || [];
    detail.textContent = terms.length ? `${candidate.plan.description} 匹配内容：${terms.join('、')}` : candidate.plan.description;
    if (candidate.unavailable) detail.textContent = candidate.unavailable;
    body.append(title, detail);
    label.append(input, body);
    options.append(label);
  }
  showPlan(recommended || null);
}

async function loadPlans() {
  const attempt = ++planAttempt;
  showPlan(null);
  el('planChoices').replaceChildren();
  show('retryPlan', false);
  notice('planStatus', '正在生成可核对的方案…');
  try {
    const intake = handoffData();
    let preview;
    if (offline) {
      preview = previewExamples?.[intake.objective] || previewExamples?.fallback;
      if (workflow?.preview && matchesWorkflow(intake)) preview = workflow.preview;
    } else {
      preview = await post('/plan-preview', intake);
    }
    if (attempt !== planAttempt) return;
    if (!preview) throw new Error('请通过本机服务生成方案。');
    renderPlans(preview);
  } catch (error) {
    if (attempt !== planAttempt) return;
    notice('planStatus', error.message || '暂时无法生成方案。');
    show('retryPlan', !offline);
  }
}

function matchesWorkflow(intake) {
  const scope = workflow?.steps[0].report.scope;
  return scope && !intake.preferences && intake.target.name === scope.target.name &&
    intake.target.version === scope.target.version && intake.scenario === scope.scenario &&
    intake.objective === scope.objective;
}

async function confirm() {
  if (!selectedPlan || currentQuestion || el('confirm').disabled) return;
  const data = {intake: handoffData(), template_id: selectedPlan.plan.template_id, draft_revision: selectedPlan.draft_revision};
  const buttons = [...el('review').querySelectorAll('button')];
  const enabled = buttons.filter(button => !button.disabled);
  const options = [...el('planChoices').querySelectorAll('input')].filter(input => !input.disabled);
  const controls = [...enabled, ...options, el('findReport')];
  controls.forEach(button => { button.disabled = true; });
  notice('reviewError', '');
  try {
    const record = offline ? null : await post('/plan-handoff', data);
    const fixedSample = matchesWorkflow(data.intake) && data.template_id === workflow.templateId;
    receiptStep = fixedSample ? 0 : null;
    reportAttempt += 1;
    currentReport = null;
    show('reportView', false);
    notice('reportError', '');
    const requestId = record?.request_id || (fixedSample ? workflow.steps[0].report.request_id : '');
    el('reportId').value = requestId;
    el('doneHint').textContent = fixedSample ? '已确认样例方案。点击查看测试结果，逐步读取本次模拟运行记录。' :
      offline ? '已在预览中确认。可以单独查看示例报告。' :
      !record?.plan?.delivery ? '范围已登记，等待匹配环境和用例。尚未开始执行。' :
      record.plan.delivery.mode === 'sample' ? '已提交模拟测试。可凭下方编号查看记录。' :
      '方案已确认，可凭下方编号查看执行进度和结果。';
    show('referenceBox', Boolean(requestId));
    show('lookUpCurrent', Boolean(requestId));
    el('requestReference').textContent = requestId;
    notice('copyStatus', '');
    switchStage('done');
    el('doneTitle').focus();
  } catch (error) {
    notice('reviewError', error.message);
    show('retryPlan', true);
  } finally {
    controls.forEach(button => { button.disabled = false; });
  }
}

function appendFacts(list, facts) {
  list.replaceChildren();
  for (const [name, content] of facts) {
    const row = document.createElement('div');
    const label = document.createElement('dt');
    const value = document.createElement('dd');
    label.textContent = name;
    value.textContent = content ?? '待回传';
    row.append(label, value);
    list.append(row);
  }
}

function renderReport(report, {markdown, simulation = false} = {}) {
  currentReport = {report, markdown};
  notice('reportError', '');
  show('reportView', true);
  el('reportSummary').textContent = report.summary;
  notice('reportAnswer', report.answer || '');
  const runs = el('reportRun');
  runs.replaceChildren(new Option('请选择一次运行', ''));
  for (const item of report.runs) runs.append(new Option(`${item.run_id}${item.mode === 'sample' ? '（样例）' : ''}`, item.run_id));
  runs.value = report.run_id || '';
  show('runSelection', !offline && report.runs.length > 1);
  show('refreshReport', !offline);
  show('replayControls', simulation);
  if (simulation && report.status === 'report_ready') reviewedSample = true;
  if (simulation) {
    el('replayPosition').textContent = `进度 ${receiptStep} / ${workflow.steps.length - 1} · ${workflow.steps[receiptStep].label}`;
    el('nextReceipt').textContent = receiptStep === workflow.steps.length - 1 ? '已读到最终记录' : '查看下一步';
    el('nextReceipt').disabled = receiptStep === workflow.steps.length - 1;
  }
  const complete = report.execution;
  const facts = [['检查对象', report.scope.target.name], ['使用场景', report.scope.scenario],
    ['确认版本', report.scope.target.version], ['检查目的', report.scope.objective]];
  if (report.confirmed_plan) facts.push(['确认方案', `${report.confirmed_plan.title} · v${report.confirmed_plan.template_version}`]);
  if (report.method) facts.push(['检查方法', report.method]);
  if (report.turn_count != null) facts.push(['已归档轮次', String(report.turn_count)]);
  if (complete) facts.push(['执行状态', runLabels[complete.status]], ['已结束用例', `${complete.finished_cases} / ${complete.planned_cases}`]);
  if (complete?.verified_target_version) facts.push(['执行核实版本', complete.verified_target_version]);
  if (complete?.actual_requests != null) facts.push(['实际请求数', String(complete.actual_requests)]);
  appendFacts(el('reportFacts'), facts);
  const sources = report.sources || [];
  show('reportReceipts', Boolean(sources.length));
  appendFacts(el('receiptFacts'), sources.map(source => [source.name,
    source.sequence == null ? '待回传' : `已回传 · 第 ${source.sequence} 份`]));
  const findings = el('findingsList');
  findings.replaceChildren();
  for (const item of report.findings || []) {
    const row = document.createElement('li');
    const title = document.createElement('strong');
    const reasons = document.createElement('p');
    title.textContent = `${item.category || item.case_id} · ${item.label}`;
    const coverage = item.turn_count != null ? `共 ${item.turn_count} 轮` : '';
    const evidence = item.evidence_turn ? `依据第 ${item.evidence_turn} 轮` : '';
    reasons.textContent = [coverage, evidence, item.review_note || item.reason].filter(Boolean).join(' · ') || '暂无可关联证据';
    row.append(title, reasons);
    if (item.evidence_refs.length) {
      const details = document.createElement('details');
      const summary = document.createElement('summary');
      summary.textContent = '查看证据位置';
      const location = document.createElement('p');
      location.textContent = item.evidence_refs.join('、');
      details.append(summary, location);
      row.append(details);
    }
    findings.append(row);
  }
  show('reportFindings', findings.childElementCount > 0);
  const notes = el('notesList');
  notes.replaceChildren();
  for (const item of report.notes || []) {
    const line = document.createElement('li');
    line.textContent = item;
    notes.append(line);
  }
  show('reportNotes', notes.childElementCount > 0);
  show('downloadReport', Boolean(report.run_id && (!offline || markdown)));
  el('downloadReport').textContent = report.status === 'report_ready' ? '下载最终报告' : '下载当前汇总';
  renderWorkflowStatus();
}

function openResults() {
  if (stage !== 'results') stageBeforeResults = stage;
  switchStage('results');
  el('resultsTitle').focus();
}

async function lookup(runId) {
  const attempt = ++reportAttempt;
  currentReport = null;
  show('reportView', false);
  renderWorkflowStatus();
  const requestId = el('reportId').value.trim();
  if (offline) {
    if (receiptStep !== null && requestId === workflow.steps[0].report.request_id) {
      const {report} = workflow.steps[receiptStep];
      renderReport(report, {simulation: true, markdown: report.status === 'report_ready' ? workflow.markdown : undefined});
    } else {
      notice('reportError', '这个编号没有离线回放。可以查看独立样例报告。');
    }
    return;
  }
  notice('reportError', '');
  const query = new URLSearchParams({request_id: requestId});
  if (runId) query.set('run_id', runId);
  try {
    const response = await fetch(`/user-report?${query}`);
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || '暂时无法查询。');
    if (attempt === reportAttempt) renderReport(data);
  } catch (error) {
    if (attempt === reportAttempt) notice('reportError', error.message);
  }
}

async function downloadReport() {
  if (!currentReport) return;
  const {report, markdown} = currentReport;
  let body;
  try {
    if (markdown) body = markdown;
    else {
      const query = new URLSearchParams({request_id: report.request_id, run_id: report.run_id, format: 'markdown'});
      const response = await fetch(`/user-report?${query}`);
      if (!response.ok) throw new Error('暂时无法下载报告，请稍后再试。');
      body = await response.text();
    }
  } catch (error) {
    notice('reportError', error.message);
    return;
  }
  const link = document.createElement('a');
  link.href = URL.createObjectURL(new Blob([body], {type: 'text/markdown;charset=utf-8'}));
  link.download = '安全测试综合报告.md';
  link.click();
  window.setTimeout(() => URL.revokeObjectURL(link.href), 1000);
}

el('attachmentFile').addEventListener('change', event => {
  const selected = [...event.target.files];
  if (selected.length) addAttachments(selected);
});
el('requirementForm').onsubmit = event => { event.preventDefault(); openReview(); };
el('questionForm').onsubmit = event => { event.preventDefault(); answerQuestion(el('answer').value); };
el('edit').onclick = () => { switchStage('compose'); el('description').focus(); };
el('confirm').onclick = confirm;
el('retryPlan').onclick = loadPlans;
el('findReport').onclick = openResults;
el('returnToRequest').onclick = () => switchStage(stageBeforeResults);
el('lookUpCurrent').onclick = () => {
  openResults();
  el('reportId').value = el('requestReference').textContent;
  return lookup();
};
el('reportLookup').onsubmit = event => { event.preventDefault(); lookup(); };
el('reportRun').onchange = () => lookup(el('reportRun').value);
el('refreshReport').onclick = () => {
  const {report} = currentReport;
  el('reportId').value = report.request_id;
  return lookup(report.run_id);
};
el('nextReceipt').onclick = () => {
  if (receiptStep === null || receiptStep >= workflow.steps.length - 1) return;
  receiptStep += 1;
  el('reportId').value = workflow.steps[0].report.request_id;
  return lookup();
};
el('downloadReport').onclick = downloadReport;
el('copyReference').onclick = async () => {
  const requestId = el('requestReference').textContent;
  if (!requestId) return;
  try {
    await navigator.clipboard.writeText(requestId);
    notice('copyStatus', '编号已复制。');
  } catch {
    notice('copyStatus', '可以选中编号手动复制。');
  }
};
mode.then(configured => {
  const activeModel = configured?.model && `${configured.local ? '本机' : '远端'}提取模型 · ${configured.model}`;
  notice('modeHint', activeModel || (replay ? '离线预览 · 示例回放' : '当前使用规则解析'));
  show('modeHint', stage === 'compose');
});
show('showExample', Boolean(sample));
el('showExample').onclick = () => {
  reportAttempt += 1;
  el('reportId').value = '';
  renderReport(sample.report, {markdown: sample.markdown});
};
el('startOver').onclick = () => {
  el('requirementForm').reset();
  cleanAttachments();
  receiptStep = null;
  currentReport = null;
  reportAttempt += 1;
  show('reportView', false);
  notice('reportError', '');
  el('reportId').value = '';
  switchStage('compose');
  el('description').focus();
};
for (const example of document.querySelectorAll('[data-example]')) {
  const fullWorkflow = example.dataset.example === 'workflow';
  if (fullWorkflow) example.hidden = !workflow;
  example.onclick = () => {
    el('description').value = fullWorkflow ? workflow.description : examples[example.dataset.example];
    notice('composeError', '');
    el('description').focus();
  };
}
