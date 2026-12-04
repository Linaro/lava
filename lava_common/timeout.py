# Copyright (C) 2018 Linaro Limited
#
# Author: Neil Williams <neil.williams@linaro.org>
#
# SPDX-License-Identifier: GPL-2.0-or-later
from __future__ import annotations

import datetime
import signal
import time
from contextlib import contextmanager
from typing import TYPE_CHECKING

from lava_common.constants import ACTION_TIMEOUT
from lava_common.exceptions import ConfigurationError, JobError

if TYPE_CHECKING:
    from collections.abc import Iterator
    from typing import Any, TypedDict, NotRequired

    from lava_dispatcher.action import Action
    from lava_dispatcher.job import Job

    class TimeoutDict(TypedDict):
        days: NotRequired[int]
        hours: NotRequired[int]
        minutes: NotRequired[int]
        seconds: NotRequired[int]


class Timeout:
    """
    The Timeout class is a declarative base which any actions can use. If an Action has
    a timeout, that timeout name and the duration will be output as part of the action
    description and the timeout is then exposed as a modifiable value via the
    device_type, device or even job inputs. All timeouts are subject to a hardcoded
    maximum duration which cannot be exceeded by device_type, device or job input,
    only by the Action initialising the timeout. If a connection is set, this timeout
    is used per pexpect operation on that connection. If a connection is not set, this
    timeout applies for the entire run function of the action.
    """

    __slots__ = ("action", "name", "start", "elapsed_time", "duration", "exception")

    def __init__(
        self,
        name: str,
        action: Action | None,
        duration: int = ACTION_TIMEOUT,
        exception: type[Exception] = JobError,
    ):
        self.action = action
        self.name = name
        self.start = 0.0
        self.elapsed_time = -1.0
        self.duration = duration  # Actions can set timeouts higher than the clamp.
        self.exception = exception

    @classmethod
    def default_duration(cls) -> int:
        return ACTION_TIMEOUT

    @classmethod
    def parse(cls, data: TimeoutDict) -> int:
        """
        Parsed timeouts can be set in device configuration or device_type configuration
        and can therefore exceed the clamp.
        """
        if not isinstance(data, dict):
            raise ConfigurationError("Invalid timeout data")
        duration = datetime.timedelta(
            days=data.get("days", 0),
            hours=data.get("hours", 0),
            minutes=data.get("minutes", 0),
            seconds=data.get("seconds", 0),
        )
        if not duration:
            return Timeout.default_duration()
        return int(duration.total_seconds())

    def can_skip(self, parameters: dict[str, Any]) -> bool:
        return parameters.get("timeout", {}).get(  # type: ignore [no-any-return]
            "skip", False
        )

    def _timed_out(self, signum: Any, frame: Any) -> None:
        # Call on_timeout action function
        if self.action is not None:
            self.action.on_timeout()
        # Raise the exception
        duration = int(time.monotonic() - self.start)
        raise self.exception(f"{self.name} timed out after {duration} seconds")

    @contextmanager
    def __call__(
        self, parent: Action | Job | None, action_max_end_time: float | None
    ) -> Iterator[float]:
        self.start = time.monotonic()

        max_end_time = self.start + self.duration
        if action_max_end_time is not None:
            # action_max_end_time is None when called by the job class directly
            max_end_time = min(action_max_end_time, max_end_time)

        duration = round(max_end_time - self.start)
        if duration <= 0:
            # If duration is lower than 0, then the timeout should be raised now.
            # Calling signal.alarm in this case will only deactivate the alarm
            # (by passing 0 or the unsigned value).
            # Deactivate any previous alarm and set elapse_time prior to raise
            signal.alarm(0)
            self.elapsed_time = 0.0
            self._timed_out(None, None)

        signal.signal(signal.SIGALRM, self._timed_out)
        signal.alarm(duration)

        try:
            yield max_end_time

            # Restore the parent handler and timeout
            # This will be None when called by Job class
            if parent is None or action_max_end_time is None:
                signal.alarm(0)
            else:
                signal.signal(signal.SIGALRM, parent.timeout._timed_out)
                duration = round(action_max_end_time - time.monotonic())
                if duration <= 0:
                    signal.alarm(0)
                    parent.timeout._timed_out(None, None)
                signal.alarm(duration)
        except Exception:
            # clear the timeout alarm, the action has returned an error
            signal.alarm(0)
            raise
        finally:
            self.elapsed_time = time.monotonic() - self.start
