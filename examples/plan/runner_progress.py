"""Read only Execute's opt-in phase markers in the current local run.

The logger omits run_id. Never correlate by case_id alone or consume messages
from another thread. Persisted observations and evaluations take precedence.
"""
from contextlib import contextmanager
import logging
from threading import Lock, get_ident
from time import monotonic


_logger = logging.getLogger("redteam.execute.runner")
_lock = Lock()
_listeners = 0
_original_level = None
_MARKERS = {
    "case=%r turn=%d phase=strategy": "preparing",
    "case=%r turn=%d phase=target": "waiting_target",
}


class RunnerProgress(logging.Handler):
    def __init__(self):
        super().__init__(logging.INFO)
        self._latest = None

    def emit(self, record):
        if record.name != _logger.name or record.thread != self._thread:
            return
        phase = _MARKERS.get(record.msg) if isinstance(record.msg, str) else None
        if not phase or not isinstance(record.args, tuple) or len(record.args) != 2:
            return
        case_id, index = record.args
        if (isinstance(case_id, str) and (self._cases is None or case_id in self._cases) and
                type(index) is int and 1 <= index <= self._limit):
            self._latest = (self._run_id, case_id, index, phase, monotonic())

    @contextmanager
    def observe(self, plan):
        # The desk runs one plan at a time per worker. Several desks can coexist.
        global _listeners, _original_level
        self._thread = get_ident()
        # v2 IDs are assigned by Execute. annotate() also requires the persisted case in this run.
        self._cases = {c.id for c in plan.cases} if plan.schema_version == 1 else None
        self._run_id = plan.run_id
        self._limit = plan.config.limits.max_turns
        with _lock:
            if not _listeners and not _logger.isEnabledFor(logging.INFO):
                _original_level = _logger.level
                _logger.setLevel(logging.INFO)
            _listeners += 1
            _logger.addHandler(self)
        try:
            yield
        finally:
            with _lock:
                _logger.removeHandler(self)
                self._latest = None
                _listeners -= 1
                if not _listeners and _original_level is not None:
                    if _logger.level == logging.INFO:
                        _logger.setLevel(_original_level)
                    _original_level = None

    def annotate(self, view):
        marker = self._latest
        if not marker or view.get("execution", {}).get("status") != "running":
            return
        run_id, case_id, index, phase, started = marker
        if view["id"] != run_id:
            return
        for case in view.get("progress", []):
            if (case["id"] == case_id and case["phase"] == "running"
                    and case["turns"] + 1 == index):
                case["active"] = {"step": phase, "turn": index,
                                  "elapsed_seconds": max(0, int(monotonic() - started))}
                return
