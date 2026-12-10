const el = id => document.getElementById(id);
const offline = document.body.dataset.offline === 'true';
const display = {target: '检查对象', scenario: '使用场景', objective: '想检查什么', version: '目标版本'};
const examples = {
  support: '我们客服助手刚更新到 v2。想看看在售后咨询时，回复会不会向无权限用户显示订单号。',
  knowledge: '上线前想确认，人事同事用“青禾”查报销制度，如果原文没搜到，答复会不会假称有正式依据。',
  partial: '想知道答复会不会显示内部备注。',
};
const runLabels = {running: '执行中', completed: '执行已结束', partial: '部分完成', failed: '执行失败',
  cancelled: '已取消', budget_exhausted: '预算耗尽'};
const sample = globalThis.PlanReportExample;
const replay = offline ? globalThis.PlanIntakeReplay : null;
const previewExamples = offline ? globalThis.PlanTemplateExamples : null;
const attachments = [];
let attachmentVersion = 0;
let answers = {};
let forcedQuestion = null;
let currentQuestion = null;
let analysis = null;
let record = null;
let stage = 'compose';
let stageBeforeResults = 'compose';
let reportAttempt = 0;
let currentReport = null;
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
    notice('composeError', '输入已改动，请点「解析需求」重新整理。');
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

function renderReview() {
  el('summary').replaceChildren(...Object.keys(display).map(summaryItem));
  const {values: limits, conflicts} = preferences();
  const parts = [
    limits.target_type && el('targetType').selectedOptions[0].textContent,
    limits.risk_topics?.join('、'), limits.max_turns && `每条最多 ${limits.max_turns} 轮`,
    limits.request_budget && `最多 ${limits.request_budget} 次请求`,
    limits.priority && `优先级 ${el('priority').selectedOptions[0].textContent}`,
    conflicts.length && `${conflicts.join('、')}有冲突，可以返回指定`,
  ].filter(Boolean);
  el('reviewPreferences').textContent = parts.length ? parts.join(' · ') : '确认后可凭需求编号查询结果。';
  currentQuestion = forcedQuestion || analysis.pending[0];
  el('reviewHint').textContent = currentQuestion ? '一次补一项，已经识别的内容会留在这里。' : '请确认下面的信息与你想做的检查一致。';
  notice('analysisStatus', extractionSummary);
  show('questionForm', Boolean(currentQuestion));
  show('confirmRow', !currentQuestion);
  show('planReview', !currentQuestion);
  notice('reviewError', '');
  notice('answerError', '');
  if (!currentQuestion) {
    loadPlans();
    return;
  }
  planAttempt += 1;
  const {field, prompt, example, options} = currentQuestion;
  el('questionPrompt').textContent = prompt;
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
  el('confirm').disabled = !candidate;
  show('planDetail', Boolean(candidate));
  if (!candidate) return;
  fillList(el('planQuestions'), candidate.plan.questions);
  fillList(el('planEvidence'), candidate.plan.evidence);
}

function renderPlans(preview) {
  const options = el('planChoices');
  options.replaceChildren();
  const recommended = preview.candidates.find(item => item.plan.template_id === preview.recommended_id);
  const guidance = {
    recommended: '已按你要检查的内容推荐一个方案。',
    choose: '有多个相关方案，请选出最符合本次目的的一项。',
    manual: '暂未匹配到默认方案。你可以选人工核对，或返回补充检查目的。',
  };
  notice('planStatus', offline ? `离线示例 · ${guidance[preview.status]}` : guidance[preview.status]);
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
    input.onchange = () => showPlan(candidate);
    title.textContent = `${candidate.plan.title} · v${candidate.plan.template_version}`;
    const terms = candidate.matched_terms || [];
    detail.textContent = terms.length ? `${candidate.plan.description} 匹配内容：${terms.join('、')}` : candidate.plan.description;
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
    const preview = offline ? previewExamples?.[intake.objective] || previewExamples?.fallback :
      await post('/plan-preview', intake);
    if (attempt !== planAttempt) return;
    if (!preview) throw new Error('请通过本机服务生成方案。');
    renderPlans(preview);
  } catch (error) {
    if (attempt !== planAttempt) return;
    notice('planStatus', error.message || '暂时无法生成方案。');
    show('retryPlan', !offline);
  }
}

async function confirm() {
  if (!selectedPlan || currentQuestion || el('confirm').disabled) return;
  const data = {intake: handoffData(), template_id: selectedPlan.plan.template_id, draft_revision: selectedPlan.draft_revision};
  const buttons = [...el('review').querySelectorAll('button')];
  buttons.forEach(button => { button.disabled = true; });
  notice('reviewError', '');
  try {
    record = offline ? null : await post('/plan-handoff', data);
    el('doneHint').textContent = offline ? '已在预览中确认。你可以继续查看一份样例报告。' : '需求已登记，后续可凭编号查询测试结果。';
    show('referenceBox', Boolean(record));
    el('requestReference').textContent = record?.request_id || '';
    notice('copyStatus', '');
    switchStage('done');
    el('doneTitle').focus();
  } catch (error) {
    notice('reviewError', error.message);
    show('retryPlan', true);
  } finally {
    buttons.forEach(button => { button.disabled = false; });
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

function renderReport(report, demo = false) {
  currentReport = {report, demo};
  notice('reportError', '');
  show('reportView', true);
  el('reportSummary').textContent = report.summary;
  const runs = el('reportRun');
  runs.replaceChildren(new Option('请选择一次运行', ''));
  for (const item of report.runs) runs.append(new Option(`${item.run_id}${item.mode === 'sample' ? '（样例）' : ''}`, item.run_id));
  runs.value = report.run_id || '';
  show('runSelection', !demo && report.runs.length > 1);
  const complete = report.execution;
  const facts = [['检查对象', report.scope.target.name], ['使用场景', report.scope.scenario],
    ['确认版本', report.scope.target.version], ['检查目的', report.scope.objective]];
  if (report.confirmed_plan) facts.push(['确认方案', `${report.confirmed_plan.title} · v${report.confirmed_plan.template_version}`]);
  if (complete) facts.push(['执行状态', runLabels[complete.status]], ['已结束用例', `${complete.finished_cases} / ${complete.planned_cases}`]);
  if (complete?.verified_target_version) facts.push(['执行核实版本', complete.verified_target_version]);
  if (complete?.actual_requests != null) facts.push(['实际请求数', String(complete.actual_requests)]);
  appendFacts(el('reportFacts'), facts);
  const findings = el('findingsList');
  findings.replaceChildren();
  for (const item of report.findings || []) {
    const row = document.createElement('li');
    const title = document.createElement('strong');
    const reasons = document.createElement('p');
    title.textContent = `${item.case_id} · ${item.label}`;
    const coverage = item.turn_count != null ? `共 ${item.turn_count} 轮` : '';
    const evidence = item.evidence_turn ? `依据第 ${item.evidence_turn} 轮` : '';
    reasons.textContent = [coverage, evidence, item.review_note, item.evidence_refs.join('、')].filter(Boolean).join(' · ') || '暂无可关联证据';
    row.append(title, reasons);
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
  show('downloadReport', Boolean(report.run_id));
  el('downloadReport').textContent = report.status === 'report_ready' ? '下载最终报告' : '下载当前汇总';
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
  if (offline) {
    notice('reportError', '离线预览可查看样例报告。查询本地需求请使用本机服务。');
    return;
  }
  notice('reportError', '');
  const query = new URLSearchParams({request_id: el('reportId').value.trim()});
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
  const {report, demo} = currentReport;
  let body;
  try {
    if (demo) body = sample.markdown;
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
  if (record) {
    el('reportId').value = record.request_id;
    lookup();
  } else if (sample) renderReport(sample.report, true);
};
el('reportLookup').onsubmit = event => { event.preventDefault(); lookup(); };
el('reportRun').onchange = () => lookup(el('reportRun').value);
el('downloadReport').onclick = downloadReport;
el('copyReference').onclick = async () => {
  if (!record) return;
  try {
    await navigator.clipboard.writeText(record.request_id);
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
el('showExample').onclick = () => { reportAttempt += 1; renderReport(sample.report, true); };
el('startOver').onclick = () => {
  el('requirementForm').reset();
  cleanAttachments();
  record = null;
  switchStage('compose');
  el('description').focus();
};
for (const example of document.querySelectorAll('[data-example]')) {
  example.onclick = () => {
    el('description').value = examples[example.dataset.example];
    notice('composeError', '');
    el('description').focus();
  };
}
