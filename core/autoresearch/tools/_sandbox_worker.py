"""Child process only. Local audit checks are defense in depth, not an OS boundary."""

import os
import random
import sys
from pathlib import Path


def _resource_limits(memory: int):
    if os.name == "nt":
        import win32api
        import win32job

        job = win32job.CreateJobObject(None, "")
        kind = win32job.JobObjectExtendedLimitInformation
        info = win32job.QueryInformationJobObject(job, kind)
        info["BasicLimitInformation"]["LimitFlags"] = (
            win32job.JOB_OBJECT_LIMIT_JOB_MEMORY | win32job.JOB_OBJECT_LIMIT_ACTIVE_PROCESS
        )
        info["BasicLimitInformation"]["ActiveProcessLimit"] = 1
        info["JobMemoryLimit"] = memory
        win32job.SetInformationJobObject(job, kind, info)
        win32job.AssignProcessToJobObject(job, win32api.GetCurrentProcess())
        return job
    import resource

    if sys.platform != "darwin":
        resource.setrlimit(resource.RLIMIT_AS, (memory, memory))
    resource.setrlimit(resource.RLIMIT_FSIZE, (128 << 20, 128 << 20))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    return None


def _restrict(work: Path) -> None:
    # Keep host files out of reach of ordinary Python I/O. Native extensions can
    # bypass audit hooks. Use Docker for scripts from untrusted sources.
    libraries = [Path(sys.base_prefix) / "Lib", Path(sys.base_prefix) / "DLLs"]
    libraries += [
        Path(p)
        for p in sys.path
        if p and ("site-packages" in p or "dist-packages" in p or "/lib/python" in p)
    ]
    if getattr(sys, "frozen", False):
        libraries.append(Path(sys._MEIPASS))
    if os.getenv("AR_CONTAINER"):
        libraries.append(Path("/blackboard"))
    libraries = [p.resolve() for p in libraries]
    null = Path(os.devnull)

    def check(value, write=False):
        if isinstance(value, int):
            return
        path = Path(os.fsdecode(value)).resolve()
        if path == null or path.is_relative_to(work):
            return
        if not write and any(path.is_relative_to(prefix) for prefix in libraries):
            return
        raise PermissionError("sandbox: outside workspace")

    def audit(event, args):
        if event == "open":
            check(args[0], args[2] & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC))
        elif event in {"os.listdir", "os.scandir"}:
            check(args[0] or ".")
        elif event in {
            "os.mkdir",
            "os.rmdir",
            "os.remove",
            "os.chmod",
            "os.utime",
            "os.truncate",
            "os.chown",
            "os.chdir",
        }:
            check(args[0], True)
        elif event == "os.rename":
            check(args[0], True)
            check(args[1], True)
        elif event.startswith(
            (
                "socket.",
                "subprocess.",
                "os.spawn",
                "os.exec",
                "os.fork",
                "os.startfile",
                "winreg.Set",
                "winreg.Create",
                "winreg.Delete",
            )
        ) or event in {
            "os.system",
            "os.link",
            "os.symlink",
            "os.kill",
            "os.killpg",
            "os.posix_spawn",
            "os.add_dll_directory",
            "os.fchdir",
            "os.chroot",
            "os.setxattr",
        }:
            if event == "os.add_dll_directory":
                check(args[0])
                return
            raise PermissionError(f"sandbox: blocked {event}")

    sys.addaudithook(audit)


def run(memory_mb: int) -> None:
    # Keep the Windows job handle alive for the full duration of the script.
    _job = _resource_limits(memory_mb << 20)
    work = Path.cwd().resolve()
    _restrict(work)
    random.seed(0)
    source = Path("probe.py").read_bytes()
    namespace = {"__name__": "__main__", "__file__": "probe.py"}
    exec(compile(source, "probe.py", "exec"), namespace)  # noqa: S102 - isolated child only
    if pyplot := sys.modules.get("matplotlib.pyplot"):
        for number in pyplot.get_fignums():
            figure = pyplot.figure(number)
            if figure.stale or not any(Path("outputs").iterdir()):
                figure.savefig(f"outputs/figure-{number}.png")


if __name__ == "__main__":
    run(int(sys.argv[1]))
