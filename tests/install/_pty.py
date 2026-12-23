"""A command in the container under a pseudo-terminal, read as a person would see it."""

from __future__ import annotations

import re
import time

import pexpect

# CSI and OSC sequences, and any other two-byte escape: colour, cursor and title codes.
_ANSI = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[@-Z\\-_])")
# An escape sequence cut off at the end of what has arrived so far.
_PARTIAL = re.compile(r"\x1b(?:\[[0-?]*[ -/]*|\][^\x07\x1b]*)?$")


def strip_ansi(raw: str) -> str:
    """``raw`` without escape sequences or bells, with ``\\r\\n`` read as ``\\n``.

    A lone ``\\r`` is deleted, so text a program overwrote in place reads concatenated.
    """
    text = _PARTIAL.sub("", _ANSI.sub("", raw))
    return text.replace("\x07", "").replace("\r\n", "\n").replace("\r", "")


class PtySession:
    """One ``docker exec -it`` under ``pexpect``; output is read up to a cursor."""

    def __init__(self, child: pexpect.spawn, timeout: float) -> None:
        self._child = child
        self._timeout = timeout
        self._raw = ""
        self._cursor = 0
        self._status: int | None = None

    @property
    def transcript(self) -> str:
        """Everything the command has printed so far, ANSI-stripped."""
        return strip_ansi(self._raw)

    def _read(self, timeout: float) -> bool:
        """Read what is available within ``timeout``; False at end of output."""
        try:
            self._raw += self._child.read_nonblocking(65536, timeout=timeout)
        except pexpect.TIMEOUT:
            pass
        except pexpect.EOF:
            return False
        return True

    def expect_text(self, text: str, timeout: float | None = None) -> str:
        """Wait for ``text`` after the cursor, move the cursor past it, return what came before."""
        deadline = time.monotonic() + (self._timeout if timeout is None else timeout)
        running = True
        while True:
            shown = self.transcript
            found = shown.find(text, self._cursor)
            if found >= 0:
                before = shown[self._cursor : found]
                self._cursor = found + len(text)
                return before
            left = deadline - time.monotonic()
            if not running or left <= 0:
                why = "the command ended" if not running else f"no {text!r} within the timeout"
                raise AssertionError(f"{why}\n--- after the cursor\n{shown[self._cursor :]}")
            running = self._read(min(left, 0.5))

    def answer(self, text: str) -> None:
        """Type ``text`` and press Enter."""
        self._child.send(text + "\r")

    def send(self, text: str) -> None:
        """Type ``text`` without pressing Enter."""
        self._child.send(text)

    def interrupt(self) -> None:
        """Press Ctrl-C."""
        self._child.sendintr()

    def wait(self) -> int:
        """Read to the end of the output; the exit status (128 + N for signal N)."""
        if self._status is None:
            deadline = time.monotonic() + self._timeout
            # Reap the child before close(), which would SIGHUP a docker client slow to
            # exit and read its status as 129.
            while self._read(0.5) or self._child.isalive():
                if time.monotonic() > deadline:
                    self.close()
                    raise AssertionError(
                        f"still running after {self._timeout} s\n{self.transcript}"
                    )
                time.sleep(0.05)
            self._child.close()
            code, signal = self._child.exitstatus, self._child.signalstatus
            self._status = code if code is not None else 128 + (signal or 0)
        return self._status

    def close(self) -> None:
        """Stop the session if it is still running."""
        if not self._child.closed:
            self._child.close(force=True)
