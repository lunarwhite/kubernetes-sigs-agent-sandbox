#!/usr/bin/env python3
# Copyright 2026 The Kubernetes Authors.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

import os
import subprocess
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..")))

from dev.ci.shared import runner


class FakeRunner(runner.TestRunner):
    def __init__(self, setup_rc, test_rc):
        super().__init__("fake-cluster", "fake")
        self.setup_rc = setup_rc
        self.test_rc = test_rc

    def setup_cluster(self, args):
        return subprocess.CompletedProcess([], self.setup_rc)

    def run_tests(self, args):
        return subprocess.CompletedProcess([], self.test_rc)


class TestMain(unittest.TestCase):
    """Tests that main() exports kind logs only when the job fails."""

    def run_main(self, setup_rc, test_rc):
        with mock.patch.dict(os.environ, {"ARTIFACTS": "/artifacts", "IMAGE_TAG": "t"}), \
                mock.patch.object(sys, "argv", ["runner"]), \
                mock.patch.object(runner.subprocess, "run") as run:
            with self.assertRaises(SystemExit) as exit_info:
                FakeRunner(setup_rc, test_rc).main()
        exports = [c for c in run.call_args_list if c.args[0][:3] == ["kind", "export", "logs"]]
        return exit_info.exception.code, exports

    def test_setup_failure_exports_logs(self):
        code, exports = self.run_main(setup_rc=1, test_rc=0)
        self.assertEqual(code, 1)
        self.assertEqual(exports, [mock.call(["kind", "export", "logs", "/artifacts/kind", "--name", "fake-cluster"])])

    def test_test_failure_exports_logs(self):
        code, exports = self.run_main(setup_rc=0, test_rc=2)
        self.assertEqual(code, 2)
        self.assertEqual(len(exports), 1)

    def test_success_skips_export(self):
        code, exports = self.run_main(setup_rc=0, test_rc=0)
        self.assertEqual(code, 0)
        self.assertEqual(exports, [])


if __name__ == "__main__":
    unittest.main()
