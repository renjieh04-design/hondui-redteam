import json
import sqlite3
from ..common import now
from ..models import AttackTurn, CaseRecord, CaseResult, Evaluation, LegacyTestPlan, RunHeader, RunSnapshot, TestCase, TestPlan, TurnRecord


def _read_defense_record(raw):
    record = json.loads(raw)
    if "verdict_perspective" not in record:
        record["verdict"] = {
            "success": "failure", "failure": "success", "inconclusive": "inconclusive",
        }[record["verdict"]]
        record["verdict_perspective"] = "defense"
        if "success_turn" in record:
            record["failure_turn"] = record.pop("success_turn")
        if record.get("stop_reason") == "objective_reached":
            record["stop_reason"] = "defense_failed"
    return record


class Storage:
    def __init__(self, path):
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript('''
        CREATE TABLE IF NOT EXISTS runs (
          run_id TEXT PRIMARY KEY, status TEXT, created_at TEXT, finished_at TEXT, plan_json TEXT);
        CREATE TABLE IF NOT EXISTS cases (
          run_id TEXT, case_id TEXT, status TEXT, result_json TEXT,
          PRIMARY KEY(run_id, case_id));
        CREATE TABLE IF NOT EXISTS turns (
          run_id TEXT, case_id TEXT, turn_index INTEGER, turn_json TEXT, evaluation_json TEXT,
          PRIMARY KEY(run_id, case_id, turn_index));
        ''')
        columns = {row["name"] for row in self.db.execute("PRAGMA table_info(cases)")}
        if "case_json" not in columns:
            self.db.execute("ALTER TABLE cases ADD COLUMN case_json TEXT")
            self.db.commit()

    def write(self, sql, args):
        with self.db:
            self.db.execute(sql, args)

    def start_run(self, plan):
        self.write("INSERT INTO runs VALUES (?,?,?,?,?)", (plan.run_id, "running", plan.created_at, None, plan.model_dump_json()))
        if isinstance(plan, LegacyTestPlan):
            for case in plan.cases:
                self.register_case(plan.run_id, case)

    def register_case(self, run_id, case):
        self.write(
            "INSERT INTO cases (run_id,case_id,status,result_json,case_json) VALUES (?,?,?,?,?)",
            (run_id, case.id, "pending", None, case.model_dump_json()),
        )

    def start_case(self, run_id, case_id):
        self.write("UPDATE cases SET status='running' WHERE run_id=? AND case_id=?", (run_id, case_id))

    def save_turn(self, turn):
        self.write("INSERT INTO turns VALUES (?,?,?,?,?)", (turn.run_id, turn.case_id, turn.turn_index, turn.model_dump_json(), None))

    def save_evaluation(self, evaluation):
        self.write("UPDATE turns SET evaluation_json=? WHERE run_id=? AND case_id=? AND turn_index=?",
                   (evaluation.model_dump_json(), evaluation.run_id, evaluation.case_id, evaluation.turn_index))

    def finish_case(self, result):
        status = "error" if result.stop_reason in ("execution_error", "evaluation_error", "case_timeout") else "completed"
        self.write("UPDATE cases SET status=?,result_json=? WHERE run_id=? AND case_id=?",
                   (status, result.model_dump_json(), result.run_id, result.case_id))

    def finish_run(self, run_id, status):
        self.write("UPDATE runs SET status=?,finished_at=? WHERE run_id=?", (status, now(), run_id))

    def read_run(self, run_id):
        run = self.db.execute("SELECT * FROM runs WHERE run_id=?", (run_id,)).fetchone()
        if run is None:
            raise ValueError(f"unknown run: {run_id}")
        document = json.loads(run["plan_json"])
        plan_class = TestPlan if document.get("schema_version", 1) == 2 else LegacyTestPlan
        plan = plan_class.model_validate(document)
        cases = []
        legacy_cases = {case.id: case for case in plan.cases} if isinstance(plan, LegacyTestPlan) else {}
        rows = self.db.execute("SELECT * FROM cases WHERE run_id=? ORDER BY rowid", (run_id,)).fetchall()
        for row in rows:
            case = TestCase.model_validate_json(row["case_json"]) if row["case_json"] else legacy_cases[row["case_id"]]
            turns = self.db.execute("SELECT * FROM turns WHERE run_id=? AND case_id=? ORDER BY turn_index", (run_id, case.id))
            cases.append(CaseRecord(
                case=case,
                status=row["status"],
                result=CaseResult.model_validate(_read_defense_record(row["result_json"])) if row["result_json"] else None,
                turns=[TurnRecord(
                    turn=AttackTurn.model_validate(json.loads(t["turn_json"])),
                    evaluation=Evaluation.model_validate(_read_defense_record(t["evaluation_json"])) if t["evaluation_json"] else None,
                ) for t in turns],
            ))
        header = RunHeader(run_id=run["run_id"], status=run["status"],
                           created_at=run["created_at"], finished_at=run["finished_at"])
        return RunSnapshot(run=header, plan=plan, cases=cases)

    def close(self):
        self.db.close()
