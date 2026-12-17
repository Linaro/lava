# Copyright (C) 2023 Linaro Limited
#
# Author: Remi Duraffort <remi.duraffort@linaro.org>
#
# SPDX-License-Identifier: GPL-2.0-or-later

from re import Match
from unittest.mock import MagicMock, call, patch

import pexpect

from lava_common.exceptions import (
    ConnectionClosedError,
    LAVABug,
    TestError,
)
from lava_dispatcher.actions.test.shell import TestShellAction
from lava_dispatcher.actions.test_strategy import TestShell

from ...test_basic import LavaDispatcherTestCase


def create_mock_match(data):
    new_mock = MagicMock(spec=Match)
    new_mock.groups.return_value = data
    return new_mock


class MockConnection:
    def __init__(self, data):
        self.match = create_mock_match(data)


class TestTestShell(LavaDispatcherTestCase):
    def test_accepts(self):
        self.assertEqual(
            TestShell.accepts(None, {}), (False, '"definitions" not in parameters')
        )
        self.assertEqual(
            TestShell.accepts(None, {"definitions": {}}), (True, "accepted")
        )

    def test_check_patterns(self):
        job = self.create_simple_job()
        # "exit"
        action = TestShellAction(job)
        with self.collect_lava_logs(action) as action_logs:
            self.assertIs(action.check_patterns("exit", None), False)
        self.assertEqual(
            action_logs,
            [("INFO", "ok: lava_test_shell seems to have completed", [])],
        )

        # "eof"
        action = TestShellAction(job)
        with self.assertRaises(ConnectionClosedError):
            action.check_patterns("eof", None)

        # "timeout"
        action = TestShellAction(job)
        with self.collect_lava_logs(action) as action_logs:
            self.assertIs(action.check_patterns("timeout", None), True)
        self.assertFalse(action_logs)

    def test_signal_start_run(self):
        job = self.create_simple_job()

        # "signal.STARTRUN"
        action = TestShellAction(job)
        action.parameters = {"namespace": "common"}
        action.data = {}
        action.set_namespace_data(
            action="test-definition",
            label="test-definition",
            key="testdef_index",
            value=["DEFINITION"],
        )
        action.set_namespace_data(
            action="repo-action", label="repo-action", key="uuid-list", value=["UUID"]
        )

        data = ("STARTRUN", "0_DEFINITION UUID")
        with self.collect_lava_logs(action) as action_logs:
            self.assertIs(action.check_patterns("signal", MockConnection(data)), True)
        self.assertEqual(
            action_logs,
            [
                ("DEBUG", "Received signal: <STARTRUN> 0_DEFINITION UUID", []),
                ("INFO", "Starting test lava.%s (%s)", ["0_DEFINITION", "UUID"]),
                ("INFO", "Skipping test definition patterns.", []),
            ],
        )
        self.assertEqual(
            action.current_run,
            {
                "case": "0_DEFINITION",
                "definition": "lava",
                "result": "fail",
                "uuid": "UUID",
            },
        )
        self.assertEqual(action.patterns, {})

        # "signal.STARTRUN exception"
        action = TestShellAction(job)

        data = ("STARTRUN", "0_DEFINITIO")
        with self.assertRaises(TestError):
            action.check_patterns("signal", MockConnection(data))

    def test_signal_end_run(self):
        counts = 0

        def monotonic():
            nonlocal counts
            counts += 1
            return counts

        job = self.create_simple_job()

        # "signal.ENDRUN"
        action = TestShellAction(job)
        action.logger.results = MagicMock()
        action.parameters = {"namespace": "common"}
        action.data = {}
        action.set_namespace_data(
            action="test-definition",
            label="test-definition",
            key="testdef_index",
            value=["DEFINITION"],
        )
        action.set_namespace_data(
            action="repo-action", label="repo-action", key="uuid-list", value=["UUID"]
        )

        test_suite = "0_DEFINITION"
        action.reports = {f"{test_suite}": {"results": {}, "ran": False}}
        data = ("ENDRUN", f"{test_suite} UUID")
        with (
            self.collect_lava_logs(action) as action_logs,
            patch("time.monotonic", monotonic),
        ):
            self.assertIs(action.check_patterns("signal", MockConnection(data)), True)
        self.assertEqual(
            action_logs,
            [
                ("DEBUG", f"Received signal: <ENDRUN> {test_suite} UUID", []),
                ("INFO", "Ending use of test pattern.", []),
                (
                    "INFO",
                    "Ending test lava.%s (%s), duration %.02f",
                    ["0_DEFINITION", "UUID", 1],
                ),
            ],
        )
        action.logger.results.assert_called_once_with(
            {
                "definition": "lava",
                "case": test_suite,
                "uuid": "UUID",
                "repository": None,
                "path": None,
                "duration": "2.00",
                "result": "pass",
                "revision": "unspecified",
                "namespace": "common",
            }
        )
        self.assertIsNone(action.current_run)
        self.assertTrue(action.reports[test_suite]["ran"])

        # "signal.ENDRUN exception"
        action = TestShellAction(job)

        data = ("ENDRUN", "0_DEFINITIO")
        with self.assertRaises(TestError):
            action.check_patterns("signal", MockConnection(data))

    def test_signal_end_run_handle_expected(self):
        job = self.create_simple_job()
        action = TestShellAction(job)
        expected_tcs = ["tc1", "tc2", "tc3", "tc4"]
        action.report = {
            "tc1": "pass",
            "tc2": "fail",
        }

        action.logger.results = MagicMock()
        action.parameters = {"namespace": "common"}
        action.data = {}
        action.set_namespace_data(
            action="test",
            label="UUID",
            key="testdef_expected",
            value=expected_tcs,
        )

        # The expected test cases list handler is triggered on "signal.ENDRUN".
        test_suite = "0_DEFINITION"
        action.reports = {f"{test_suite}": {"results": {}, "ran": False}}
        params = [test_suite, "UUID"]
        with self.collect_lava_logs(action) as action_logs:
            self.assertIs(action.signal_end_run(params), None)

        # Test that missing test case are sorted and reported as 'fail'.
        action.logger.results.assert_has_calls(
            [
                call(
                    {
                        "definition": test_suite,
                        "case": "tc3",
                        "result": "fail",
                        "level": None,
                        "extra": {
                            "reason": "missing expected test cases are reported as 'fail' by LAVA."
                        },
                    }
                ),
                call(
                    {
                        "definition": test_suite,
                        "case": "tc4",
                        "result": "fail",
                        "level": None,
                        "extra": {
                            "reason": "missing expected test cases are reported as 'fail' by LAVA."
                        },
                    }
                ),
            ],
            any_order=False,
        )

        self.assertIn(
            ("WARNING", "Reporting missing expected test cases as 'fail' ...", []),
            action_logs,
        )

        self.assertTrue(action.reports[test_suite]["ran"])

    def test_signal_start_end_tc(self):
        job = self.create_simple_job()

        # "signal.STARTTC"
        action = TestShellAction(job)
        action.logger.marker = MagicMock()

        data = ("STARTTC", "TESTCASE")
        with self.collect_lava_logs(action) as action_logs:
            self.assertIs(action.check_patterns("signal", MockConnection(data)), True)
        self.assertEqual(
            action_logs,
            [("DEBUG", "Received signal: <STARTTC> TESTCASE", [])],
        )
        action.logger.marker.assert_called_once_with(
            {"case": "TESTCASE", "type": "start_test_case"}
        )

        # "signal.ENDTC"
        action = TestShellAction(job)
        action.logger.marker = MagicMock()

        data = ("ENDTC", "TESTCASE")
        with self.collect_lava_logs(action) as action_logs:
            self.assertIs(action.check_patterns("signal", MockConnection(data)), True)
        self.assertEqual(
            action_logs,
            [("DEBUG", "Received signal: <ENDTC> TESTCASE", [])],
        )
        action.logger.marker.assert_called_once_with(
            {"case": "TESTCASE", "type": "end_test_case"}
        )

    def test_signal_testcase(self):
        job = self.create_simple_job()

        # "signal.TESTCASE without test_uuid"
        action = TestShellAction(job)
        action.logger.marker = MagicMock()

        data = ("TESTCASE", "hello")
        with (
            self.assertRaises(TestError),
            self.collect_lava_logs(action) as action_logs,
        ):
            action.check_patterns("signal", MockConnection(data))
        self.assertEqual(
            action_logs,
            [
                ("DEBUG", "Received signal: <TESTCASE> hello", []),
                (
                    "ERROR",
                    "Unknown test uuid. The STARTRUN signal for this test action was not received correctly.",
                    [],
                ),
            ],
        )
        action.logger.marker.assert_called_once_with(
            {"case": "hello", "type": "test_case"}
        )

        # "signal.TESTCASE malformed parameters"
        action = TestShellAction(job)
        action.logger.marker = MagicMock()
        action.signal_director.test_uuid = "UUID"
        action.parameters = {"namespace": "common"}

        data = ("TESTCASE", "hello")
        with self.assertRaises(TestError):
            with self.collect_lava_logs(action) as action_logs:
                action.check_patterns("signal", MockConnection(data))
        self.assertEqual(
            action_logs,
            [
                ("DEBUG", "Received signal: <TESTCASE> hello", []),
                ("ERROR", "Malformed parameter for signal: 'hello'", []),
            ],
        )
        action.logger.marker.assert_called_once_with(
            {"case": "hello", "type": "test_case"}
        )

        # "signal.TESTCASE corrupted by a kernel message"
        action = TestShellAction(job)
        action.logger.marker = MagicMock()
        action.signal_director.test_uuid = "UUID"
        action.parameters = {"namespace": "common"}

        data = (
            "TESTCASE",
            "TEST_CASE_ID=pwd RESULT=pass[   77.462092] lava-test-runne (2303) used greatest stack depth: 12232 bytes left\r\n",
        )
        with self.assertRaises(TestError):
            with self.collect_lava_logs(action) as action_logs:
                action.check_patterns("signal", MockConnection(data))
        self.assertEqual(
            action_logs[1],
            (
                "ERROR",
                "Malformed parameter for signal: '77.462092]' (signal corrupted by a kernel message, consider 'lava-signal: kmsg')",
                [],
            ),
        )

        # "signal.TESTCASE missing TEST_CASE_ID"
        action = TestShellAction(job)
        action.logger.marker = MagicMock()
        action.signal_director.test_uuid = "UUID"

        data = ("TESTCASE", "TEST_CASE=e")
        with self.assertRaises(TestError):
            with self.collect_lava_logs(action) as action_logs:
                action.check_patterns("signal", MockConnection(data))
        self.assertEqual(
            action_logs,
            [
                ("DEBUG", "Received signal: <TESTCASE> TEST_CASE=e", []),
                (
                    "ERROR",
                    "Test case results without test_case_id (probably a sign of an incorrect parsing pattern being used): {'test_case': 'e'}",
                    [],
                ),
            ],
        )
        action.logger.marker.assert_called_once_with(
            {"case": "TEST_CASE=e", "type": "test_case"}
        )

        # "signal.TESTCASE missing RESULT"
        action = TestShellAction(job)
        action.logger.marker = MagicMock()
        action.signal_director.test_uuid = "UUID"

        data = ("TESTCASE", "TEST_CASE_ID=case-id")
        with self.assertRaises(TestError):
            with self.collect_lava_logs(action) as action_logs:
                action.check_patterns("signal", MockConnection(data))
        self.assertEqual(
            action_logs,
            [
                ("DEBUG", "Received signal: <TESTCASE> TEST_CASE_ID=case-id", []),
                (
                    "ERROR",
                    "Test case results without result (probably a sign of an incorrect parsing pattern being used): {'test_case_id': 'case-id', 'result': 'unknown'}",
                    [],
                ),
            ],
        )
        action.logger.marker.assert_called_once_with(
            {"case": "case-id", "type": "test_case"}
        )

        # "signal.TESTCASE"
        action = TestShellAction(job)
        action.logger.marker = MagicMock()
        action.logger.results = MagicMock()
        action.signal_director.test_uuid = "UUID"
        action.parameters = {"namespace": "common"}

        data = ("TESTCASE", "RESULT=pass TEST_CASE_ID=case_id")
        with self.collect_lava_logs(action) as action_logs:
            self.assertIs(action.check_patterns("signal", MockConnection(data)), True)
        self.assertEqual(
            action_logs,
            [
                (
                    "DEBUG",
                    "Received signal: <TESTCASE> RESULT=pass TEST_CASE_ID=case_id",
                    [],
                ),
            ],
        )
        action.logger.marker.assert_called_once_with(
            {"case": "RESULT=pass", "type": "test_case"}
        )
        action.logger.results.assert_called_once_with(
            {"definition": None, "case": "case_id", "result": "pass"}
        )

        # "signal.TESTCASE with measurement"
        action = TestShellAction(job)
        action.logger.marker = MagicMock()
        action.logger.results = MagicMock()
        action.signal_director.test_uuid = "UUID"
        action.parameters = {"namespace": "common"}

        data = ("TESTCASE", "RESULT=pass TEST_CASE_ID=case_id MEASUREMENT=1234")
        with self.collect_lava_logs(action) as action_logs:
            self.assertIs(action.check_patterns("signal", MockConnection(data)), True)
        self.assertEqual(
            action_logs,
            [
                (
                    "DEBUG",
                    "Received signal: <TESTCASE> RESULT=pass TEST_CASE_ID=case_id MEASUREMENT=1234",
                    [],
                )
            ],
        )
        action.logger.marker.assert_called_once_with(
            {"case": "RESULT=pass", "type": "test_case"}
        )
        action.logger.results.assert_called_once_with(
            {
                "definition": None,
                "case": "case_id",
                "result": "pass",
                "measurement": 1234.0,
            }
        )

        # "signal.TESTCASE with measurement and unit"
        action = TestShellAction(job)
        action.logger.marker = MagicMock()
        action.logger.results = MagicMock()
        action.signal_director.test_uuid = "UUID"
        action.parameters = {"namespace": "common"}

        data = ("TESTCASE", "RESULT=pass TEST_CASE_ID=case_id MEASUREMENT=1234 UNITS=s")
        with self.collect_lava_logs(action) as action_logs:
            self.assertIs(action.check_patterns("signal", MockConnection(data)), True)
        self.assertEqual(
            action_logs,
            [
                (
                    "DEBUG",
                    "Received signal: <TESTCASE> RESULT=pass TEST_CASE_ID=case_id MEASUREMENT=1234 UNITS=s",
                    [],
                )
            ],
        )
        action.logger.marker.assert_called_once_with(
            {"case": "RESULT=pass", "type": "test_case"}
        )
        action.logger.results.assert_called_once_with(
            {
                "definition": None,
                "case": "case_id",
                "result": "pass",
                "measurement": 1234.0,
                "units": "s",
            }
        )

    def test_signal_testcase_handle_unexpected(self):
        job = self.create_simple_job()

        action = TestShellAction(job)
        action.logger.marker = MagicMock()
        action.logger.results = MagicMock()
        action.signal_director.test_uuid = "UUID"
        action.parameters = {"namespace": "common"}
        action.set_namespace_data(
            action="test",
            label="UUID",
            key="testdef_expected",
            value=["tc1"],
        )

        data = ("TESTCASE", "RESULT=pass TEST_CASE_ID=tc2")
        with self.collect_lava_logs(action) as action_logs:
            self.assertIs(action.check_patterns("signal", MockConnection(data)), True)

        self.assertEqual(
            [
                (
                    "DEBUG",
                    "Received signal: <TESTCASE> RESULT=pass TEST_CASE_ID=tc2",
                    [],
                ),
                ("WARNING", "'tc2' not found in expected test case list!", []),
                ("WARNING", "Forcing unexpected 'tc2' result 'pass' to 'fail' ...", []),
            ],
            action_logs,
        )

        action.logger.results.assert_called_once_with(
            {"definition": None, "case": "tc2", "result": "fail"}
        )
        self.assertEqual(action.report, {"tc2": "fail"})

    def test_signal_test_feedback(self):
        job = self.create_simple_job()

        # "signal.TESTFEEDBACK missing ns"
        action = TestShellAction(job)

        data = ("TESTFEEDBACK", "FEED1")
        with self.collect_lava_logs(action) as action_logs:
            self.assertIs(action.check_patterns("signal", MockConnection(data)), True)

        self.assertEqual(
            action_logs,
            [
                ("DEBUG", "Received signal: <TESTFEEDBACK> FEED1", []),
                ("ERROR", "%s is not a valid namespace", []),
            ],
        )

    def test_signal_test_reference(self):
        job = self.create_simple_job()

        # "signal.TESTREFERENCE missing parameters"
        action = TestShellAction(job)

        data = ("TESTREFERENCE", "")
        with (
            self.assertRaises(TestError),
            self.collect_lava_logs(action) as action_logs,
        ):
            action.check_patterns("signal", MockConnection(data))

        self.assertEqual(
            action_logs,
            [
                ("DEBUG", "Received signal: <TESTREFERENCE> ", []),
            ],
        )

        # "signal.TESTREFERENCE"
        action = TestShellAction(job)
        action.logger.results = MagicMock()

        data = ("TESTREFERENCE", "case-id pass http://example.com")
        with self.collect_lava_logs(action) as action_logs:
            self.assertIs(action.check_patterns("signal", MockConnection(data)), True)
        self.assertEqual(
            action_logs,
            [
                (
                    "DEBUG",
                    "Received signal: <TESTREFERENCE> case-id pass http://example.com",
                    [],
                )
            ],
        )
        action.logger.results.assert_called_once_with(
            {
                "case": "case-id",
                "definition": None,
                "result": "pass",
                "reference": "http://example.com",
            }
        )

    def test_signal_test_reference_with_expected(self):
        job = self.create_simple_job()
        action = TestShellAction(job)
        action.logger.results = MagicMock()
        action.parameters = {"namespace": "common"}
        action.signal_director.test_uuid = "UUID"
        action.definition = "0_DEFINITION"
        action.testset_name = "references"
        action.set_namespace_data(
            action="test",
            label="UUID",
            key="testdef_expected",
            value=["listed"],
        )

        for case in ("listed", "unlisted"):
            data = ("TESTREFERENCE", f"{case} pass https://example.com/{case}")
            self.assertTrue(action.check_patterns("signal", MockConnection(data)))
        data = ("ENDRUN", "0_DEFINITION UUID")
        self.assertTrue(action.check_patterns("signal", MockConnection(data)))

        results = [
            entry.args[0]
            for entry in action.logger.results.call_args_list
            if entry.args[0]["definition"] == "0_DEFINITION"
        ]
        self.assertEqual(
            results,
            [
                {
                    "case": "listed",
                    "definition": "0_DEFINITION",
                    "result": "pass",
                    "reference": "https://example.com/listed",
                    "set": "references",
                },
                {
                    "case": "unlisted",
                    "definition": "0_DEFINITION",
                    "result": "fail",
                    "reference": "https://example.com/unlisted",
                    "set": "references",
                },
            ],
        )

    def test_pattern_test_case_result_optional_groups(self):
        job = self.create_simple_job()
        action = TestShellAction(job)
        action.logger.results = MagicMock()

        connection = MagicMock()
        match = MagicMock(spec=Match)
        match.groupdict.return_value = {
            "test_case_id": "hello",
            "result": "pass",
            "measurement": None,  # optional group that did not match
            "units": None,
        }
        connection.match = match
        self.assertTrue(action.pattern_test_case_result(connection))
        res = action.logger.results.call_args[0][0]
        self.assertEqual(res["result"], "pass")
        self.assertNotIn("measurement", res)
        self.assertNotIn("units", res)

        # An unmatched optional group must not become the string "None"
        match.groupdict.return_value = {
            "test_case_id": "world",
            "result": None,
            "measurement": "12",
            "units": "ms",
        }
        self.assertTrue(action.pattern_test_case_result(connection))
        res = action.logger.results.call_args[0][0]
        self.assertEqual(res["result"], "unknown")
        self.assertEqual(res["measurement"], 12.0)
        self.assertEqual(res["units"], "ms")

    def test_pattern_test_case_result_rejects_non_match(self):
        job = self.create_simple_job()
        action = TestShellAction(job)
        connection = MagicMock()
        connection.match = pexpect.TIMEOUT
        with self.assertRaises(LAVABug):
            action.pattern_test_case_result(connection)

    def test_pattern_test_case_result_missing_test_case_id(self):
        job = self.create_simple_job()
        action = TestShellAction(job)
        connection = MagicMock()
        match = MagicMock(spec=Match)
        # optional test_case_id group that did not match
        match.groupdict.return_value = {"test_case_id": None, "result": "pass"}
        connection.match = match
        with self.assertRaises(TestError):
            action.pattern_test_case_result(connection)

    def test_cleanup_no_run(self):
        job = self.create_simple_job()
        action = TestShellAction(job)
        action.parameters = {"namespace": "common"}
        testdefs = [
            {
                "name": "test1",
                "from": "git",
                "expected": ["tc1", "tc2"],
            },
            {
                "name": "test2",
                "from": "git",
                "expected": ["tc3", "tc4"],
            },
        ]
        action.parameters = {
            "definitions": testdefs,
            "stage": 0,
        }
        action.set_namespace_data(
            action="test-definition",
            label="test-definition",
            key="test_list",
            value=[testdefs],
        )
        # No report for test '1_test2'
        action.reports = {
            "0_test1": {"results": {"tc1": "pass", "tc2": "pass"}, "ran": True},
        }

        with patch.object(action, "handle_expected") as mock_handle_expected:
            action.cleanup(None, None)
            self.assertEqual(action.report, {})
            mock_handle_expected.assert_called_once_with(["tc3", "tc4"], "1_test2")

    def test_cleanup_incomplete_run(self):
        job = self.create_simple_job()
        action = TestShellAction(job)
        action.parameters = {"namespace": "common"}
        testdefs = [
            {
                "name": "test1",
                "from": "git",
                "expected": ["tc1", "tc2"],
            },
            {
                "name": "test2",
                "from": "git",
                "expected": ["tc3", "tc4"],
            },
        ]
        action.parameters = {
            "definitions": testdefs,
            "stage": 0,
        }
        action.set_namespace_data(
            action="test-definition",
            label="test-definition",
            key="test_list",
            value=[testdefs],
        )
        action.reports = {
            "0_test1": {"results": {"tc1": "pass", "tc2": "pass"}, "ran": True},
            # Test fails to finish and only one of two results saved.
            "1_test2": {"results": {"tc3": "pass"}, "ran": False},
        }

        with patch.object(action, "handle_expected") as mock_handle_expected:
            action.cleanup(None, None)
            self.assertEqual(action.report, {"tc3": "pass"})
            mock_handle_expected.assert_called_once_with(["tc3", "tc4"], "1_test2")

    def test_cleanup_multi_stages(self):
        job = self.create_simple_job()
        action = TestShellAction(job)
        action.parameters = {"namespace": "common"}
        testdefs = [
            {
                "name": "test3",
                "from": "git",
                "expected": ["tc5", "tc6"],
            },
            {
                "name": "test4",
                "from": "git",
                "expected": ["tc7", "tc8"],
            },
        ]
        action.parameters = {
            "definitions": testdefs,
            "stage": 1,
        }
        action.set_namespace_data(
            action="test-definition",
            label="test-definition",
            key="test_list",
            value=[
                [
                    {
                        "name": "test1",
                        "from": "git",
                        "expected": ["tc1", "tc2"],
                    },
                    {
                        "name": "test2",
                        "from": "git",
                        "expected": ["tc3", "tc4"],
                    },
                ],
                testdefs,
            ],
        )
        # No run.
        action.reports = {}

        with patch.object(action, "handle_expected") as mock_handle_expected:
            action.cleanup(None, None)

            self.assertEqual(mock_handle_expected.call_count, 2)
            mock_handle_expected.assert_any_call(["tc5", "tc6"], "2_test3")
            mock_handle_expected.assert_any_call(["tc7", "tc8"], "3_test4")
