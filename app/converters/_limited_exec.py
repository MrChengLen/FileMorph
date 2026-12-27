# SPDX-License-Identifier: AGPL-3.0-or-later
"""Start a program with memory, CPU time and file size limits (Linux).

``python -I -S _limited_exec.py <memory-bytes> <cpu-seconds> <file-bytes> <program> [<arg> ...]``

caps its own address space, CPU time and the size of each file it writes, as
hard limits it can't raise again, turns off its core dump, keeps itself from
gaining privileges through setuid programs, ends when the process that started
it ends and makes itself the first process the kernel stops when the host runs
short of memory. Then it replaces itself with ``program`` (``os.execv``),
which keeps all of that. ``run_ffmpeg`` in ``app/converters/_ffmpeg.py``
starts ffmpeg this way, ``rerender_to_pdfa`` in ``_ghostscript.py``
Ghostscript.

``--watch <folder> <bytes> <files>`` in front of the limits caps what the
program keeps in ``folder``, all files together and their number, which no
resource limit does. The program then runs as a child of this process,
which looks into the folder 20 times a second. Past a cap it stops the program
and exits with ``FOLDER_FULL``, otherwise it ends the way the program does.
The app can't watch from a thread of its own: while a conversion computes in
another one, a look at thousands of files takes seconds.

Unlike the Python children (``limit_resources`` in ``_isolated.py``), the
program may start threads: ffmpeg decodes and encodes with several. Only the
standard library is imported, so the program starts without the app being
loaded first.
"""

from __future__ import annotations

import os
import signal
import sys

# The environment variable in which the parent names its PID.
PARENT_PID_ENV = "FILEMORPH_PARENT_PID"

# The exit status past a cap of ``--watch`` (EDQUOT's number). Ghostscript's
# own are 0, 1 and 255.
FOLDER_FULL = 122
_LOOK_EVERY_SECONDS = 0.05


def limit(memory_bytes: int, cpu_seconds: int, file_bytes: int) -> None:
    """Apply the limits above to this process; the program it executes next
    keeps them."""
    import resource

    for rlimit, value in (
        (resource.RLIMIT_AS, memory_bytes),
        (resource.RLIMIT_CPU, cpu_seconds),
        (resource.RLIMIT_FSIZE, file_bytes),
        # A dump would copy the file's data to disk. Unlike limit_resources,
        # no PR_SET_DUMPABLE: execve resets it, so this limit is what carries.
        (resource.RLIMIT_CORE, 0),
    ):
        hard = resource.getrlimit(rlimit)[1]
        cap = value if hard == resource.RLIM_INFINITY else min(hard, value)
        # Soft and hard limit alike: raising the hard one takes privileges.
        resource.setrlimit(rlimit, (cap, cap))
    try:
        with open("/proc/self/oom_score_adj", "w", encoding="utf-8") as f:
            f.write("1000")
    except OSError:
        pass
    _prctl(38, 1)  # PR_SET_NO_NEW_PRIVS
    _end_with_parent()
    # Python ignores SIGPIPE and SIGXFSZ, and a signal ignored here stays
    # ignored in the program. With the default action, a write past the file
    # size limit ends the program.
    signal.signal(signal.SIGPIPE, signal.SIG_DFL)
    signal.signal(signal.SIGXFSZ, signal.SIG_DFL)


def _prctl(option: int, value: int) -> None:
    """A setting the kernel refuses ends this process rather than letting the
    program run without it."""
    import ctypes

    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(option, value, 0, 0, 0) != 0:
        raise OSError(ctypes.get_errno(), f"prctl {option} failed")


def _end_with_parent() -> None:
    """Have the kernel end this process when the one that started it ends."""
    _prctl(1, signal.SIGKILL)  # PR_SET_PDEATHSIG
    # The signal comes when the parent's thread that started this process
    # ends; run_ffmpeg, rerender_to_pdfa and watch wait for it in that thread.
    # If the parent ended before the prctl above, this process has another one
    # now.
    parent = os.environ.get(PARENT_PID_ENV)
    if parent is not None and parent != str(os.getppid()):
        os._exit(1)


def watch(folder: str, max_bytes: int, max_files: int) -> None:
    """Return in a new child process, which goes on to the program. This one
    never returns: it watches ``folder`` and ends with or after the child."""
    os.environ[PARENT_PID_ENV] = str(os.getpid())
    # Inherited as ignored, it would have the kernel drop the child's status.
    signal.signal(signal.SIGCHLD, signal.SIG_DFL)
    # Blocked, the signal that the child ended waits for sigtimedwait.
    signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGCHLD})
    child = os.fork()
    if child == 0:
        signal.pthread_sigmask(signal.SIG_UNBLOCK, {signal.SIGCHLD})
        _end_with_parent()  # a fork doesn't inherit that setting
        return
    while not _past_a_cap(folder, max_bytes, max_files):
        signal.sigtimedwait({signal.SIGCHLD}, _LOOK_EVERY_SECONDS)
        ended, status = os.waitpid(child, os.WNOHANG)
        if ended:
            code = os.waitstatus_to_exitcode(status)
            if code < 0:
                os.kill(os.getpid(), -code)  # the signal that ended the child
            sys.exit(code)
    os.kill(child, signal.SIGKILL)
    os.waitpid(child, 0)
    sys.exit(FOLDER_FULL)


def _past_a_cap(folder: str, max_bytes: int, max_files: int) -> bool:
    """True if ``folder`` holds more files, or more bytes in them, than allowed."""
    total = 0
    with os.scandir(folder) as files:
        for count, file in enumerate(files, start=1):
            try:
                total += file.stat(follow_symlinks=False).st_size
            except FileNotFoundError:  # deleted since the folder was listed
                continue
            if total > max_bytes or count > max_files:
                return True
    return False


if __name__ == "__main__":
    args = sys.argv[1:]
    watched = args[0] == "--watch"
    if watched:
        _, folder, max_bytes, max_files, *args = args
    memory, cpu, file_bytes, program, *args = args
    limit(int(memory), int(cpu), int(file_bytes))
    if watched:
        watch(folder, int(max_bytes), int(max_files))
    os.execv(program, [program, *args])
