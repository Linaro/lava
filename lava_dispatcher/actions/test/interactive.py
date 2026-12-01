# Copyright (C) 2018 Linaro Limited
#
# Author: Remi Duraffort <remi.duraffort@linaro.org>
#
# SPDX-License-Identifier: GPL-2.0-or-later
from __future__ import annotations

import json
import time
from re import Match
from typing import TYPE_CHECKING

import pexpect

from lava_common.decorators import nottest
from lava_common.exceptions import (
    ConnectionClosedError,
    InfrastructureError,
    JobError,
    LAVABug,
    LAVATimeoutError,
    TestError,
)
from lava_dispatcher.action import Pipeline
from lava_dispatcher.actions.test.mixins import ReportMixin
from lava_dispatcher.logical import RetryAction
from lava_dispatcher.protocols.multinode import MultinodeProtocol
from lava_dispatcher.utils.network import dispatcher_ip
from lava_dispatcher.utils.strings import substitute

if TYPE_CHECKING:
    from typing import Any

    from lava_common.log import ResultDict
    from lava_dispatcher.job import Job
    from lava_dispatcher.shell import ShellSession


@nottest
class TestInteractiveRetry(RetryAction):
    name = "lava-test-interactive-retry"
    description = "Retry wrapper for lava-test-interactive"
    summary = "Retry support for Lava Test Interactive"

    def populate(self, parameters: dict[str, Any]) -> None:
        self.pipeline = Pipeline(parent=self, job=self.job, parameters=parameters)
        self.pipeline.add_action(TestInteractiveAction(self.job))


@nottest
class TestInteractiveAction(ReportMixin):
    name = "lava-test-interactive"
    description = "Executing lava-test-interactive"
    summary = "Lava Test Interactive"
    timeout_exception = LAVATimeoutError

    def __init__(self, job: Job):
        super().__init__(job)
        self.reports: dict[str, dict[str, Any]] = {}
        self.feedbacks: list[tuple[str, ShellSession]] = []
        self.multinode_proto: MultinodeProtocol | None = None

    def populate(self, parameters: dict[str, Any]) -> None:
        super().populate(parameters)
        proto: list[MultinodeProtocol] = [
            protocol
            for protocol in self.job.protocols
            if protocol.name == MultinodeProtocol.name
            and isinstance(protocol, MultinodeProtocol)
        ]
        self.multinode_proto = proto[0] if proto else None

    @staticmethod
    def _get_test_suite_name(stage: str, script_name: str) -> str:
        # NOTE: Test 'stage' is only incremented for shell tests that need
        # overlay, so using the test stage as the test suite prefix here cannot
        # really guarantee unique test suite ID. The document is updated to ask
        # users use unique script name across all interactive test actions.
        return f"{stage}_{script_name}"

    def run(
        self, connection: ShellSession | None, max_end_time: float | None
    ) -> ShellSession | None:
        super().run(connection, max_end_time)

        connection_namespace = self.parameters.get("connection-namespace")
        parameters = None
        if self.timeout.can_skip(self.parameters):
            self.logger.info(
                "The timeout has 'skip' enabled. "
                "If this test action block times out, the job will continue at the next action block."
            )

        if connection_namespace:
            self.logger.debug("Using connection namespace: %s", connection_namespace)
            parameters = {"namespace": connection_namespace}
        else:
            parameters = {"namespace": self.parameters.get("namespace", "common")}
        self.logger.debug("Using namespace: %s", parameters["namespace"])
        namespace_connection: ShellSession | None = self.get_namespace_data(
            action="shared",
            label="shared",
            key="connection",
            deepcopy=False,
            parameters=parameters,
        )
        connection = namespace_connection

        if not connection:
            raise ConnectionClosedError("Connection closed")

        # List the feedback connections
        for feedback_ns in self.data.keys():
            feedback_connection: ShellSession | None = self.get_namespace_data(
                action="shared",
                label="shared",
                key="connection",
                deepcopy=False,
                parameters={"namespace": feedback_ns},
            )
            if feedback_connection == connection:
                continue
            if feedback_connection:
                self.logger.debug(
                    "Will listen to feedbacks from '%s' for 1 second", feedback_ns
                )
                self.feedbacks.append((feedback_ns, feedback_connection))
        self.last_check = time.monotonic()

        # Get substitutions from bootloader-overlay
        substitutions: dict[str, str | None] | None = self.get_namespace_data(
            action="bootloader-overlay", label="u-boot", key="substitutions"
        )
        if substitutions is None:
            substitutions = {}
        if "{SERVER_IP}" not in substitutions:
            substitutions["{SERVER_IP}"] = dispatcher_ip(
                self.job.parameters["dispatcher"]
            )
        substitutions["{JOB_ID}"] = self.job.job_id

        # Loop on all scripts
        for script in self.parameters["interactive"]:
            start = time.monotonic()

            # Set the connection prompts
            connection.prompt_str = script["prompts"]

            test_suite_name = self._get_test_suite_name(
                self.parameters["stage"], script["name"]
            )
            self.report = {}
            self.reports[test_suite_name] = {"results": self.report, "ran": False}

            result: ResultDict = {
                "definition": "lava",
                "case": test_suite_name,
                "result": "fail",
            }
            try:
                with connection.test_connection() as test_connection:
                    # Reset timeout duration before interactive scripts is run
                    # and set it back to original value after it ends.
                    session_timeout_duration = test_connection.timeout.duration
                    test_connection.timeout.duration = min(
                        self.timeout.duration, self.connection_timeout.duration
                    )
                    try:
                        self.logger.info(
                            "Test interactive timeout: %ds (minimum of the action and connection timeout)",
                            test_connection.timeout.duration,
                        )
                        self.run_script(test_connection, script, substitutions)
                    finally:
                        test_connection.timeout.duration = session_timeout_duration
                result["result"] = "pass"

                if expected := script.get("expected"):
                    self.handle_expected(expected, test_suite_name)

                self.reports[test_suite_name]["ran"] = True
                self.handle_summary(test_suite_name)
            finally:
                # Log the current script result (even in case of error)
                result["duration"] = "%.02f" % (time.monotonic() - start)
                self.logger.results(result)

        return connection

    def run_script(
        self,
        test_connection: ShellSession,
        script: dict[str, Any],
        substitutions: dict[str, str | None],
    ) -> None:
        prompts = script["prompts"]  # TODO: allow to change the prompts?
        cmds = script["script"]

        def multinode2subst(msg: dict[str, dict[str, str]]) -> None:
            for data in msg.values():
                for k, v in data.items():
                    substitutions["{%s}" % k] = v

        for cmd in cmds:
            if "delay" in cmd:
                self.logger.info("Delaying for %ss", cmd["delay"])
                time.sleep(cmd["delay"])
                continue
            elif "lava-send" in cmd:
                payload = {}
                line = substitute([cmd["lava-send"]], substitutions)[0]
                parts = line.split()
                for p in parts[1:]:
                    k, v = p.split("=", 1)
                    payload[k] = v
                if self.multinode_proto is None:
                    raise JobError("Multinode Protocol not initialised")
                res = self.multinode_proto.request_send(parts[0], payload)
                self.logger.info("send result: %r", res)
                continue
            elif "lava-wait" in cmd:
                if self.multinode_proto is None:
                    raise JobError("Multinode Protocol not initialised")
                self.multinode_proto.set_timeout(self.timeout.duration)
                if self.multinode_proto is None:
                    raise JobError("Multinode Protocol not initialised")
                res = self.multinode_proto.request_wait(cmd["lava-wait"])
                self.logger.info("wait result: %r", res)
                res = json.loads(res)
                # Capture any payload key-value pairs as possible substitutions.
                multinode2subst(res["message"])
                continue
            elif "lava-wait-all" in cmd:
                parts = cmd["lava-wait-all"].split()
                if not (1 <= len(parts) <= 2):
                    raise JobError(
                        "lava-wait-all expects 1 or 2 params, got: %s" % parts
                    )
                role = None
                if len(parts) > 1:
                    key, role = parts[1].split("=", 1)
                    if key != "role":
                        raise JobError(
                            "lava-wait-all 2nd param must be role=<rolename>, got: %s"
                            % key
                        )
                if self.multinode_proto is None:
                    raise JobError("Multinode Protocol not initialised")
                self.multinode_proto.set_timeout(self.timeout.duration)
                res = self.multinode_proto.request_wait_all(parts[0], role)
                self.logger.info("wait-all result: %r", res)
                res = json.loads(res)
                if res["response"] == "nack":
                    raise TestError(
                        "Nack reply from coordinator for wait-all (deadlock detected?)"
                    )
                # Capture any payload key-value pairs as possible substitutions.
                multinode2subst(res["message"])
                continue
            elif "lava-sync" in cmd:
                if self.multinode_proto is None:
                    raise JobError("Multinode Protocol not initialised")
                self.multinode_proto.set_timeout(self.timeout.duration)
                res = self.multinode_proto.request_sync(cmd["lava-sync"])
                self.logger.info("sync result: %r", res)
                continue

            command = cmd["command"]
            if command is not None:
                command = substitute([cmd["command"]], substitutions)[0]
            start = time.monotonic()
            result: ResultDict = {
                "definition": self._get_test_suite_name(
                    self.parameters["stage"], script["name"]
                ),
                "case": cmd.get("name", ""),
                "result": "fail",
            }

            try:
                # If the command is None, we should not send anything, just
                # wait.
                if command is None:
                    self.logger.info("Sending nothing, waiting")
                else:
                    self.logger.info("Sending '%s'", command)
                    test_connection.sendline(command, delay=self.character_delay)
                    if script.get("echo") == "discard":
                        echo = test_connection.readline()
                        self.logger.debug("Ignoring echo: %r", echo)

                failures = [p["message"] for p in cmd.get("failures", [])]
                successes = [p["message"] for p in cmd.get("successes", [])]
                wait_for_prompt = cmd.get("wait_for_prompt", True)

                expect = prompts + failures + successes
                self.logger.debug("Waiting for '%s'", "', '".join(expect))
                ret = self.expect_and_feedbacks(test_connection, expect)

                match = expect[ret]
                # Is this a prompt?
                if match in prompts:
                    # If we match a prompt while successes are defined, that's an error
                    if successes:
                        self.logger.error(
                            "Matched a prompt (was expecting a success): '%s'", match
                        )
                    else:
                        self.logger.debug("Matched a prompt: '%s'", match)
                        result["result"] = "pass"
                else:
                    if match in failures:
                        failure = cmd["failures"][ret - len(prompts)]
                        self.logger.error("Matched a failure: '%s'", match)
                        if "exception" in failure:
                            self.raise_exception(
                                failure["exception"], failure.get("error", match)
                            )
                    else:
                        if not isinstance(test_connection.match, Match):
                            raise LAVABug("Connection match object is not re.Match")

                        groups = test_connection.match.groupdict()
                        if groups:
                            self.logger.info(
                                "Matched a success: '%s' (groups: %s)", match, groups
                            )
                        else:
                            self.logger.info("Matched a success: '%s'", match)
                        for k, v in groups.items():
                            substitutions["{%s}" % k] = v
                        result["result"] = "pass"

                    # Wait for the prompt to send the next command
                    if wait_for_prompt:
                        ret = self.expect_and_feedbacks(test_connection, prompts)
                        self.logger.debug("Matched a prompt: '%s'", prompts[ret])

                # If the command is not named, a failure is fatal
                if "name" not in cmd and result["result"] == "fail":
                    raise TestError("Failed to run command '%s'" % command)
            except pexpect.TIMEOUT:
                raise LAVATimeoutError("interactive connection timed out")
            except pexpect.EOF:
                raise ConnectionClosedError("Connection closed")
            finally:
                # If the command is named, record the result
                if "name" in cmd:
                    result["duration"] = "%.02f" % (time.monotonic() - start)
                    if expected := script.get("expected"):
                        result["result"] = self.handle_unexpected(
                            expected, result["case"], result["result"]
                        )
                    self.logger.results(result)
                    self.report[cmd["name"]] = result["result"]

    def listen_feedback(self, connection: ShellSession) -> None:
        if time.monotonic() - self.last_check <= connection.timeout.duration:
            return
        for feedback in self.feedbacks:
            # The timeout is really small because the goal is only
            # to clean the buffer of the feedback connections:
            # the characters are already in the buffer.
            # With an higher timeout, this can have a big impact on
            # the performances of the overall loop.
            bytes_read = feedback[1].listen_feedback(timeout=1, namespace=feedback[0])
            if bytes_read > 0:
                self.logger.debug(
                    "Listened to connection for namespace '%s' done",
                    feedback[0],
                )
        self.last_check = time.monotonic()

    def expect_and_feedbacks(self, connection: ShellSession, expect: list[str]) -> Any:
        while True:
            ret = connection.expect(
                expect + [pexpect.TIMEOUT], timeout=connection.timeout
            )
            self.listen_feedback(connection)
            if ret == len(expect):
                continue
            return ret

    def cleanup(
        self,
        connection: ShellSession | None,
        max_end_time: float | None = None,
    ) -> None:
        super().cleanup(connection, max_end_time=None)

        scripts = self.parameters.get("interactive", [])
        for script in scripts:
            expected = script.get("expected")
            if not expected:
                continue

            test_suite_name = self._get_test_suite_name(
                self.parameters["stage"], script["name"]
            )

            if self.reports.get(test_suite_name, {}).get("ran"):
                continue

            self.report = self.reports.get(test_suite_name, {}).get("results", {})
            self.handle_expected(expected, test_suite_name)

    def raise_exception(self, exc_name: str, exc_message: str) -> None:
        if exc_name == "InfrastructureError":
            raise InfrastructureError(exc_message)
        elif exc_name == "JobError":
            raise JobError(exc_message)
        elif exc_name == "TestError":
            raise TestError(exc_message)
        else:
            raise JobError(f"Unknown exception '{exc_name}' with '{exc_message}'")
