"""Run a snapshot's own WARP scripts in a process of their own.

WARP's scripts put their directory on `sys.path` and cache SchemaViews in
module-level `lru_cache`s. Importing them into the tool's process would tie
the process to one snapshot: a second snapshot's `derive_propositions` would
be served from the first one's module cache. So they run here instead, in a
child process whose only addition to `sys.path` is that snapshot's
`scripts/` directory, with the snapshot root as its working directory.

The trade-off, and why this shape:

- One fresh process per call is the simplest isolation, but every call pays
  for importing linkml and compiling the schema (3-4 s each), and a paper's
  assembly runs a dozen scripts.
- A long-lived worker per snapshot (this module's default) pays that once:
  it imports a script the first time it is asked for and calls its `main()`
  with an argv, so the scripts' own caches work for us instead of against us.
  A crash or a hang only costs that worker; the client restarts it.
- `WorkerClient(snapshot, persistent=False)` gives the one-process-per-call
  mode, used when certainty matters more than time (tests of isolation).

Protocol: one JSON object per line. Request `{"script": "check_refs", "argv":
[...]}`; reply `{"ok": true, "exit": 0, "stdout": "...", "stderr": "..."}` or
`{"ok": false, "error": "..."}`. Run as `python warp_worker.py --serve ROOT`.
"""

from __future__ import annotations

import contextlib
import importlib
import io
import json
import os
import re
import subprocess
import sys
import threading
import traceback
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from typing import Any

WORKER_VERSION = "warp-worker/1"
SCRIPT_NAME = re.compile(r"[a-z_][a-z0-9_]*")
DEFAULT_TIMEOUT = 600


@dataclass
class ScriptResult:
    script: str
    argv: list[str]
    exit: int
    stdout: str
    stderr: str

    @property
    def ok(self) -> bool:
        return self.exit == 0

    def as_dict(self) -> dict[str, Any]:
        return {
            "script": self.script,
            "argv": self.argv,
            "exit": self.exit,
            "stdout": self.stdout,
            "stderr": self.stderr,
        }


class WorkerError(RuntimeError):
    pass


# --- the child side ------------------------------------------------------------


def _run_in_child(script: str, argv: list[str]) -> dict[str, Any]:
    if not SCRIPT_NAME.fullmatch(script):
        return {"ok": False, "error": f"not a script name: {script!r}"}
    out, err = io.StringIO(), io.StringIO()
    code = 0
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            module = importlib.import_module(script)
            if not hasattr(module, "main"):
                return {"ok": False, "error": f"{script} has no main()"}
            returned = module.main(list(argv))
            code = returned if isinstance(returned, int) else 0
        except SystemExit as exc:
            code = (
                exc.code
                if isinstance(exc.code, int)
                else (0 if exc.code is None else 1)
            )
            if exc.code not in (None, 0) and not isinstance(exc.code, int):
                print(exc.code, file=sys.stderr)
        except Exception:  # a script's own failure is a result, not a worker crash
            traceback.print_exc()
            code = 1
    return {
        "ok": True,
        "exit": code,
        "stdout": out.getvalue(),
        "stderr": err.getvalue(),
    }


def _task_in_child(task: str, args: dict[str, Any]) -> dict[str, Any]:
    """A function of warp_worker_tasks, run beside the snapshot's scripts.

    The narrow boundary for reading results that WARP's scripts only print
    (a statement's rendering): the task module imports the snapshot's own
    modules and returns plain JSON.
    """
    if not SCRIPT_NAME.fullmatch(task):
        return {"ok": False, "error": f"not a task name: {task!r}"}
    out, err = io.StringIO(), io.StringIO()
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            import warp_worker_tasks

            function = getattr(warp_worker_tasks, task, None)
            if function is None or task.startswith("_"):
                return {"ok": False, "error": f"no task {task!r}"}
            result = function(**args)
    except Exception:
        return {
            "ok": True,
            "exit": 1,
            "stdout": out.getvalue(),
            "stderr": err.getvalue() + traceback.format_exc(),
            "result": None,
        }
    return {
        "ok": True,
        "exit": 0,
        "stdout": out.getvalue(),
        "stderr": err.getvalue(),
        "result": result,
    }


def serve(root: Path) -> int:
    scripts = (root / "scripts").resolve()
    if not scripts.is_dir():
        print(json.dumps({"ok": False, "error": f"no scripts/ in {root}"}), flush=True)
        return 2
    os.chdir(root)
    sys.path.insert(0, str(scripts))
    print(
        json.dumps(
            {
                "ok": True,
                "ready": WORKER_VERSION,
                "root": str(root.resolve()),
                "python": sys.version.split()[0],
            }
        ),
        flush=True,
    )
    for line in sys.stdin:
        if not line.strip():
            continue
        try:
            request = json.loads(line)
            if "task" in request:
                reply = _task_in_child(str(request["task"]), request.get("args") or {})
            else:
                reply = _run_in_child(
                    str(request["script"]), [str(a) for a in request.get("argv") or []]
                )
        except Exception as exc:
            reply = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        sys.stdout.write(json.dumps(reply) + "\n")
        sys.stdout.flush()
    return 0


# --- the parent side -------------------------------------------------------------


def _child_env() -> dict[str, str]:
    env = dict(os.environ)
    # Imports must not add __pycache__ files to the hash-verified snapshot.
    env.update(PYTHONUTF8="1", PYTHONIOENCODING="utf-8", PYTHONDONTWRITEBYTECODE="1")
    env.pop("PYTHONPATH", None)  # nothing of the tool's own path leaks in
    return env


class WorkerClient:
    """Calls into one snapshot's scripts. Thread-safe; one request at a time."""

    def __init__(
        self,
        root: Path | str,
        persistent: bool = True,
        timeout: float = DEFAULT_TIMEOUT,
    ) -> None:
        self.root = Path(root).resolve()
        self.persistent = persistent
        self.timeout = timeout
        self._process: subprocess.Popen[str] | None = None
        self._lock = threading.Lock()

    # One persistent child per client; started lazily, restarted after a failure.
    def _start(self) -> subprocess.Popen[str]:
        process = subprocess.Popen(
            [sys.executable, str(Path(__file__).resolve()), "--serve", str(self.root)],
            cwd=str(self.root),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            env=_child_env(),
            bufsize=1,
        )
        ready = self._read(process)
        if not ready.get("ok"):
            process.kill()
            raise WorkerError(f"WARP worker did not start: {ready.get('error')}")
        return process

    def _read(self, process: subprocess.Popen[str]) -> dict[str, Any]:
        result: dict[str, Any] = {}

        def read() -> None:
            line = process.stdout.readline() if process.stdout else ""
            result["line"] = line

        reader = threading.Thread(target=read, daemon=True)
        reader.start()
        reader.join(self.timeout)
        if reader.is_alive():
            process.kill()
            raise WorkerError(f"WARP worker timed out after {self.timeout} s")
        line = result.get("line") or ""
        if not line:
            raise WorkerError("WARP worker exited unexpectedly")
        return json.loads(line)

    def run(self, script: str, argv: list[str | Path]) -> ScriptResult:
        arguments = [str(a) for a in argv]
        if not SCRIPT_NAME.fullmatch(script):
            raise WorkerError(f"not a script name: {script!r}")
        if not (self.root / "scripts" / f"{script}.py").is_file():
            raise WorkerError(f"the snapshot has no scripts/{script}.py")
        if not self.persistent:
            return self._run_once(script, arguments)
        with self._lock:
            for attempt in (1, 2):
                if self._process is None or self._process.poll() is not None:
                    self._process = self._start()
                try:
                    assert self._process.stdin is not None
                    self._process.stdin.write(
                        json.dumps({"script": script, "argv": arguments}) + "\n"
                    )
                    self._process.stdin.flush()
                    reply = self._read(self._process)
                    break
                except (OSError, WorkerError, json.JSONDecodeError):
                    self.close_locked()
                    if attempt == 2:
                        raise
        if not reply.get("ok"):
            raise WorkerError(reply.get("error") or "worker error")
        return ScriptResult(
            script, arguments, int(reply["exit"]), reply["stdout"], reply["stderr"]
        )

    def task(self, task: str, **args: Any) -> Any:
        """Call a warp_worker_tasks function in this snapshot's worker."""
        if not SCRIPT_NAME.fullmatch(task):
            raise WorkerError(f"not a task name: {task!r}")
        with self._lock:
            for attempt in (1, 2):
                if self._process is None or self._process.poll() is not None:
                    self._process = self._start()
                try:
                    assert self._process.stdin is not None
                    self._process.stdin.write(
                        json.dumps({"task": task, "args": args}, default=str) + "\n"
                    )
                    self._process.stdin.flush()
                    reply = self._read(self._process)
                    break
                except (OSError, WorkerError, json.JSONDecodeError):
                    self.close_locked()
                    if attempt == 2:
                        raise
        if not reply.get("ok"):
            raise WorkerError(reply.get("error") or "worker error")
        if reply.get("exit"):
            raise WorkerError(f"task {task} failed: {reply.get('stderr', '')[-800:]}")
        return reply.get("result")

    def _run_once(self, script: str, argv: list[str]) -> ScriptResult:
        completed = subprocess.run(
            [sys.executable, str(self.root / "scripts" / f"{script}.py"), *argv],
            cwd=str(self.root),
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=_child_env(),
            timeout=self.timeout,
            check=False,
        )
        return ScriptResult(
            script, argv, completed.returncode, completed.stdout, completed.stderr
        )

    def close_locked(self) -> None:
        if self._process is not None:
            with contextlib.suppress(Exception):
                self._process.kill()
                self._process.wait(timeout=10)
            self._process = None

    def close(self) -> None:
        with self._lock:
            self.close_locked()

    def __enter__(self) -> "WorkerClient":
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()


# At most this many persistent children at once, one per WARP release, least
# recently used closed first: projects pinned to different releases must not
# keep a process per release alive for ever. A closed client starts a new child
# if it is called again.
MAX_WORKERS = max(1, int(os.environ.get("WARP_MAX_WORKERS") or 2))

_WORKERS: OrderedDict[str, WorkerClient] = OrderedDict()
_WORKERS_LOCK = threading.Lock()


def worker_for(snapshot: Any) -> WorkerClient:
    """The shared persistent worker for a snapshot (a Snapshot or its root)."""
    # A Path has a `.root` of its own ("/"): only a Snapshot's is wanted.
    if not isinstance(snapshot, (str, os.PathLike)):
        snapshot = snapshot.root
    root = str(Path(snapshot).resolve())
    evicted = []
    with _WORKERS_LOCK:
        client = _WORKERS.pop(root, None) or WorkerClient(root)
        _WORKERS[root] = client
        while len(_WORKERS) > MAX_WORKERS:
            evicted.append(_WORKERS.popitem(last=False)[1])
    for old in evicted:
        # Off this thread: close() waits for a call in progress to finish.
        threading.Thread(target=old.close, daemon=True).start()
    return client


def close_all() -> None:
    with _WORKERS_LOCK:
        for client in _WORKERS.values():
            client.close()
        _WORKERS.clear()


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--serve":
        sys.exit(serve(Path(sys.argv[2])))
    print(__doc__)
    sys.exit(2)
