"""Execution boundary for generated tests, the examiner, and deployed product processes.

What is actually enforced
- The child environment is an allowlist. Harness credentials, Docker variables, and the rest of the parent environment are not copied.
- Product tests and the examiner run from a directory created for that run. A Python audit hook denies reads outside that directory, the interpreter, and the OS system directory; denies writes outside a tmp/state directory; denies subprocess; and denies socket connect. ``nul`` and ``/dev/null`` stay openable because CPython and pytest need them.
- On Windows the child is assigned to a Job Object before it is resumed: process-memory cap, active-process cap, CPU-rate cap, and kill-on-job-close. That assignment is an OS control. Tests in ``tests/test_execution_boundary.py`` exercise it. A virtual-environment ``python.exe`` is a redirector: it calls ``CreateProcess`` on the base interpreter and exits 101 with "Not enough quota" when the job allows only one process. The harness starts the base interpreter named by that environment's ``pyvenv.cfg`` and sets ``__PYVENV_LAUNCHER__`` so the child still uses the virtual environment. ``-I`` stays on the command. The active-process limit is not raised.
- On POSIX the child gets ``setrlimit`` for address space, CPU seconds, nproc, nofile, fsize, and core. Linux ``RLIMIT_NPROC`` counts every thread of the user, so the ceiling is the threads already owned by that user plus an allowance of at least 16. A flat ceiling of 16 makes a new child unable to create a thread once the harness is busy. CPU percent is a Windows job control; POSIX uses CPU seconds. If ``setrlimit`` fails while ``HARNESS_REQUIRE_OS_ISOLATION=1``, the child exits 121 before the payload starts.
- Wall-clock timeout kills the child. Test copies are deleted on success, failure, and timeout.
- ``HARNESS_REQUIRE_OS_ISOLATION=1`` refuses to start a child when the OS control cannot be applied.

What is not enforced
- No separate user, mount namespace, or network namespace. ``GUARANTEES`` says those are blocked. A passing test suite does not change that.
- The audit hook is not a filesystem jail. Code that leaves the interpreter (ctypes, an inherited file descriptor) is outside it.
- A separate process is not isolation.
- The deployed product is allowed to open sockets, because a live product has to call the world. Tests and the examiner are not.
- The Docker socket is not mounted by this module. The hook also rejects a path whose final component is ``docker.sock``. That is not a container boundary.
"""
import os
import shutil
import signal
import subprocess
import sys
import sysconfig
import tempfile
from dataclasses import dataclass
from pathlib import Path

# Locked by tests. Do not relabel a row as implemented unless the control exists and a test fails when it is removed.
GUARANTEES = {
    "separate_os_user": "blocked",
    "mount_namespace": "blocked",
    "network_namespace": "blocked",
    "credential_inheritance": "allowlist",
    "filesystem": "python-audit-hook",
    "os_resource_control": "windows-job-or-posix-rlimit",
}

_ENV_ALLOW = ("PATH", "SYSTEMROOT", "WINDIR", "PATHEXT", "COMSPEC", "LANG", "LC_ALL", "TZ")
_LIMITS_OK: bool | None = None

AUDIT_HOOK = r'''
def install_audit_hook():
    import os, sys
    from pathlib import Path
    def roots(name):
        out = []
        for part in os.environ.get(name, "").split(os.pathsep):
            if not part:
                continue
            try:
                out.append(Path(part).resolve())
            except OSError:
                continue
        return out
    read_roots, write_roots = roots("HARNESS_SANDBOX_READ"), roots("HARNESS_SANDBOX_WRITE")
    network = os.environ.get("HARNESS_SANDBOX_NETWORK", "0") == "1"
    subprocess_ok = os.environ.get("HARNESS_SANDBOX_SUBPROCESS", "0") == "1"
    write_flags = os.O_WRONLY | os.O_RDWR | os.O_APPEND | os.O_CREAT
    def device(path):
        # Slash-flip first so Windows and Linux device paths compare the same way.
        # "/dev/null" becomes "\\dev\\null". A file that merely ends in "null" is not a device.
        low = os.fsdecode(path).replace("/", "\\").lower()
        base = low.rsplit("\\", 1)[-1]
        if base in {"nul", "con", "aux", "prn"}:
            return True
        return low in {"\\dev\\null", "\\\\.\\nul"}
    def under(path, allowed):
        try:
            text = os.fsdecode(path)
        except (TypeError, ValueError):
            return False
        if not text or "\x00" in text:
            return False
        try:
            rp = Path(text)
            if not rp.is_absolute():
                rp = Path.cwd() / rp
            rp = rp.resolve()
        except OSError:
            return False
        return any(rp == root or root in rp.parents for root in allowed)
    def writing(mode, flags):
        if isinstance(mode, bytes):
            mode = mode.decode("ascii", "ignore")
        if isinstance(mode, str) and any(c in mode for c in "wax+"):
            return True
        return isinstance(flags, int) and bool(flags & write_flags)
    def hook(event, args):
        if event == "open":
            path = args[0] if args else None
            if isinstance(path, int) or path is None or device(path):
                return
            try:
                if Path(os.fsdecode(path)).name.lower() == "docker.sock":
                    raise PermissionError("docker socket")
            except PermissionError:
                raise
            except (TypeError, ValueError):
                raise PermissionError("unreadable path")
            mode = args[1] if len(args) > 1 else "r"
            flags = args[2] if len(args) > 2 else 0
            if writing(mode, flags):
                if not under(path, write_roots):
                    raise PermissionError(path)
            elif not (under(path, read_roots) or under(path, write_roots)):
                raise PermissionError(path)
        elif event == "os.mkdir":
            path = args[0] if args else None
            if not isinstance(path, int) and path is not None and not under(path, write_roots):
                raise PermissionError(path)
        elif event in ("os.remove", "os.unlink", "os.rmdir", "os.rename", "os.replace", "os.symlink", "os.link"):
            for arg in args:
                if isinstance(arg, (str, bytes, os.PathLike)) and not under(arg, write_roots):
                    raise PermissionError(event)
        elif event in ("subprocess.Popen", "os.system", "os.exec", "os.posix_spawn", "os.spawn") and not subprocess_ok:
            raise PermissionError(event)
        elif event in ("socket.connect", "socket.connect_ex", "socket.getaddrinfo") and not network:
            raise PermissionError(event)
    sys.addaudithook(hook)
'''

TEST_RUNNER = AUDIT_HOOK + r'''
import os, sys
sys.dont_write_bytecode = True
install_audit_hook()
import pytest
work = os.environ["HARNESS_SANDBOX_WORK"]
raise SystemExit(pytest.main([
    "-q", "-p", "no:cacheprovider", "-p", "no:logging",
    "--rootdir", work, "-c", os.path.join(work, "pytest.ini"),
    "--confcutdir", work, "--basetemp", os.path.join(work, "tmp"), work,
]))
'''


class IsolationUnavailable(RuntimeError):
    """OS resource control was required and this process could not apply it."""


@dataclass(frozen=True)
class Limits:
    memory_bytes: int = 1024 ** 3
    max_processes: int = 1
    cpu_percent: int = 50
    cpu_seconds: int = 60


@dataclass
class Completed:
    returncode: int
    stdout: str
    stderr: str
    limits: dict


@dataclass
class Spawned:
    popen: subprocess.Popen
    job: object | None
    limits: dict
    created: int | None

    def close_job(self):
        job, self.job = self.job, None
        if job is not None:
            job.close()


def has_tests(root: Path) -> bool:
    root = Path(root)
    return any(
        p.name.startswith("test_") and p.suffix == ".py" and ".git" not in p.parts and "__pycache__" not in p.parts
        for p in root.rglob("*.py")
    )


def python_read_roots() -> list[str]:
    """Interpreter and OS locations the child may read. The harness tree is not one of them."""
    roots = [p for p in (sys.prefix, sys.base_prefix, sys.exec_prefix, sys.base_exec_prefix, os.path.dirname(sys.executable)) if p]
    for key in ("stdlib", "platstdlib", "purelib", "platlib"):
        try:
            found = sysconfig.get_path(key)
        except (KeyError, ValueError):
            found = None
        if found:
            roots.append(found)
    base = sys.base_prefix or sys.prefix
    for extra in ("DLLs", "Lib", "lib"):
        cand = os.path.join(base, extra)
        if os.path.isdir(cand):
            roots.append(cand)
    windir = os.environ.get("WINDIR") or os.environ.get("SYSTEMROOT")
    if windir:
        roots.append(windir)
    out, seen = [], set()
    for root in roots:
        key = os.path.normcase(os.path.abspath(root))
        if key not in seen:
            seen.add(key)
            out.append(root)
    return out


def scrubbed_env(temp: Path | None = None) -> dict[str, str]:
    env = {k: os.environ[k] for k in _ENV_ALLOW if os.environ.get(k)}
    if temp is not None:
        text = str(temp)
        env["TEMP"] = env["TMP"] = env["TMPDIR"] = text
    else:
        for key in ("TEMP", "TMP", "TMPDIR"):
            if os.environ.get(key):
                env[key] = os.environ[key]
    return env


def child_env(*, read, write, network: bool, temp: Path, work: Path | None = None, state_dir: Path | None = None, subprocess_ok: bool = False) -> dict[str, str]:
    env = scrubbed_env(temp)
    env["HARNESS_SANDBOX_READ"] = os.pathsep.join(str(Path(p).resolve()) for p in read)
    env["HARNESS_SANDBOX_WRITE"] = os.pathsep.join(str(Path(p).resolve()) for p in write)
    env["HARNESS_SANDBOX_NETWORK"] = "1" if network else "0"
    env["HARNESS_SANDBOX_SUBPROCESS"] = "1" if subprocess_ok else "0"
    env["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
    if work is not None:
        env["HARNESS_SANDBOX_WORK"] = str(Path(work).resolve())
    if state_dir is not None:
        env["PRODUCT_STATE_DIR"] = str(Path(state_dir).resolve())
    return env


def os_limits_available() -> bool:
    """True when this process can ask the OS for a resource control. Assignment can still fail later."""
    global _LIMITS_OK
    if _LIMITS_OK is None:
        if os.name == "nt":
            _LIMITS_OK = _win_job_api_works()
        else:
            try:
                import resource
                resource.getrlimit(resource.RLIMIT_AS)
                _LIMITS_OK = True
            except (ImportError, OSError, ValueError):
                _LIMITS_OK = False
    return _LIMITS_OK


def require_os_limits():
    if os.environ.get("HARNESS_REQUIRE_OS_ISOLATION") == "1" and not os_limits_available():
        raise IsolationUnavailable("OS resource control is not available; refusing to run generated code")


def process_started_at(pid: int) -> int | None:
    if os.name == "nt":
        return _win_creation(pid)
    try:
        rest = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8").rsplit(")", 1)[1].split()
        return int(rest[19])
    except (OSError, IndexError, ValueError):
        return None


def terminate_pid(pid: int):
    if os.name == "nt" and _win_terminate(pid):
        return
    try:
        os.kill(pid, signal.SIGTERM)
    except OSError:
        pass


def _pyvenv_base(exe: str) -> str | None:
    """Base interpreter a Windows venv redirector would spawn, or None when ``exe`` is already that interpreter."""
    if os.name != "nt" or not exe or not os.path.isfile(exe):
        return None
    origin = os.path.abspath(exe)
    parent = os.path.dirname(origin)
    configs = (os.path.join(parent, "pyvenv.cfg"), os.path.join(os.path.dirname(parent), "pyvenv.cfg"))
    for cfg in configs:
        try:
            lines = Path(cfg).read_text(encoding="utf-8").splitlines()
        except OSError:
            continue
        values = {}
        for line in lines:
            if not line or line.lstrip().startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            values[key.strip().lower()] = value.strip().strip('"')
        candidates = []
        if values.get("executable"):
            candidates.append(values["executable"])
        if values.get("home"):
            candidates.append(os.path.join(values["home"], "python.exe"))
        for candidate in candidates:
            if not candidate or not os.path.isfile(candidate):
                continue
            target = os.path.abspath(candidate)
            if os.path.normcase(target) != os.path.normcase(origin):
                return target
    return None


def _launch_command(argv, env: dict) -> tuple[list, dict]:
    """Start the real interpreter. The venv redirector needs a second job slot before any product code runs."""
    argv = list(argv)
    env = dict(env)
    if argv:
        base = _pyvenv_base(str(argv[0]))
        if base:
            env["__PYVENV_LAUNCHER__"] = os.path.abspath(str(argv[0]))
            argv[0] = base
    return argv, env


def spawn(argv, *, cwd, env, stdin=None, stdout=None, stderr=None, limits: Limits | None = None, text=False) -> Spawned:
    """Start ``argv`` with scrubbed ``env``. On Windows the process is resumed only after the job assignment."""
    require_os_limits()
    limits = limits or Limits()
    argv, env = _launch_command(argv, env)
    job, report = _prepare_job(limits)
    popen = _popen(argv, cwd=cwd, env=env, stdin=stdin, stdout=stdout, stderr=stderr, text=text, suspended=job is not None, limits=limits)
    if job is not None:
        if not _assign_job(job, popen.pid):
            _kill_now(popen)
            job.close()
            if os.environ.get("HARNESS_REQUIRE_OS_ISOLATION") == "1":
                raise IsolationUnavailable("the OS refused to put the child in a job object")
            popen = _popen(argv, cwd=cwd, env=env, stdin=stdin, stdout=stdout, stderr=stderr, text=text, suspended=False, limits=limits)
            report = {**report, "kind": "unavailable", "assigned": False}
            job = None
        else:
            try:
                created = process_started_at(popen.pid)
                _resume(popen.pid)
            except Exception:
                _kill_now(popen)
                job.close()
                raise
            return Spawned(popen, job, {**report, "assigned": True}, created)
    return Spawned(popen, job, report, process_started_at(popen.pid))


def run_bounded(argv, *, cwd, env, input=None, timeout: float, limits: Limits | None = None) -> Completed:
    spawned = spawn(argv, cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, limits=limits, text=True)
    try:
        out, err = spawned.popen.communicate(input, timeout=timeout)
        code = spawned.popen.returncode
        return Completed(1 if code is None else code, out or "", err or "", spawned.limits)
    except subprocess.TimeoutExpired:
        _kill_now(spawned.popen)
        raise
    finally:
        spawned.close_job()


@dataclass
class BoundaryResult:
    ok: bool
    output: str
    workspace: str
    limits: dict


def run_product_tests(repo: Path, timeout: float, limits: Limits | None = None) -> BoundaryResult:
    """Run the product's own pytest files in a throw-away copy. The copy is removed before this returns."""
    repo = Path(repo)
    if not has_tests(repo):
        return BoundaryResult(False, "product shipped no tests", "", {"kind": "not-run"})
    parent = Path(tempfile.mkdtemp(prefix="harness-eval-"))
    work = parent / "work"
    limits = limits or Limits(max_processes=1, memory_bytes=1024 ** 3, cpu_percent=50)
    try:
        shutil.copytree(repo, work, ignore=shutil.ignore_patterns(".git", "__pycache__"))
        tmp, state = work / "tmp", work / "state"
        tmp.mkdir(exist_ok=True)
        state.mkdir(exist_ok=True)
        (work / "pytest.ini").write_text("[pytest]\naddopts =\n", encoding="utf-8")
        env = child_env(
            read=[work, *python_read_roots()], write=[tmp, state], network=False, temp=tmp, work=work, state_dir=state,
        )
        try:
            done = run_bounded(
                [sys.executable, "-I", "-c", TEST_RUNNER], cwd=str(work), env=env, timeout=timeout, limits=limits,
            )
        except subprocess.TimeoutExpired:
            return BoundaryResult(False, "product tests timed out", str(work), {"kind": "timeout"})
        tail = (done.stdout + done.stderr)[-4000:]
        return BoundaryResult(done.returncode == 0, tail, str(work), done.limits)
    finally:
        shutil.rmtree(parent, ignore_errors=True)


# ---- OS resource control ----

def _required() -> bool:
    return os.environ.get("HARNESS_REQUIRE_OS_ISOLATION") == "1"


def _prepare_job(limits: Limits):
    if os.name == "nt":
        job = _WinJob.try_create(limits)
        if job is None:
            if _required():
                raise IsolationUnavailable("OS resource control is not available; refusing to run generated code")
            return None, {"kind": "unavailable", "assigned": False, "cpu_rate_applied": False}
        return job, {"kind": "windows-job", "assigned": False, "cpu_rate_applied": job.cpu_rate_applied,
                     "memory_bytes": limits.memory_bytes, "max_processes": limits.max_processes, "cpu_percent": limits.cpu_percent}
    if not os_limits_available():
        if _required():
            raise IsolationUnavailable("OS resource control is not available; refusing to run generated code")
        return None, {"kind": "unavailable", "assigned": False, "cpu_rate_applied": False}
    return None, {"kind": "posix-rlimit", "assigned": True, "cpu_rate_applied": False,
                  "memory_bytes": limits.memory_bytes, "max_processes": max(limits.max_processes, 16), "cpu_seconds": limits.cpu_seconds}


def _popen(argv, *, cwd, env, stdin, stdout, stderr, text, suspended, limits: Limits):
    kw = {"args": argv, "cwd": cwd, "env": env, "stdin": stdin, "stdout": stdout, "stderr": stderr, "text": text}
    if os.name == "nt":
        flags = 0x00000200  # CREATE_NEW_PROCESS_GROUP
        if suspended:
            flags |= 0x00000004  # CREATE_SUSPENDED
        kw["creationflags"] = flags
    else:
        kw["start_new_session"] = True
        kw["preexec_fn"] = _posix_preexec(limits, _required())
    return subprocess.Popen(**kw)


def _uid_thread_count() -> int:
    """Threads already owned by this user. Linux ``RLIMIT_NPROC`` counts these, not just one process."""
    if os.name == "nt" or not hasattr(os, "getuid"):
        return 1
    uid = os.getuid()
    total = 0
    try:
        names = os.listdir("/proc")
    except OSError:
        return 1
    for name in names:
        if not name.isdigit():
            continue
        try:
            with open(f"/proc/{name}/status", encoding="utf-8", errors="replace") as fh:
                text = fh.read()
        except OSError:
            continue
        owner = threads = None
        for line in text.splitlines():
            if line.startswith("Uid:"):
                owner = int(line.split()[1])
            elif line.startswith("Threads:"):
                threads = int(line.split()[1])
        if owner == uid and threads:
            total += threads
    return max(total, 1)


def _posix_preexec(limits: Limits, required: bool):
    # Count in the parent. The ceiling is that count plus the allowance, so a busy harness does not
    # leave the child below the number of threads the user already has. The allowance is still a cap.
    allowance = max(limits.max_processes, 16)
    ceiling = _uid_thread_count() + allowance

    def apply():
        import resource
        cpu = max(1, limits.cpu_seconds)
        try:
            _soft, hard = resource.getrlimit(resource.RLIMIT_NPROC)
            nproc = ceiling if hard == resource.RLIM_INFINITY else min(ceiling, hard)
            nproc = max(1, nproc)
            resource.setrlimit(resource.RLIMIT_AS, (limits.memory_bytes, limits.memory_bytes))
            resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu + 1))
            resource.setrlimit(resource.RLIMIT_NPROC, (nproc, nproc))
            resource.setrlimit(resource.RLIMIT_NOFILE, (128, 128))
            resource.setrlimit(resource.RLIMIT_FSIZE, (32 * 1024 * 1024, 32 * 1024 * 1024))
            resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        except (OSError, ValueError, AttributeError):
            if required:
                os._exit(121)
    return apply


def _kill_now(popen: subprocess.Popen):
    if popen.poll() is None:
        popen.kill()
        try:
            popen.wait(5)
        except subprocess.TimeoutExpired:
            pass


_WIN = None


def _win_kernel():
    """Bind kernel32 once. Rebinding argtypes while another thread is in a call is unsafe."""
    global _WIN
    if _WIN is not None:
        return _WIN
    import ctypes
    from ctypes import wintypes
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
    k.CreateJobObjectW.restype = wintypes.HANDLE
    k.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD]
    k.SetInformationJobObject.restype = wintypes.BOOL
    k.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    k.AssignProcessToJobObject.restype = wintypes.BOOL
    k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k.OpenProcess.restype = wintypes.HANDLE
    k.OpenThread.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k.OpenThread.restype = wintypes.HANDLE
    k.ResumeThread.argtypes = [wintypes.HANDLE]
    k.ResumeThread.restype = wintypes.DWORD
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    k.CloseHandle.restype = wintypes.BOOL
    k.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    k.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    k.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    k.TerminateProcess.restype = wintypes.BOOL
    extended, cpu, filetime, thread = _job_structs()
    k.Thread32First.argtypes = [wintypes.HANDLE, ctypes.POINTER(thread)]
    k.Thread32First.restype = wintypes.BOOL
    k.Thread32Next.argtypes = [wintypes.HANDLE, ctypes.POINTER(thread)]
    k.Thread32Next.restype = wintypes.BOOL
    k.GetProcessTimes.argtypes = [wintypes.HANDLE, ctypes.POINTER(filetime), ctypes.POINTER(filetime), ctypes.POINTER(filetime), ctypes.POINTER(filetime)]
    k.GetProcessTimes.restype = wintypes.BOOL
    _WIN = (k, ctypes, wintypes, thread, filetime)
    return _WIN


def _job_structs():
    import ctypes
    from ctypes import wintypes

    class IO_COUNTERS(ctypes.Structure):
        _fields_ = [(n, ctypes.c_ulonglong) for n in (
            "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
            "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]

    class BASIC(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_longlong), ("PerJobUserTimeLimit", ctypes.c_longlong),
            ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD), ("SchedulingClass", wintypes.DWORD),
        ]

    class EXTENDED(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", BASIC), ("IoInfo", IO_COUNTERS),
            ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    class CPU(ctypes.Structure):
        _fields_ = [("ControlFlags", wintypes.DWORD), ("CpuRate", wintypes.DWORD)]

    class FILETIME(ctypes.Structure):
        _fields_ = [("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD)]

    class THREADENTRY32(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ThreadID", wintypes.DWORD),
            ("th32OwnerProcessID", wintypes.DWORD), ("tpBasePri", ctypes.c_long), ("tpDeltaPri", ctypes.c_long),
            ("dwFlags", wintypes.DWORD),
        ]

    return EXTENDED, CPU, FILETIME, THREADENTRY32


class _WinJob:
    def __init__(self, handle, cpu_rate_applied: bool):
        self.handle = handle
        self.cpu_rate_applied = cpu_rate_applied

    def close(self):
        handle, self.handle = self.handle, None
        if handle:
            k, _, _, _, _ = _win_kernel()
            k.CloseHandle(handle)

    @classmethod
    def try_create(cls, limits: Limits):
        if os.name != "nt":
            return None
        k, ctypes, _, _, _ = _win_kernel()
        extended, cpu_t, _, _ = _job_structs()
        handle = k.CreateJobObjectW(None, None)
        if not handle:
            return None
        info = extended()
        info.BasicLimitInformation.LimitFlags = 0x00000008 | 0x00002000 | 0x00000100  # active process, kill on close, process memory
        info.BasicLimitInformation.ActiveProcessLimit = max(1, limits.max_processes)
        info.ProcessMemoryLimit = max(32 * 1024 * 1024, limits.memory_bytes)
        if not k.SetInformationJobObject(handle, 9, ctypes.byref(info), ctypes.sizeof(info)):
            k.CloseHandle(handle)
            return None
        percent = min(100, max(1, limits.cpu_percent))
        cpu = cpu_t(0x1 | 0x4, percent * 100)  # ENABLE | HARD_CAP, rate is percent * 100
        cpu_ok = bool(k.SetInformationJobObject(handle, 15, ctypes.byref(cpu), ctypes.sizeof(cpu)))
        return cls(handle, cpu_ok)


def _win_job_api_works() -> bool:
    job = _WinJob.try_create(Limits())
    if job is None:
        return False
    job.close()
    return True


def _assign_job(job: _WinJob, pid: int) -> bool:
    k, _, _, _, _ = _win_kernel()
    # PROCESS_SET_QUOTA | PROCESS_TERMINATE | PROCESS_QUERY_LIMITED_INFORMATION
    handle = k.OpenProcess(0x0100 | 0x0001 | 0x1000, False, pid)
    if not handle:
        return False
    ok = bool(k.AssignProcessToJobObject(job.handle, handle))
    k.CloseHandle(handle)
    return ok


def _resume(pid: int):
    k, ctypes, wintypes, thread_t, _ = _win_kernel()
    snap = k.CreateToolhelp32Snapshot(0x00000004, 0)
    invalid = ctypes.c_void_p(-1).value
    if not snap or snap == invalid:
        raise OSError("could not list threads to resume the child")
    entry = thread_t()
    entry.dwSize = ctypes.sizeof(thread_t)
    found = None
    ok = k.Thread32First(snap, ctypes.byref(entry))
    while ok:
        if entry.th32OwnerProcessID == pid:
            found = entry.th32ThreadID
            break
        ok = k.Thread32Next(snap, ctypes.byref(entry))
    k.CloseHandle(snap)
    if not found:
        raise OSError("child has no thread to resume")
    thread = k.OpenThread(0x0002, False, found)  # THREAD_SUSPEND_RESUME
    if not thread:
        raise OSError("could not open the child thread")
    resumed = k.ResumeThread(thread)
    k.CloseHandle(thread)
    if resumed == 0xFFFFFFFF:
        raise OSError("could not resume the child")


def _win_creation(pid: int) -> int | None:
    k, ctypes, _, _, filetime = _win_kernel()
    handle = k.OpenProcess(0x1000, False, pid)
    if not handle:
        return None
    created, exited, kernel, user = filetime(), filetime(), filetime(), filetime()
    ok = k.GetProcessTimes(handle, ctypes.byref(created), ctypes.byref(exited), ctypes.byref(kernel), ctypes.byref(user))
    k.CloseHandle(handle)
    if not ok:
        return None
    return (created.dwHighDateTime << 32) | created.dwLowDateTime


def _win_terminate(pid: int) -> bool:
    k, _, _, _, _ = _win_kernel()
    handle = k.OpenProcess(0x0001, False, pid)
    if not handle:
        return False
    ok = bool(k.TerminateProcess(handle, 1))
    k.CloseHandle(handle)
    return ok
