"""Async wrapper over the `ax` and `kubectl ate` CLIs, following the AX demo dashboard's safe patterns.

Never runs commands that print a Task spec, an actor template or server logs (they contain tokens):
manifests are applied from a 0600 temp file that is deleted immediately and their output is discarded,
actor state comes from the actor list, and every log line is masked before it is returned.
"""

import asyncio
import contextlib
import json
import os
import tempfile
from pathlib import Path
from typing import Any

from app.ax.secrets import mask
from app.schemas import AXSettings


class AXError(Exception):
    pass


def no_room(text: str) -> bool:
    return any(s in text for s in ("ResourceExhausted", "no free workers", "no worker has room"))


def short(text: str) -> str:
    lines = [ln for ln in mask(text or "").strip().splitlines() if ln.strip()]
    return (lines[-1] if lines else "unknown error")[:300]


class AXClient:
    def __init__(self, s: AXSettings):
        self.s = s
        self.ax = [str(Path(s.ax_bin).expanduser()), "--context", s.context]
        self.ate = [str(Path(s.ate_bin).expanduser()), "--context", s.context]

    async def _run(self, cmd: list[str], timeout: float = 60) -> tuple[int, str, str]:
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, stdin=asyncio.subprocess.DEVNULL
            )
        except FileNotFoundError as e:
            raise AXError(f"{cmd[0]} not found; check the AX settings") from e
        try:
            out, err = await asyncio.wait_for(proc.communicate(), timeout)
        except TimeoutError:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
            await proc.wait()
            return 124, "", "timed out"
        return proc.returncode, out.decode(errors="replace"), err.decode(errors="replace")

    # ---------- task lifecycle ----------

    async def apply(self, manifest: dict[str, Any]) -> None:
        """`ax apply` from a 0600 temp file that is deleted right after; output is discarded (it can echo the spec)."""
        fd, path = tempfile.mkstemp(prefix="af-task-", suffix=".yaml")
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w") as f:
                json.dump(manifest, f)  # JSON is valid YAML
            rc, _, err = await self._run(self.ax + ["apply", "-f", path], timeout=90)
        finally:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(path)
        if rc:
            raise AXError(f"ax apply failed: {short(err)}")

    async def actor_exists(self, name: str) -> bool:
        rc, _, _ = await self._run(self.ate + ["get", "actors", name, "-a", self.s.atespace], timeout=20)
        return rc == 0

    async def attach_egress(self, name: str, policy: Path) -> None:
        rc, _, err = await self._run(self.ate + ["create", "egress-policy", name, "-a", self.s.atespace, "-f", str(policy)])
        if rc and "already exists" not in err:
            raise AXError(f"egress policy: {short(err)}")

    async def start(self, name: str) -> None:
        """AX creates tasks suspended; resume starts them. The client often drops the connection while the resume
        still goes through, so callers confirm by watching the actor state."""
        rc, _, err = await self._run(self.ax + ["resume", "task", name], timeout=90)
        if rc and no_room(err):
            raise AXError("no worker has room right now")

    async def actor_action(self, name: str, action: str) -> None:
        """pause | suspend | resume the sandbox (checkpoint to memory or storage, or bring it back)."""
        rc, _, err = await self._run(self.ate + [action, "actor", name, "-a", self.s.atespace], timeout=120)
        if rc:
            raise AXError(("no worker has room right now" if no_room(err) else short(err)))

    async def delete(self, name: str) -> None:
        await self._run(self.ax + ["delete", "task", name], timeout=90)
        if await self.actor_exists(name):
            await self._run(self.ate + ["delete", "actor", name, "-a", self.s.atespace], timeout=60)

    async def write_file(self, name: str, path: str, content: str) -> None:
        """Write a small file inside the sandbox through `ax ssh` (how review decisions are delivered)."""
        script = f"printf %s {_sh_quote(content)} > {_sh_quote(path)}"
        rc, _, err = await self._run(self.ax + ["ssh", name, "--", "sh", "-c", script], timeout=45)
        if rc:
            raise AXError(f"ax ssh: {short(err)}")

    # ---------- observation ----------

    async def actor(self, name: str) -> dict[str, Any] | None:
        """{"state": "RUNNING"|"SUSPENDED"|…, "pod", "node", "crash"} from the actor list (no spec, no secrets)."""
        rc, out, _ = await self._run(self.ate + ["get", "actors", "-a", self.s.atespace, "-o", "json"], timeout=30)
        if rc:
            return None
        try:
            actors = json.loads(out).get("actors") or []
        except ValueError:
            return None
        for rec in actors:
            if (rec.get("metadata") or {}).get("name") == name:
                st = rec.get("status") or {}
                wa = st.get("workerAssignment") or {}
                return {
                    "state": (st.get("state") or "").replace("ACTOR_STATE_", ""),
                    "pod": wa.get("workerPod"),
                    "node": wa.get("nodeName"),
                    "crash": mask((st.get("crash") or {}).get("message", ""))[:300] or None,
                }
        return None

    async def logs(self, name: str) -> list[str]:
        """All log lines of the sandbox so far, masked."""
        rc, out, _ = await self._run(self.ate + ["logs", "actors", name, "-a", self.s.atespace], timeout=30)
        return [mask(line) for line in out.splitlines()] if rc == 0 else []

    async def health(self) -> dict[str, Any]:
        """Whether the CLIs work and the cluster answers (for Settings)."""
        try:
            rc, out, err = await self._run(self.ate + ["get", "workers", "-o", "json"], timeout=20)
        except AXError as e:
            return {"ok": False, "error": str(e)}
        if rc:
            return {"ok": False, "error": short(err)}
        try:
            workers = json.loads(out).get("workers") or []
        except ValueError:
            workers = []
        return {"ok": True, "workers": len(workers)}


def _sh_quote(s: str) -> str:
    return "'" + s.replace("'", "'\"'\"'") + "'"
