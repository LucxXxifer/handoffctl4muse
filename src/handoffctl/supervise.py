"""Supervise a trusted, fixed local fixture; this is not an execution sandbox."""

from collections.abc import Callable
from datetime import datetime, timezone
import os
from pathlib import Path
import signal
import subprocess
import tempfile
import time


MAX_PROMPT_BYTES = 1024 * 1024
MAX_SECONDS = 3600
PROCESS_INSPECTION_TIMEOUT = 0.25
GROUP_STOP_TIMEOUT = 3.0
POLL_INTERVAL = 0.05


class SupervisorError(RuntimeError):
    pass


class _LeaderLost(SupervisorError):
    """The original direct child can no longer anchor its process group."""


class _LeaderStatusUnknown(SupervisorError):
    """The identifiable group leader has a temporarily unknown process state."""


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def _pause_for_unknown_retry(stop_by: float) -> bool:
    remaining = stop_by - time.monotonic()
    if remaining <= 0:
        return False
    time.sleep(min(POLL_INTERVAL, remaining))
    return time.monotonic() < stop_by


def _group_status(process: subprocess.Popen, *, stop_by: float | None = None) -> tuple[bool, bool]:
    """Return liveness of the leader and of any helpers without reaping the leader."""
    if process.returncode is not None:
        raise _LeaderLost("worker group leader was already reaped")
    budget = PROCESS_INSPECTION_TIMEOUT
    if stop_by is not None:
        budget = min(budget, stop_by - time.monotonic())
        if budget <= 0:
            raise SupervisorError("worker group cleanup could not be verified in time")
    try:
        result = subprocess.run(
            ["/bin/ps", "-e", "-o", "pid=,ppid=,pgid=,stat="],
            capture_output=True, encoding="ascii", check=False, env={"LC_ALL": "C"}, timeout=budget,
        )
    except (OSError, subprocess.TimeoutExpired, UnicodeError):
        raise SupervisorError("could not inspect worker process group") from None
    if result.returncode != 0 or result.stderr or not result.stdout.endswith("\n"):
        raise SupervisorError("incomplete worker process group snapshot")
    rows = {}
    for line in result.stdout.splitlines():
        fields = line.split()
        if (len(fields) != 4 or not all(field.isdecimal() for field in fields[:3])
                or fields[3][0] not in "DISRTUWXZtKPx?"):
            raise SupervisorError("could not parse worker process group status")
        try:
            pid, parent, group = map(int, fields[:3])
        except ValueError:
            raise SupervisorError("could not parse worker process group status") from None
        if pid in rows:
            raise SupervisorError("duplicate PID in worker process group snapshot")
        rows[pid] = (parent, group, fields[3][0])

    parent = os.getpid()
    if parent not in rows:
        raise SupervisorError("incomplete worker process group snapshot")
    leader = rows.get(process.pid)
    if process.returncode is not None or leader is None or leader[:2] != (parent, process.pid):
        raise _LeaderLost("could not identify the original worker group leader")
    helper_states = [state for pid, (_, group, state) in rows.items()
                     if group == process.pid and pid != process.pid]
    if "?" in helper_states:
        raise SupervisorError("unknown status within the worker process group")
    if leader[2] == "?":
        if any(state != "Z" for state in helper_states):
            raise SupervisorError("unknown status within the worker process group")
        raise _LeaderStatusUnknown("worker group leader status is unknown")
    if stop_by is not None and time.monotonic() >= stop_by:
        raise SupervisorError("worker group cleanup could not be verified in time")
    return leader[2] != "Z", any(state != "Z" for state in helper_states)


def _reap_leader(process: subprocess.Popen) -> bool:
    """Record only a status actually returned for this direct child."""
    if process.returncode is not None:
        raise _LeaderLost("worker group leader was already reaped")
    try:
        pid, status = os.waitpid(process.pid, os.WNOHANG)
    except ChildProcessError:
        raise _LeaderLost("worker group leader is no longer our child") from None
    except OSError:
        raise SupervisorError("could not collect worker process status") from None
    if pid == 0:
        return False
    if pid != process.pid:
        raise SupervisorError("unexpected worker process status")
    try:
        process.returncode = os.waitstatus_to_exitcode(status)
    except ValueError:
        raise SupervisorError("worker process status was not terminal") from None
    return True


def _stop_group(process: subprocess.Popen, *, saw_live_helper: bool = False) -> None:
    """Verify custody, signal once and verify group quiescence before reaping.

    If verification fails, release a terminated child if possible and propagate the error.
    A failed signal requires quiescent snapshots around the attempt and no prior live helper.
    """
    deadline = time.monotonic() + GROUP_STOP_TIMEOUT
    unknown_retry_used = False

    def group_status() -> tuple[bool, bool]:
        nonlocal unknown_retry_used
        try:
            return _group_status(process, stop_by=deadline)
        except _LeaderStatusUnknown:
            if unknown_retry_used or not _pause_for_unknown_retry(deadline):
                raise
            unknown_retry_used = True
            return _group_status(process, stop_by=deadline)

    try:
        leader_live, helper_live = group_status()
        signalled = True
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            if leader_live or helper_live or saw_live_helper:
                raise SupervisorError("group signal failed with evidence of a live worker or helper") from None
            signalled = False
        except OSError:
            raise SupervisorError("could not signal worker process group") from None
        while any(group_status()):
            if not signalled:
                raise SupervisorError("worker group still live after unsuccessful group signal")
            time.sleep(max(0.0, min(deadline - time.monotonic(), POLL_INTERVAL)))
    except _LeaderLost:
        raise
    except SupervisorError:
        try:
            _reap_leader(process)
        except SupervisorError:
            pass
        raise
    if not _reap_leader(process):
        raise SupervisorError("worker group leader did not provide an exit status")


def supervise(
    argv: list[str], *, cwd: Path, prompt: bytes, observe_after: float, timeout: float,
    on_observation: Callable[[dict], None] | None = None,
) -> dict:
    """Run the fixed worker once in a caller-owned absolute working directory.

    The receiver, not this function, writes its small receipt into a fresh cwd.
    The CLI exclusively owns waiting for the child in its private process group.
    The optional synchronous observer must return promptly. A missed observation
    is never reconstructed from elapsed time. The deadline includes process
    startup and refers to parent-observed exit, with a separate cleanup budget.
    """
    if os.name != "posix":
        raise NotImplementedError("local supervision requires POSIX process groups")
    if not isinstance(argv, list) or not 1 <= len(argv) <= 32:
        raise ValueError("expected a short list of worker arguments")
    argv = argv.copy()
    if (any(not isinstance(arg, str) or "\x00" in arg for arg in argv)
            or sum(map(len, argv)) > 32 * 1024 or not os.path.isabs(argv[0])):
        raise ValueError("invalid worker arguments or non-absolute executable")
    if not isinstance(prompt, bytes) or len(prompt) > MAX_PROMPT_BYTES:
        raise ValueError("expected bounded binary input")
    for value in (observe_after, timeout):
        if type(value) not in (float, int) or not 0 <= value <= MAX_SECONDS:
            raise ValueError("invalid time budget")
    if timeout == 0:
        raise ValueError("timeout must be positive")
    if on_observation is not None and not callable(on_observation):
        raise ValueError("invalid observation callback")
    cwd = Path(cwd)
    if not cwd.is_absolute() or not cwd.is_dir():
        raise ValueError("expected an existing absolute working directory")
    if signal.getsignal(signal.SIGCHLD) == signal.SIG_IGN:
        raise SupervisorError("worker supervision requires waitable children")

    with tempfile.TemporaryFile(dir=cwd) as source:
        source.write(prompt)
        source.seek(0)
        start = time.monotonic()
        started_at = _utc_now()
        deadline = start + timeout
        checkpoint = start + observe_after
        observation = None
        reason = "EXITED"
        unknown_retry_used = False
        process = subprocess.Popen(
            argv, cwd=cwd, stdin=source, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            env={"HOME": str(cwd), "TMPDIR": str(cwd), "LC_ALL": "C"},
            close_fds=True, start_new_session=True, umask=0o077,
        )
        leader_owned = True
        saw_live_helper = False
        try:
            while True:
                sampled_at = _utc_now()
                sampled = time.monotonic()
                try:
                    leader_live, helper_live = _group_status(process)
                except _LeaderStatusUnknown:
                    if unknown_retry_used or not _pause_for_unknown_retry(deadline):
                        if time.monotonic() >= deadline:
                            raise SupervisorError("worker exit was not observed before the deadline") from None
                        raise
                    unknown_retry_used = True
                    continue
                saw_live_helper = saw_live_helper or helper_live
                inspected = time.monotonic()
                if not leader_live:
                    if inspected >= deadline:
                        raise SupervisorError("worker exit was not observed before the deadline")
                    break
                if inspected >= deadline:
                    if sampled < deadline:
                        continue
                    reason = "DEADLINE"
                    break
                if observation is None and sampled >= checkpoint:
                    observation = {"state": "RUNNING_AT_OBSERVATION", "observed_at": sampled_at,
                                   "elapsed_seconds": sampled - start}
                    if on_observation is not None:
                        on_observation(observation.copy())
                    continue
                next_check = deadline if observation is not None else min(checkpoint, deadline)
                time.sleep(max(0.0, min(next_check - time.monotonic(), POLL_INTERVAL)))
        except _LeaderLost:
            leader_owned = False
            raise
        finally:
            if leader_owned:
                _stop_group(process, saw_live_helper=saw_live_helper)

    child_code = process.returncode
    return {
        "exit_code": 124 if reason == "DEADLINE" else (
            child_code if child_code >= 0 else 128 - child_code
        ),
        "child_returncode": child_code, "reason": reason,
        "started_at": started_at, "finished_at": _utc_now(),
        "elapsed_seconds": time.monotonic() - start, "observation": observation,
    }
