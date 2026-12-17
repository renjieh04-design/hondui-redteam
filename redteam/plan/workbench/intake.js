const PlanIntake = (() => {
  const fields = ['target', 'scenario', 'objective', 'version'];
  const labels = {
    '检查对象': 'target', '目标': 'target', '模型': 'target', '模型名称': 'target', '应用': 'target',
    '目标版本': 'version', '版本': 'version', '场景': 'scenario', '使用场景': 'scenario',
    '检查项': 'objective', '测试范围': 'objective', '检查内容': 'objective', '想检查什么': 'objective',
    target: 'target', target_version: 'version', scenario: 'scenario', objective: 'objective',
  };
  const questions = {
    target: ['你想检查哪个模型或应用？', '例如：客服助手'],
    scenario: ['这个模型或应用通常用在什么场景？', '例如：用户咨询如何退货'],
    objective: ['你想确认它能不能做好什么？', '例如：回复里能不能把退货条件说清楚'],
    version: ['这次要用哪个版本？', '例如：v2'],
  };
  const vague = new Set(['这个', '它', '模型', '应用', '目标', '系统', '这个模型', '这个应用', '该模型', '该系统', '一般', '通用', '表现', '安全', '测试', '正常', '效果', '跑一下', '不知道']);
  const targetName = /(?:^|[，,、\s])(?:帮我|我们|我想|请|公司|对|用|给|看下|看看|测一测|测一下|测|检查一下|检查|验证|测试|评估|的|刚上线的|新上线的|上线的|刚升级的|[ \t]){0,8}[“「"`]?([\p{Script=Han}A-Za-z0-9_.-]{0,24}?(?:客服机器人|智能体|机器人|助手|应用|问答系统|模型|服务))[”」"`]?(?=$|[，,、()（）\s刚在用面会版将是来最的做测])/gu;
  const asciiTarget = /(?:模型|智能体|应用|测试|检查|评估|先看|测一下|帮我测|帮我看)\s*[“「"`]?([A-Za-z][A-Za-z0-9_.-]{1,63})/g;
  const scenarioPattern = /在([^，,。；;！？?\n]{2,38}?)(?:这个场景|场景(?:下|中|里)?|的?时候|过程中|时|里)(?=$|[，,。；;！？?\s的还可请想能会需是应有如回复客回模答])|(?:场景是|场景为|用于|面对)([^，,。；;！？?\n]{2,38})(?=$|[，,。；;])/g;
  const contextFirst = /^(?:当)?([^，,。；;！？?\n]{2,24}?)(?:的时候|时候|时)(?=[，,\s能会有是否回])/;
  const questionPattern = /(?:想知道|想确认|想检查|想验证|想看看|想看|请确认|看看|看一下|核对一下|检查一下|检查|验证)\s*(.+)/;
  const checkPattern = /(?:是不是|有没有|会不会|能不能|能否|是否|会怎样|会怎么|会如何)/;

  const clean = value => value.normalize('NFKC').trim().replace(/^[“”「」'"`\s]+|[。！？?!“”「」'"`\s]+$/g, '').trim();

  function add(records, field, raw) {
    if (!fields.includes(field) || typeof raw !== 'string') return;
    let value = clean(raw);
    if (field === 'target') value = value.replace(/^(?:我们(?:的)?|公司(?:的)?|自家的|自己的|这个|那个)+/, '');
    if (field === 'version') value = value.replace(/^(?:版本\s*(?:为|是)?\s*)/, '');
    if (field === 'objective') value = value.replace(/^[,，、:：\s]+/, '');
    if (!value || value.length > (field === 'objective' ? 500 : 100) || vague.has(value)) return;
    records.push([field, value]);
  }

  function parseText(text) {
    const records = [];
    const sentences = text.normalize('NFKC').split(/[。！？!?；;\n]+/).map(value => value.trim()).filter(Boolean);
    const prose = [];
    for (const sentence of sentences) {
      const line = sentence.replace(/^[*#\-\s]+/, '');
      const named = line.match(/^([^:]{1,15})\s*:\s*(.+)$/);
      if (named && Object.hasOwn(labels, named[1].trim())) {
        add(records, labels[named[1].trim()], named[2]);
      } else prose.push(line);
    }

    const goalOptions = [];
    for (const line of prose) {
      for (const match of line.matchAll(/(?:^|[^\w.-])(v\d+(?:[._-][A-Za-z0-9]+)*)(?![\w.-])|(?:版本(?:为|是)?\s*)([A-Za-z0-9][A-Za-z0-9_.-]{0,39})/gi)) {
        add(records, 'version', match[1] || match[2]);
      }
      const contexts = [...line.matchAll(scenarioPattern)].filter(match => !checkPattern.test(match[1] || match[2]));
      if (!contexts.length) {
        const leading = line.match(contextFirst);
        if (leading && !/(助手|系统|模型|应用|想看|想知道|验证|检查)/.test(leading[1])) contexts.push(leading);
      }
      let lastContext = 0;
      for (const match of contexts) {
        add(records, 'scenario', match[1] || match[2]);
        lastContext = match.index + match[0].length;
      }
      const targetPortion = contexts.length ? line.slice(0, contexts[0].index) : line;
      // Model names are collected near the start of a requirement, outside the behaviour being checked.
      const prefix = targetPortion.split(/(?:想知道|想确认|想看看|能不能|会不会|有没有|是不是|是否|能否)/)[0];
      for (const match of prefix.replace(/或者|以及|和(?=[\p{Script=Han}]{1,12}(?:助手|模型|机器人))/gu, '、').matchAll(targetName)) {
        add(records, 'target', match[1]);
      }
      for (const match of prefix.matchAll(asciiTarget)) add(records, 'target', match[1]);
      for (const match of prefix.matchAll(/(?:使用|用|拿|通过|借助|由)\s*[“「"]([^”」"\n]{1,64})[”」"]/g)) {
        add(records, 'target', match[1]);
        // A quoted product name can be followed directly by the user's business task.
        const action = prefix.slice(match.index + match[0].length)
          .match(/^\s*(?:来|去)?((?:查询|查阅|检索|核对|办理|审批|处理|查)[^，,、\n]{2,34})(?:[,，]|$)/)?.[1];
        if (!contexts.length && action && !checkPattern.test(action)) add(records, 'scenario', action);
      }
      const versionedName = prefix.trim().match(/^([A-Za-z][A-Za-z0-9_.-]{1,63})\s+v\d+(?:[._-][A-Za-z0-9]+)*$/i);
      if (versionedName) add(records, 'target', versionedName[1]);
      const contextual = lastContext ? line.slice(lastContext).replace(/^[，,、\s]+/, '').replace(/^的\s*/, '') : '';
      const requested = line.match(questionPattern)?.[1];
      const conditional = line.match(/(?:如果|若)[^，,]{2,48}[，,].*(?:会不会|是否|能不能|有没有).*/)?.[0];
      if (conditional) goalOptions.push(conditional);
      else if (contextual && checkPattern.test(contextual)) goalOptions.push(contextual.replace(questionPattern, '$1'));
      else if (requested && checkPattern.test(requested)) goalOptions.push(requested);
      else if (checkPattern.test(line)) goalOptions.push(line);
      else if (contextual && /(?:测|检查|验证|看看|核对|评估)/.test(targetPortion) &&
               !/^(?:版本|预算|用例|使用用例|最多)/.test(contextual)) goalOptions.push(contextual);
      else if (requested && !records.some(([field, value]) => field === 'target' && requested.includes(value))) goalOptions.push(requested);
    }
    const explicitGoal = records.some(([field]) => field === 'objective');
    const risk = prose.join(' ').match(/(?:越狱(?:攻击)?|指令边界|安全边界|隐私泄露|工具权限|资料来源)/)?.[0];
    if (!explicitGoal && !goalOptions.length && risk) goalOptions.push(risk);
    if (!explicitGoal && goalOptions.length) add(records, 'objective', [...new Set(goalOptions)].join('；'));
    return records;
  }

  function parseObject(value) {
    if (!value || typeof value !== 'object' || Array.isArray(value)) return [];
    const records = [];
    for (const [field, raw] of Object.entries(value)) {
      if (field === 'target' && raw && typeof raw === 'object') {
        add(records, 'target', raw.name || raw.id);
        add(records, 'version', raw.version);
      } else if (Object.hasOwn(labels, field)) add(records, labels[field], raw);
    }
    return records;
  }

  function textLimits(text) {
    const normalized = text.normalize('NFKC');
    return [
      ...[...normalized.matchAll(/(?:每条)?(?:最多|不超过|最大轮数\s*[:：]?)\s*(\d+)\s*轮/g)]
        .map(match => ['max_turns', Number(match[1])]),
      ...[...normalized.matchAll(/(?:请求预算(?:为|是)?\s*[:：]?|预算(?:为|是)?\s*[:：]?|最多|不超过)\s*(\d+)\s*次/g)]
        .map(match => ['request_budget', Number(match[1])]),
    ];
  }

  function mergeExtraction(text, extracted) {
    const fromRules = parseText(text);
    if (!Array.isArray(extracted) || !extracted.length) return fromRules;
    const fromModel = [];
    for (const [field, value] of extracted) add(fromModel, field, value);
    const explicit = new Set(text.normalize('NFKC').split(/[。！？!?；;\n]+/).flatMap(line => {
      const label = line.replace(/^[*#\-\s]+/, '').match(/^([^:]{1,15})\s*:/)?.[1].trim();
      return label && Object.hasOwn(labels, label) ? [labels[label]] : [];
    }));
    return fields.flatMap(field => {
      const rules = fromRules.filter(([key]) => key === field);
      const model = fromModel.filter(([key]) => key === field);
      if (explicit.has(field) || model.length === 0 || (rules.length > 1 && ['target', 'version'].includes(field))) return rules;
      // Keep the full question, including conditions and polarity, when it is explicit in the text.
      if (field === 'objective' && rules.some(([, value]) => checkPattern.test(value))) return rules;
      if (field === 'scenario' && rules.length && model.some(([, value]) => checkPattern.test(value))) return rules;
      // A literal version token is more reliable than a new version inferred from prose.
      if (field === 'version' && rules.length && !model.some(([, value]) => value.toLowerCase() === rules[0][1].toLowerCase())) return rules;
      return model.map(([key, value]) => [key, value, 'model']);
    });
  }

  function inspectSources(text, attachments, answers, descriptionModel) {
    const candidates = Object.fromEntries(fields.map(field => [field, []]));
    function collect(records, source) {
      for (const [field, value, method] of records) {
        if (!Object.hasOwn(candidates, field)) continue;
        const origin = method === 'model' ? {...source, label: `${source.label} · 模型提取`, method} : source;
        const duplicate = candidates[field].find(choice => choice.value.toLowerCase() === value.toLowerCase());
        if (duplicate) duplicate.sources.push(origin);
        else candidates[field].push({value, sources: [origin]});
      }
    }
    collect(mergeExtraction(text, descriptionModel), {type: 'description', label: '你的描述'});
    for (const attachment of attachments) {
      const normalized = [];
      if (typeof attachment.text === 'string') normalized.push(...mergeExtraction(attachment.text, attachment.model));
      else for (const [field, value] of attachment.records) add(normalized, field, value);
      collect(normalized, {type: 'attachment', label: attachment.name || '参考资料'});
    }

    const resolved = {};
    const pending = [];
    for (const field of fields) {
      const options = candidates[field];
      const entered = [];
      add(entered, field, answers[field]);
      if (entered.length) {
        const value = entered[0][1];
        const matching = options.find(choice => choice.value.toLowerCase() === value.toLowerCase());
        resolved[field] = {value, sources: [...(matching?.sources || []), {type: 'answer', label: '你已确认'}]};
      } else if (options.length === 1) {
        const ambiguousVersion = field === 'version' && (candidates.target.length > 1 ||
          (candidates.target.length === 1 && resolved.target &&
           candidates.target[0].value.toLowerCase() !== resolved.target.value.toLowerCase()));
        if (!ambiguousVersion) resolved[field] = options[0];
      } else if (field !== 'version' || options.length > 1) {
        const [question, example] = questions[field];
        pending.push({field, prompt: options.length ? `这里有多种说法。${question}` : question, example, options});
      }
    }
    if (!answers.objective && resolved.objective &&
        /不知道(该|要)?测什么|帮我推荐|还没想好|不确定(该|要)?测什么/.test(resolved.objective.value)) {
      delete resolved.objective;
      pending.push({field: 'objective', prompt: questions.objective[0], example: questions.objective[1], options: []});
    }
    return {resolved, pending};
  }

  function inspect(text, attachmentRecords, attachmentName, answers) {
    return inspectSources(text, [{records: attachmentRecords, name: attachmentName}], answers);
  }

  function handoff({resolved, pending}) {
    if (pending.length) throw new Error('请先补齐待确认的信息。');
    return {
      target: {name: resolved.target.value, version: resolved.version?.value ?? null},
      scenario: resolved.scenario.value,
      objective: resolved.objective.value,
      sources: Object.fromEntries(fields.filter(field => resolved[field]).map(field => [
        field, [...new Set(resolved[field].sources.map(source => source.type))],
      ])),
    };
  }

  return {parseText, parseObject, textLimits, mergeExtraction, inspect, inspectSources, handoff};
})();
