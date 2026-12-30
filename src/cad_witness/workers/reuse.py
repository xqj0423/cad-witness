"""Batch-scoped worker processes with one in-flight request per transport."""

from __future__ import annotations

import subprocess
import sys
import tempfile
from contextlib import AbstractContextManager
from pathlib import Path
from queue import Empty, Queue
from threading import Thread


class _WorkerChannel:
    def __init__(self, module: str, env: dict[str, str]) -> None:
        self.env = env
        self.command = [sys.executable, "-m", module, "--batch-worker"]
        self.directory = tempfile.TemporaryDirectory(prefix="cad-witness-worker-")
        self.stderr_path = Path(self.directory.name) / "stderr"
        self.stderr_offset = 0
        try:
            with self.stderr_path.open("wb") as stderr:
                self.process = subprocess.Popen(
                    self.command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=stderr, env=env,
                )
        except BaseException:
            self.directory.cleanup()
            raise

    def _stderr(self) -> bytes:
        # Use a different handle so reading does not move the child's write cursor.
        with self.stderr_path.open("rb") as diagnostics:
            diagnostics.seek(self.stderr_offset)
            data = diagnostics.read()
            self.stderr_offset = diagnostics.tell()
            return data

    def request(self, message: bytes, timeout: float) -> subprocess.CompletedProcess[bytes]:
        response: Queue[bytes] = Queue(maxsize=1)
        process = self.process

        def exchange() -> None:
            assert process.stdin is not None and process.stdout is not None
            try:
                process.stdin.write(message + b"\n")
                process.stdin.flush()
                response.put_nowait(process.stdout.readline())
            except (OSError, ValueError):
                response.put_nowait(b"")

        exchange_thread = Thread(target=exchange, name="cad-witness-worker-exchange", daemon=True)
        exchange_thread.start()
        try:
            output = response.get(timeout=timeout)
        except Empty as exc:
            process.kill()
            process.wait()
            exchange_thread.join()
            raise subprocess.TimeoutExpired(self.command, timeout, stderr=self._stderr()) from exc
        except BaseException:
            process.kill()
            process.wait()
            exchange_thread.join()
            raise

        if not output:
            # EOF can precede the OS exit notification. Bound that wait as well.
            try:
                returncode = process.wait(timeout=0.2)
            except subprocess.TimeoutExpired:
                process.kill()
                returncode = process.wait()
        else:
            returncode = 0
        return subprocess.CompletedProcess(self.command, returncode, output, self._stderr())

    def close(self) -> None:
        process = self.process
        assert process.stdin is not None and process.stdout is not None
        try:
            try:
                process.stdin.close()
            except OSError:
                pass
            try:
                process.wait(timeout=1)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        finally:
            process.stdout.close()
            self.directory.cleanup()


class BatchWorkers(AbstractContextManager):
    """Own one process per worker module for one batch, restarting failed channels between cases."""

    def __init__(self) -> None:
        self._channels: dict[str, _WorkerChannel] = {}

    def request(self, module: str, message: bytes, timeout: float, env: dict[str, str]) -> subprocess.CompletedProcess:
        channel = self._channels.get(module)
        if channel is None or channel.env != env or channel.process.poll() is not None:
            self.discard(module)
            channel = self._channels[module] = _WorkerChannel(module, env)
        try:
            result = channel.request(message, timeout)
        except (OSError, subprocess.TimeoutExpired):
            self.discard(module)
            raise
        if result.returncode != 0 or not result.stdout:
            self.discard(module)
        return result

    def discard(self, module: str) -> None:
        channel = self._channels.pop(module, None)
        if channel is not None:
            channel.close()

    def __exit__(self, exc_type, exc_value, traceback) -> None:
        for module in tuple(self._channels):
            self.discard(module)
