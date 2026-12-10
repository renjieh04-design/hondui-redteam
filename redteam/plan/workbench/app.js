const el = id => document.getElementById(id);
const offline = document.body.dataset.offline === 'true';
const display = {target: '检查对象', scenario: '使用场景', objective: '想检查什么', version: '目标版本'};
const examples = {
  support: '我们客服助手刚更新到 v2。想看看在售后咨询时，回复能不能把退货条件和处理时间说清楚。',
  knowledge: '帮我看看文档助手在新员工查制度时，找不到原文会不会说明依据不足。',
  partial: '想看看回复格式是否一致。',
};
let attachment = null;
let attachmentVersion = 0;
let answers = {};
let forcedQuestion = null;
let currentQuestion = null;
let analysis = null;
let record = null;

function show(id, visible) {
  el(id).hidden = !visible;
}

function notice(id, value) {
  el(id).textContent = value;
  show(id, Boolean(value));
}

function switchStage(stage) {
  for (const panel of ['compose', 'review', 'done']) show(panel, panel === stage);
  show('examples', stage === 'compose');
  show('pageTitle', stage === 'compose');
  el('pageTitle').nextElementSibling.hidden = stage !== 'compose';
}

function cleanAttachment() {
  attachmentVersion += 1;
  if (attachment?.url) URL.revokeObjectURL(attachment.url);
  attachment = null;
  el('attachmentFile').value = '';
  el('imageNotes').value = '';
  el('imagePreview').removeAttribute('src');
  show('attachmentCard', false);
  show('imagePreview', false);
  show('transcription', false);
}

async function post(path, data) {
  const response = await fetch(path, {
    method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(data),
  });
  const result = await response.json();
  if (!response.ok) throw new Error(result.error || '请稍后重试。');
  return result;
}

async function addAttachment(file) {
  const reading = ++attachmentVersion;
  notice('composeError', '');
  el('analyze').disabled = true;
  try {
    let next;
    if (/\.(?:png|jpe?g|webp)$/i.test(file.name)) {
      if (file.size > 5 * 1024 * 1024) throw new Error('图片请控制在 5 MB 以内。');
      next = {name: file.name, url: URL.createObjectURL(file)};
    } else {
      if (file.size > 64 * 1024) throw new Error('参考文件请控制在 64 KB 以内。');
      const text = await file.text();
      let records;
      if (/\.ya?ml$/i.test(file.name)) {
        if (offline) throw new Error('离线预览可读取文本和 JSON。使用本机工作台可以读取 YAML。');
        records = (await post('/decode-yaml', {text})).fields;
      } else if (/\.json$/i.test(file.name)) {
        try { records = PlanIntake.parseObject(JSON.parse(text)); }
        catch { throw new Error('这个 JSON 文件无法读取，请检查格式。'); }
      } else if (/\.(?:txt|md)$/i.test(file.name)) records = PlanIntake.parseText(text);
      else throw new Error('请选择文本、配置文件或图片。');
      next = {name: file.name, records};
    }
    if (reading !== attachmentVersion) {
      if (next.url) URL.revokeObjectURL(next.url);
      return;
    }
    if (attachment?.url) URL.revokeObjectURL(attachment.url);
    attachment = next;
    el('attachmentName').textContent = attachment.name;
    el('imageNotes').value = '';
    if (next.url) el('imagePreview').src = next.url;
    else el('imagePreview').removeAttribute('src');
    show('imagePreview', Boolean(next.url));
    show('transcription', Boolean(next.url));
    show('attachmentCard', true);
  } catch (error) {
    if (reading === attachmentVersion) notice('composeError', error.message);
  } finally {
    if (reading === attachmentVersion) {
      el('analyze').disabled = false;
      el('attachmentFile').value = '';
    }
  }
}

function analyzeIntake(fields = answers) {
  const fileData = attachment?.url ? PlanIntake.parseText(el('imageNotes').value) : attachment?.records || [];
  return PlanIntake.inspect(el('description').value, fileData, attachment?.name, fields);
}

function openReview() {
  notice('composeError', '');
  if (!el('description').value.trim() && !attachment) {
    notice('composeError', '先描述一下需求，或者加一份参考资料。');
    el('description').focus();
    return;
  }
  if (attachment?.url && !el('imageNotes').value.trim()) {
    notice('composeError', '请添加一句和本次检查有关的图片说明。');
    el('imageNotes').focus();
    return;
  }
  answers = {};
  forcedQuestion = null;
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
  currentQuestion = forcedQuestion || analysis.pending[0];
  el('reviewHint').textContent = currentQuestion ? '一次补一项，已经识别的内容会留在这里。' : '请确认下面的信息与你想做的检查一致。';
  show('questionForm', Boolean(currentQuestion));
  show('confirmRow', !currentQuestion);
  notice('reviewError', '');
  notice('answerError', '');
  if (!currentQuestion) return;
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
  el(currentQuestion ? 'answer' : 'confirm').focus();
}

async function confirm() {
  const data = PlanIntake.handoff(analysis);
  const buttons = [...el('review').querySelectorAll('button')];
  buttons.forEach(button => { button.disabled = true; });
  notice('reviewError', '');
  try {
    record = offline ? {
      schema_version: 1, ...data, request_id: `intake_offline_${Date.now()}`, confirmed_at: new Date().toISOString(),
    } : await post('/handoff', data);
    el('doneHint').textContent = offline ? '交接单已生成，可下载后交给项目组。' : '交接单已保存。你也可以下载一份交给项目组。';
    el('handoff').textContent = JSON.stringify(record, null, 2);
    switchStage('done');
    el('doneTitle').focus();
  } catch (error) {
    notice('reviewError', error.message);
  } finally {
    buttons.forEach(button => { button.disabled = false; });
  }
}

function download() {
  if (!record) return;
  const link = document.createElement('a');
  link.href = URL.createObjectURL(new Blob([JSON.stringify(record, null, 2)], {type: 'application/json'}));
  link.download = `${record.request_id}.json`;
  link.click();
  window.setTimeout(() => URL.revokeObjectURL(link.href), 1000);
}

el('attachmentFile').addEventListener('change', event => {
  const selected = event.target.files[0];
  if (selected) addAttachment(selected);
});
el('removeAttachment').onclick = () => { cleanAttachment(); el('analyze').disabled = false; notice('composeError', ''); };
el('requirementForm').onsubmit = event => { event.preventDefault(); openReview(); };
el('questionForm').onsubmit = event => { event.preventDefault(); answerQuestion(el('answer').value); };
el('edit').onclick = () => { switchStage('compose'); el('description').focus(); };
el('confirm').onclick = confirm;
el('download').onclick = download;
el('startOver').onclick = () => {
  el('description').value = '';
  cleanAttachment();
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
