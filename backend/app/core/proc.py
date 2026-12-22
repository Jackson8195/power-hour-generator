"""Run a child process and never leave it behind.

``asyncio`` does not stop a subprocess when the task awaiting it is cancelled, so a cancelled
render used to leave ffmpeg encoding in the background. Everything long-running goes through
``run_process``, which kills the child before the cancellation continues.
"""

import asyncio
from typing import Optional


async def run_process(cmd: list[str], cwd: Optional[str] = None) -> tuple[int, bytes, bytes]:
    """``(returncode, stdout, stderr)``. Kills the process when the caller is cancelled."""
    kwargs = {"cwd": cwd} if cwd else {}
    proc = await asyncio.create_subprocess_exec(
        *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, **kwargs
    )
    try:
        stdout, stderr = await proc.communicate()
    except asyncio.CancelledError:
        try:
            proc.kill()
        except ProcessLookupError:
            pass
        await proc.wait()
        raise
    return proc.returncode, stdout, stderr
