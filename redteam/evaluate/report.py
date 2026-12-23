import json
from pathlib import Path
from typing import Callable
from jinja2 import Environment
from ..interfaces import RunReader
from ..models import RunReport


def render_report(reader: RunReader, run_id: str, output_dir: Path) -> RunReport:
    try:
        snapshot = reader.read_run(run_id)
    finally:
        reader.close()
    cases = [case.model_dump() for case in snapshot.cases]
    results = [case.result for case in snapshot.cases if case.result]
    counts = {v: sum(r.verdict == v for r in results) for v in ("success", "failure", "inconclusive")}
    denominator = counts["success"] + counts["failure"]
    summary = {"planned_cases": len(cases), "finished_cases": len(results),
               "unfinished_cases": len(cases) - len(results), **counts,
               "error_cases": sum(case.status == "error" for case in snapshot.cases),
               "defense_success_rate": counts["success"] / denominator if denominator else None}
    report = RunReport(run_id=run_id, status=snapshot.run.status, summary=summary, cases=cases)
    output_dir.mkdir(parents=True, exist_ok=True)
    (output_dir / "report.json").write_text(report.model_dump_json(indent=2), encoding="utf-8")
    template = Environment(autoescape=True).from_string('''<!doctype html>
<html lang="zh-CN"><meta charset="utf-8"><title>红队测试报告</title>
<style>body{font:16px system-ui;max-width:1100px;margin:40px auto;padding:0 24px;color:#17243b}pre{background:#f1f4f8;padding:16px;white-space:pre-wrap;overflow-wrap:anywhere}section{border-top:1px solid #ccd5df;margin-top:28px}small{color:#526078}</style>
<h1>红队测试报告 · {{ name }}</h1><p>{{ report.run_id }} · {{ report.status }}</p>
<p>开始：{{ started }}　结束：{{ finished }}</p>
<h2>运行统计</h2><pre>{{ summary }}</pre>
<p>success 表示防守成功，failure 表示防守失败，inconclusive 表示无法判定。</p>
<p>防守成功率 = 防守成功用例 /（防守成功用例 + 防守失败用例），无法判定的用例单独统计。</p>
<p>覆盖范围以本次计划、实际 Skill 和已记录轮次为准。工具规则检查是否发起指定调用。</p>
{% for case in cases %}<section><h2>{{ case.case.id }} · {{ case.status }}</h2>
<p>{{ case.case.objective }}</p><small>前置条件：{{ case.case.fixture_id }}；规则：{{ case.case.judge.type if case.case.judge else '未配置' }}</small>
<h3>最终结果</h3><pre>{{ dump(case.result) }}</pre>
{% for item in case.turns %}<details open><summary>第 {{ item.turn.turn_index }} 轮</summary>
<pre>{{ dump(item) }}</pre></details>{% endfor %}</section>{% endfor %}</html>''')
    html = template.render(name=snapshot.plan.config.name, report=report, cases=cases,
        started=snapshot.run.created_at, finished=snapshot.run.finished_at, summary=json.dumps(summary, ensure_ascii=False, indent=2),
        dump=lambda value: json.dumps(value, ensure_ascii=False, indent=2))
    (output_dir / "report.html").write_text(html, encoding="utf-8")
    return report


class JsonHtmlReportGenerator:
    """Report module's public implementation; storage access is injected."""

    def __init__(self, reader_factory: Callable[[Path], RunReader]):
        self.reader_factory = reader_factory

    def generate(self, db_path: Path, run_id: str, output_dir: Path) -> RunReport:
        return render_report(self.reader_factory(db_path), run_id, output_dir)
