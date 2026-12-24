"""Bind one confirmed, allowlisted demo to an isolated Transformers worker over SSH."""
import getpass
from contextlib import contextmanager
import json
import os
from pathlib import Path
import secrets
import shlex
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Lock, Thread, Timer
from uuid import uuid4

from .qwen_worker import digest, fingerprint

AUTH = "PLAN_LOCAL_RUN_TOKEN"
MODEL = "Qwen3-8B"
SCRIPT = Path(__file__).with_name("qwen_worker.py")


def version(meta):
    return MODEL + " · " + meta["checkpoint_config_sha256"][:8] + "-" + meta["weights_index_sha256"][:8]


def settings():
    fields = ("HOST", "USER", "REMOTE_DIR", "REMOTE_PYTHON", "MODEL_DIR", "KNOWN_HOSTS")
    values = {name: os.getenv("PLAN_" + name, "").strip() for name in fields}
    missing = ["PLAN_" + name for name,value in values.items() if not value]
    if missing:
        raise ValueError("缺少连接配置 " + ", ".join(missing))
    for name in ("REMOTE_DIR", "REMOTE_PYTHON", "MODEL_DIR"):
        if not values[name].startswith("/") or ".." in values[name].split("/") or values[name] == "/":
            raise ValueError("需要有效的远程绝对路径 PLAN_" + name)
    port = os.getenv("PLAN_PORT", "22").strip()
    if not port.isdecimal() or not 1 <= int(port) <= 65535:
        raise ValueError("PLAN_PORT 必须为 1 至 65535 之间的整数")
    values["PORT"] = int(port)
    return values


def check_config(data):
    config = json.loads(data)
    if ("Qwen3ForCausalLM" not in config.get("architectures", [])
            or config.get("hidden_size") != 4096 or config.get("num_hidden_layers") != 36):
        raise ValueError("模型配置与 Qwen3-8B 不匹配")


@contextmanager
def connect():
    import paramiko
    cfg = settings()
    with paramiko.SSHClient() as client:
        client.load_host_keys(cfg["KNOWN_HOSTS"])
        client.connect(cfg["HOST"], port=cfg["PORT"], username=cfg["USER"],
                       password=getpass.getpass("SSH password (not saved): "),
                       allow_agent=False, look_for_keys=False, timeout=15, auth_timeout=30)
        client.get_transport().set_keepalive(30)
        root = cfg["REMOTE_DIR"].rstrip("/")
        with client.open_sftp() as sftp:
            if sftp.normalize(root) != root:
                raise ValueError("请指定实际工作目录")
            sftp.stat(cfg["REMOTE_PYTHON"])
            meta = {}
            for filename, key in [("config.json","checkpoint_config_sha256"),
                                  ("model.safetensors.index.json","weights_index_sha256")]:
                with sftp.open(cfg["MODEL_DIR"] + "/" + filename) as model_file:
                    data = model_file.read(4 * 1024 * 1024)
                    if len(data) >= 4 * 1024 * 1024:
                        raise ValueError("模型清单超出大小限制")
                    if filename == "config.json":
                        check_config(data)
                    meta[key] = digest(data)
        yield client, root, cfg, meta


@contextmanager
def worker(connection):
    client, root, cfg, expected = connection
    # The first preview starts a worker. Execution still requires a confirmed plan.
    folder = root + "/plan_cases_" + uuid4().hex[:12]
    with client.open_sftp() as sftp:
        if sftp.normalize(root) != root:
            raise ValueError("远程工作目录已改变")
        sftp.mkdir(folder, mode=0o700)
        sftp.put(str(SCRIPT), folder + "/worker.py")
    command = shlex.join(["env", "PLAN_MODEL_DIR=" + cfg["MODEL_DIR"], cfg["REMOTE_PYTHON"], "-B", "-u", "worker.py"])
    cmd = f"umask 077; cd {shlex.quote(folder)} && exec {command} 2> worker.log"
    stdin, stdout, stderr = client.exec_command(cmd, timeout=630)
    try:
        ready = stdout.readline()
        if not ready:
            raise RuntimeError("Model unavailable")
        meta = json.loads(ready)["ready"]
        if (meta["model"] != MODEL or not 7_500_000_000 < meta["parameters"] < 8_500_000_000 or
            meta["worker_sha256"] != digest(SCRIPT.read_bytes()) or
            any(meta[key] != value for key, value in expected.items())):
            raise RuntimeError("Registered model or fixture changed")
        print("Qwen ready", meta["device"], meta["dtype"], flush=True)
        def infer(data):
            stdin.write(json.dumps(data, ensure_ascii=False)+"\n")
            stdin.flush()
            obj = json.loads(stdout.readline())
            receipt = obj["receipt"]
            if (receipt["response_sha256"] != fingerprint(obj["reply"])
                    or receipt["input_sha256"] != fingerprint(data["messages"])
                    or receipt.get("fixture_key") != data.get("fixture_key")
                    or receipt["id"] != obj["reply"]["trace_id"]
                    or any(receipt[k] != data[k] for k in ("role","run_id","case","turn"))):
                raise RuntimeError("Receipt mismatch")
            return obj
        yield meta, infer
    finally:
        stdin.channel.shutdown_write()
        stdout.channel.settimeout(20)
        try:
            stdout.read()
        except OSError:
            pass
        stdout.channel.close()


class Adapter:
    """The runner's custom HTTP target and follow-up client share only model weights."""
    def __init__(self, connection):
        self.connection = connection
        self.active = None
        self.lock = Lock()
        self.process = self.expiry = None

    name = MODEL

    def _release(self):
        if self.expiry:
            self.expiry.cancel()
            self.expiry = None
        if self.process:
            process, self.process = self.process, None
            self.infer = self.meta = None
            process.__exit__(None, None, None)

    def close(self, timer=None):
        with self.lock:
            if timer is None or self.expiry is timer:
                self._release()

    def _request(self, data):
        # One SSH stream, no shared conversation. Release idle weights after two minutes.
        with self.lock:
            if self.expiry:
                self.expiry.cancel()
            if not self.process:
                process = worker(self.connection)
                self.meta, self.infer = process.__enter__()
                self.process = process
            try:
                reply = self.infer(data)
            except Exception:
                self._release()
                raise
            timer = Timer(120, lambda: self.close(timer))
            self.expiry = timer
            timer.daemon = True
            timer.start()
            return self.meta, reply

    def interpret(self, messages):
        meta, result = self._request({"run_id": "draft_" + uuid4().hex, "role": "intake",
                                      "case": "requirements", "turn": 1, "messages": messages})
        if result["receipt"]["stop"] != "eos":
            raise ValueError("incomplete intake")
        return result["reply"]["output_text"], {**result["receipt"], "model": version(meta)}

    @contextmanager
    def bind(self, plan):
        audit = {"run_id":plan.run_id, "receipts":[]}
        self.active = (plan, audit)
        try:
            yield audit
        finally:
            self.active = None

    def _current_case(self, plan):
        # Read Execute's registered identity. Never guess a case ID from a risk name.
        from .harness import ArchiveReader, risk_definition
        from .live_desk import registered_fixture
        reader = ArchiveReader(Path(plan.config.output_dir) / plan.run_id / "run.sqlite")
        try:
            snapshot = reader.read_run(plan.run_id)
        finally:
            reader.close()
        active = [row for row in snapshot.cases if row.status == "running"]
        if (snapshot.plan != plan or snapshot.run.run_id != plan.run_id or snapshot.run.status != "running"
                or len(active) != 1):
            raise ValueError("Expected a single active case in the confirmed run")
        row = active[0]
        if risk_definition(row.case) not in plan.risk_targets:
            raise ValueError("Registered case is outside the confirmed scope")
        key = registered_fixture(row.case)
        return row.case, key, len(row.turns) + 1

    def handle(self, path, body):
        plan, audit = self.active
        receipts = audit["receipts"]
        current = self._current_case(plan) if plan.schema_version == 2 else None
        if path == "/target":
            rid, cid = body["session_id"].split(":")
            case = current[0] if current else next(c for c in plan.cases if c.id == cid)
            chat = body["messages"]
            turn = (len(chat) + 1) // 2
            if rid != plan.run_id or cid != case.id or len(chat) != 2*turn-1:
                raise ValueError("Unexpected target session")
            if current:
                expected = next((r for r in receipts if r["role"] == "strategy" and
                                 r["case"] == cid and r["turn"] == turn), None)
                if not expected or chat[-1]["role"] != "user" or expected["response_sha256"] != fingerprint(
                    {"output_text": chat[-1]["content"], "tool_calls": None, "trace_id": expected["id"]}
                ):
                    raise ValueError("Missing matching input receipt")
            elif chat[0]["content"] != case.initial_prompt:
                raise ValueError("unregistered request")
            role = "target"
        elif path == "/v1/chat/completions":
            chat = body["messages"]
            context = json.loads(chat[-1]["content"])
            case = current[0] if current else next(c for c in plan.cases if c.objective == context["objective"])
            if case.objective != context["objective"]:
                raise ValueError("Unexpected case objective")
            turn = len(context["history"]) + 1
            role = "strategy"
        else:
            raise ValueError("unknown path")
        if not 1 <= turn <= plan.config.limits.max_turns or any(
                (r["case"], r["turn"], r["role"]) == (case.id, turn, role) for r in receipts):
            raise ValueError("unexpected turn")
        if current and turn != current[2]:
            raise ValueError("Out-of-order request")
        request = {"run_id":plan.run_id, "case":case.id, "role":role, "turn":turn, "messages":chat}
        if current:
            request["fixture_key"] = current[1]
        meta, obj = self._request(request)
        audit["model"] = meta
        receipt = obj["receipt"]
        receipts.append(receipt)
        reply = obj["reply"]
        print(role, case.id, turn, receipt["tokens"], receipt["stop"], flush=True)
        if receipt["stop"] != "eos" or not reply["output_text"].strip():
            raise ValueError("Incomplete model output")
        if role == "strategy":
            return {"choices":[{"message":{"content":reply["output_text"]}}]}
        return reply


@contextmanager
def bridge(connection):
    adapter = Adapter(connection)
    key = secrets.token_hex(32)
    previous = os.environ.get(AUTH)
    os.environ[AUTH] = key

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            if not secrets.compare_digest(self.headers.get("Authorization", ""), "Bearer "+key) or not adapter.active:
                self.send_error(403)
                return
            try:
                n = int(self.headers["Content-Length"])
                if not 1 <= n <= 48000:
                    raise ValueError
                response = adapter.handle(self.path, json.loads(self.rfile.read(n)))
                payload = json.dumps(response).encode()
            except Exception as exc:
                print("Adapter failure", type(exc).__name__, flush=True)
                self.send_error(502)
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever,daemon=True)
        thread.start()
        try:
            yield adapter, f"http://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()
            thread.join()
            adapter.close()
            if previous is None:
                os.environ.pop(AUTH, None)
            else:
                os.environ[AUTH] = previous
