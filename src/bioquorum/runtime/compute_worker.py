"""Bounded JSON transport to an operator-installed structure-prediction worker."""

import asyncio
import contextlib
import json
import os
from typing import Protocol

from bioquorum.core.compute import ComputeTarget
from bioquorum.core.hashing import canonical_json


class Endpoint(Protocol):
    async def request(self, action: str, job_id: str, fingerprint: str, payload: dict) -> dict: ...


class WorkerProcess:
    """Run a fixed command with no shell interpolation. A request contains no credentials."""

    def __init__(self, target: ComputeTarget):
        if target.backend == "cloud":
            raise ValueError("Live cloud submission requires a verified hard-cap provider")
        self.target = target

    async def request(self, action: str, job_id: str, fingerprint: str, payload: dict) -> dict:
        if self.target.backend == "local":
            command = ["bioquorum-compute-worker"]
        else:
            command = [
                "ssh",
                "-oBatchMode=yes",
                "-oStrictHostKeyChecking=yes",
                "-oClearAllForwardings=yes",
                "-oForwardAgent=no",
                "-oConnectTimeout=8",
                "--",
                self.target.instance,
                "bioquorum-compute-worker",
            ]
        data = canonical_json(
            dict(
                protocol=1,
                backend=self.target.backend,
                action=action,
                job_id=job_id,
                fingerprint=fingerprint,
                payload=payload,
            )
        )
        env = {k: os.environ[k] for k in ("PATH", "HOME", "SSH_AUTH_SOCK") if k in os.environ}
        process = await asyncio.create_subprocess_exec(
            *command,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            env=env,
            cwd="/",
        )
        assert process.stdin is not None and process.stdout is not None

        async def send():
            assert process.stdin is not None
            process.stdin.write(data)
            await process.stdin.drain()
            process.stdin.close()

        async def receive():
            assert process.stdout is not None
            raw = bytearray()
            while block := await process.stdout.read(65536):
                raw.extend(block)
                if len(raw) > 17 * 1024 * 1024:
                    raise ValueError("Worker response exceeds the transfer limit")
            return raw

        try:
            async with asyncio.timeout(40):
                async with asyncio.TaskGroup() as group:
                    group.create_task(send())
                    response = group.create_task(receive())
                if await process.wait():
                    raise OSError("Worker command unavailable")
                parsed = json.loads(response.result())
                if not isinstance(parsed, dict):
                    raise ValueError
                return parsed
        except (ValueError, ExceptionGroup):
            raise OSError("Invalid or incomplete worker response") from None
        finally:
            if process.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    process.kill()
                await process.wait()
