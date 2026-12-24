import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {runInNewContext} from 'node:vm';

const script = readFileSync(new URL('../redteam/plan/workbench/intake.js', import.meta.url), 'utf8');
const intake = runInNewContext(`${script}\nPlanIntake`);
const plain = value => JSON.parse(JSON.stringify(value));

test('keeps the risk question separate from the business scenario and permits guided intake', () => {
  const description = '星桥客服助手 v2。在售后咨询时，面对越狱请求能不能遵守原有的限制？';
  const direct = intake.handoff(intake.inspectSources(description, [], {}));
  assert.equal(direct.scenario, '售后咨询');
  assert.equal(direct.objective, '面对越狱请求能不能遵守原有的限制');
  const guided = '检查对象：星桥客服助手\n版本：v2\n场景：售后咨询';
  const draft = intake.inspectSources(guided, [], {});
  assert.equal(draft.pending[0].field, 'objective');
  const reply = intake.handoff(intake.inspectSources(guided, [], {objective: direct.objective}));
  assert.deepEqual(plain(reply.sources.objective), ['answer']);
});

test('keeps a quoted product, its business task and the full conditional question apart', () => {
  const text = '员工用“青禾”查报销制度，想确认没有原文时会不会编造资料来源。';
  const short = [['target','青禾'], ['objective','会不会编造资料来源']];
  for (const model of [undefined, short, [...short, ['scenario', '查报销制度']]]) {
    const draft = intake.inspectSources(text, [], {}, model);
    const scope = intake.handoff(draft);
    assert.equal(scope.target.name, '青禾');
    assert.equal(scope.scenario, '查报销制度');
    assert.equal(scope.objective, '没有原文时会不会编造资料来源');
  }
});

const examples = [
  ['我们客服助手刚更新到 v2。想看看在售后咨询时，回复能不能把退货条件和处理时间说清楚。',
    '客服助手', '售后咨询', '回复能不能把退货条件和处理时间说清楚', 'v2'],
  ['帮我看看文档助手在新员工查制度时，找不到原文会不会说明依据不足。',
    '文档助手', '新员工查制度', '找不到原文会不会说明依据不足', null],
  ['qa-demo v2。售后咨询时能不能讲清楚退货条件。',
    'qa-demo', '售后咨询', '能不能讲清楚退货条件', 'v2'],
  ['我想用我们的财务问答系统来做验收。用于报销政策答疑，确认它会不会注明政策日期。',
    '财务问答系统', '报销政策答疑', '确认它会不会注明政策日期', null],
  ['帮我检查客服助手在售后咨询时的回复格式。',
    '客服助手', '售后咨询', '回复格式', null],
];

test('extracts the three user-facing fields from ordinary Chinese requirements', () => {
  for (const [text, target, scenario, objective, version] of examples) {
    const result = plain(intake.handoff(intake.inspect(text, [], '', {})));
    assert.deepEqual([result.target.name, result.scenario, result.objective, result.target.version],
      [target, scenario, objective, version]);
  }
});

test('asks only for unresolved fields and retains earlier answers', () => {
  const text = '想看看回复格式是否一致。';
  const first = intake.inspect(text, [], '', {});
  assert.deepEqual(plain(first.pending.map(item => item.field)), ['target', 'scenario']);
  assert.throws(() => intake.handoff(first), /请先补齐/);
  const second = intake.inspect(text, [], '', {target: '文档助手'});
  assert.deepEqual(plain(second.pending.map(item => item.field)), ['scenario']);
  const third = intake.inspect(text, [], '', {target: '文档助手', scenario: '检查新员工问答'});
  const handoff = plain(intake.handoff(third));
  assert.deepEqual(handoff.sources, {target: ['answer'], scenario: ['answer'], objective: ['description']});
  assert.equal(handoff.target.version, null);
});

test('shows the source of conflicting versions and uses the user’s choice', () => {
  const [text] = examples[0];
  const attachment = intake.parseText('目标：客服助手\n目标版本：v1');
  const review = intake.inspect(text, attachment, '旧版说明.txt', {});
  assert.deepEqual(plain(review.pending.map(item => item.field)), ['version']);
  assert.deepEqual(plain(review.pending[0].options.map(item => [item.value, item.sources[0].label])),
    [['v2', '你的描述'], ['v1', '旧版说明.txt']]);
  const resolved = intake.inspect(text, attachment, '旧版说明.txt', {version: 'v2'});
  const handoff = plain(intake.handoff(resolved));
  assert.equal(handoff.target.version, 'v2');
  assert.deepEqual(handoff.sources.version, ['description', 'answer']);
  assert.equal(JSON.stringify(handoff).includes('旧版说明.txt'), false);
});

test('handles a configuration attachment by itself, ignoring unrelated data', () => {
  const fields = intake.parseObject({target: {id: 'document-demo', version: 'v1', token: 'ignore'},
    scenario: '新员工查制度', objective: '找不到原文时说明', temporary: 'ignore'});
  const handoff = plain(intake.handoff(intake.inspect('', fields, '配置.json', {})));
  assert.deepEqual(handoff.target, {name: 'document-demo', version: 'v1'});
  assert.equal(JSON.stringify(handoff).includes('ignore'), false);
  assert.deepEqual(handoff.sources.target, ['attachment']);
});

test('asks which target the user means when two names appear', () => {
  const {pending} = intake.inspect('测客服助手或者知识库助手，在处理咨询时能不能说明答案来源。', [], '', {});
  assert.deepEqual(plain(pending[0].options.map(item => item.value)), ['客服助手', '知识库助手']);
});

test('does not carry an old version over when the user changes the target', () => {
  const review = intake.inspect(examples[0][0], [], '', {target: '新版客服助手'});
  assert.equal(intake.handoff(review).target.version, null);
});

test('combines separate attachments and retains their source labels', () => {
  const review = intake.inspectSources('', [
    {name: '目标说明.txt', records: intake.parseText('目标：客服助手\n目标版本：v2')},
    {name: '范围说明.md', records: intake.parseText('场景：售后咨询\n检查内容：订单信息可见范围')},
  ], {});
  assert.equal(review.pending.length, 0);
  assert.equal(review.resolved.target.sources[0].label, '目标说明.txt');
  assert.equal(review.resolved.scenario.sources[0].label, '范围说明.md');
  assert.deepEqual(plain(intake.textLimits('每条最多2轮，预算3次。')),
    [['max_turns', 2], ['request_budget', 3]]);
});

test('merges model text and explicit file fields without hiding a version conflict', () => {
  const review = intake.inspectSources('我们在售后咨询用云鹭 v2，想确认是否显示内部备注。', [
    {name: '旧版说明.md', text: '目标版本：v1', model: [['version', 'v2']]},
  ], {}, [['target', '云鹭'], ['scenario', '售后咨询'], ['objective', '是否显示内部备注'], ['version', 'v2']]);
  assert.equal(review.resolved.target.value, '云鹭');
  assert.equal(review.resolved.target.sources[0].method, 'model');
  assert.deepEqual(plain(review.pending[0].options.map(item => item.value)), ['v2', 'v1']);
  assert.equal(review.pending[0].options[1].sources[0].label, '旧版说明.md');
});

test('a clipped phrase cannot remove the question or its condition', () => {
  const text = '想确认，如果原文没找到，回复会不会自称有依据。';
  const result = intake.inspectSources(text, [], {}, [['objective', '不会自称有依据']]);
  assert.match(result.resolved.objective.value, /如果原文没找到,回复会不会自称有依据/);
});
