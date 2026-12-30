"""Windows Task Scheduler: a task that starts FROG's background run.

The task is created for the current Windows user with "run only when the user
is logged on" (no Windows password has to be stored, and FROG can read the API
hash from the user's credential store). It needs no administrator rights.

Task settings:

* repeats every N minutes, starting at the next full quarter hour;
* "run as soon as possible after a missed start" (e.g. after the PC was off);
* runs on battery power, only with a network connection;
* never two runs at the same time; a run is stopped after 6 hours;
* optionally wakes the computer from sleep (Windows power settings must
  allow wake timers);
* ends at the end date, if one is set.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from xml.sax.saxutils import escape

TASK_NAME = "F-R-O-G background monitoring"
NAMESPACE = "http://schemas.microsoft.com/windows/2004/02/mit/task"
MAX_RUN_HOURS = 6

Runner = Callable[[Sequence[str]], "subprocess.CompletedProcess[str]"]


def _run(command: Sequence[str]) -> "subprocess.CompletedProcess[str]":
    return subprocess.run(
        list(command),
        capture_output=True,
        text=True,
        check=False,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


class SchedulerError(RuntimeError):
    """The Task Scheduler refused a request (message from Windows included)."""


@dataclass(frozen=True)
class TaskCommand:
    program: str
    arguments: str
    working_directory: str


def background_command() -> TaskCommand:
    """How Windows starts a background run of this installation.

    Built program: ``F-R-O-G.exe --background-run`` (no window). From the
    source code: ``pythonw.exe -m frog background-run`` in the repository
    (pythonw opens no console window).
    """
    if getattr(sys, "frozen", False):
        return TaskCommand(
            sys.executable, "--background-run", os.path.dirname(sys.executable)
        )
    interpreter = sys.executable
    windowless = os.path.join(os.path.dirname(interpreter), "pythonw.exe")
    if os.path.exists(windowless):
        interpreter = windowless
    repository = os.path.dirname(os.path.dirname(os.path.dirname(__file__)))
    return TaskCommand(interpreter, "-m frog background-run", repository)


def _start_boundary(now: datetime) -> datetime:
    """Next full quarter hour (local time), at least one minute ahead."""
    earliest = now + timedelta(minutes=1)
    start = earliest.replace(second=0, microsecond=0)
    if start < earliest:
        start += timedelta(minutes=1)
    return start + timedelta(minutes=(15 - start.minute % 15) % 15)


def task_xml(
    command: TaskCommand,
    *,
    interval_minutes: int,
    user_id: str,
    start: datetime,
    until: date | None = None,
    wake_to_run: bool = False,
    description: str = "",
) -> str:
    end = f"<EndBoundary>{until.isoformat()}T23:59:59</EndBoundary>" if until else ""
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="{NAMESPACE}">
  <RegistrationInfo>
    <Author>F-R-O-G</Author>
    <Description>{escape(description)}</Description>
  </RegistrationInfo>
  <Triggers>
    <TimeTrigger>
      <Repetition>
        <Interval>PT{int(interval_minutes)}M</Interval>
        <StopAtDurationEnd>false</StopAtDurationEnd>
      </Repetition>
      <StartBoundary>{start:%Y-%m-%dT%H:%M:%S}</StartBoundary>
      {end}
      <Enabled>true</Enabled>
    </TimeTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">
      <UserId>{escape(user_id)}</UserId>
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>LeastPrivilege</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <AllowHardTerminate>true</AllowHardTerminate>
    <StartWhenAvailable>true</StartWhenAvailable>
    <RunOnlyIfNetworkAvailable>true</RunOnlyIfNetworkAvailable>
    <IdleSettings>
      <StopOnIdleEnd>false</StopOnIdleEnd>
      <RestartOnIdle>false</RestartOnIdle>
    </IdleSettings>
    <AllowStartOnDemand>true</AllowStartOnDemand>
    <Enabled>true</Enabled>
    <Hidden>false</Hidden>
    <RunOnlyIfIdle>false</RunOnlyIfIdle>
    <WakeToRun>{"true" if wake_to_run else "false"}</WakeToRun>
    <ExecutionTimeLimit>PT{MAX_RUN_HOURS}H</ExecutionTimeLimit>
    <Priority>7</Priority>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{escape(command.program)}</Command>
      <Arguments>{escape(command.arguments)}</Arguments>
      <WorkingDirectory>{escape(command.working_directory)}</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
"""


@dataclass(frozen=True)
class TaskInfo:
    exists: bool
    state: str | None = None  # Ready, Running, Disabled
    last_run: str | None = None
    next_run: str | None = None
    last_result: int | None = None


# Windows returns 0x41303 for "has not run yet" and 0x41301 for "running".
NOT_RUN_YET = 267011
RUNNING = 267009


class WindowsTaskScheduler:
    def __init__(
        self,
        runner: Runner = _run,
        command: Callable[[], TaskCommand] = background_command,
        user: Callable[[], str] | None = None,
        clock: Callable[[], datetime] = datetime.now,
    ) -> None:
        self._run = runner
        self._command = command
        self._user = user or (
            lambda: f"{os.environ.get('USERDOMAIN', '')}\\{os.environ.get('USERNAME', '')}".lstrip(
                "\\"
            )
        )
        self._clock = clock

    def _check(self, command: Sequence[str]) -> "subprocess.CompletedProcess[str]":
        result = self._run(command)
        if result.returncode != 0:
            raise SchedulerError((result.stderr or result.stdout or "").strip())
        return result

    def create(
        self,
        *,
        interval_minutes: int,
        until: date | None = None,
        wake_to_run: bool = False,
        description: str = "",
    ) -> None:
        """Create or replace the task (schtasks /Create /XML ... /F)."""
        xml = task_xml(
            self._command(),
            interval_minutes=interval_minutes,
            user_id=self._user(),
            start=_start_boundary(self._clock()),
            until=until,
            wake_to_run=wake_to_run,
            description=description,
        )
        handle, path = tempfile.mkstemp(suffix=".xml")
        try:
            with os.fdopen(handle, "w", encoding="utf-16") as file:
                file.write(xml)
            self._check(["schtasks", "/Create", "/TN", TASK_NAME, "/XML", path, "/F"])
        finally:
            os.remove(path)

    def delete(self) -> None:
        if self.info().exists:
            self._check(["schtasks", "/Delete", "/TN", TASK_NAME, "/F"])

    def run_now(self) -> None:
        self._check(["schtasks", "/Run", "/TN", TASK_NAME])

    def info(self) -> TaskInfo:
        """State, last/next run and last result (via PowerShell, language-independent)."""
        script = (
            f"$t = Get-ScheduledTask -TaskName '{TASK_NAME}' -ErrorAction SilentlyContinue; "
            "if ($t) { $i = $t | Get-ScheduledTaskInfo; "
            "[pscustomobject]@{ state = [string]$t.State; "
            "last_run = $i.LastRunTime.ToString('s'); "
            "next_run = $(if ($i.NextRunTime) { $i.NextRunTime.ToString('s') } else { $null }); "
            "last_result = $i.LastTaskResult } | ConvertTo-Json -Compress }"
        )
        result = self._run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script]
        )
        text = (result.stdout or "").strip()
        if result.returncode != 0 or not text:
            return TaskInfo(exists=False)
        data = json.loads(text)
        last_result = data.get("last_result")
        last_run = data.get("last_run")
        return TaskInfo(
            exists=True,
            state=data.get("state"),
            last_run=None if last_result == NOT_RUN_YET else last_run,
            next_run=data.get("next_run"),
            last_result=None if last_result is None else int(last_result),
        )
