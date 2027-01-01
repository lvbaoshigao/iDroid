# SPDX-License-Identifier: GPL-3.0-or-later
"""Exercise the APK workflow's build-log check without rebuilding the APK."""
import os
from pathlib import Path
import subprocess
import tempfile
import textwrap
import unittest


ROOT = Path(__file__).resolve().parents[2]


class ApkWorkflow(unittest.TestCase):
    def run_build_check(self, output, status=0):
        workflow = (ROOT / ".github/workflows/apk.yml").read_text(encoding="utf-8")
        start = workflow.index("          scripts/build-apk.sh | tee build/apk.log\n")
        end = workflow.index("          unzip -p build/apk/idroid.apk ", start)
        commands = textwrap.dedent(workflow[start:end]) + "echo 'build check passed'\n"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "build").mkdir()
            (root / "scripts").mkdir()
            (root / "build-output.txt").write_text(output, encoding="utf-8")
            build = root / "scripts/build-apk.sh"
            build.write_text('#!/bin/sh\ncat build-output.txt\nexit "$BUILD_STATUS"\n', encoding="utf-8")
            build.chmod(0o755)
            return subprocess.run(
                ["bash", "--noprofile", "--norc", "-e", "-o", "pipefail", "-c", commands],
                cwd=root, env={**os.environ, "BUILD_STATUS": str(status)},
                capture_output=True, text=True, timeout=10,
            )

    def test_version_fallback_passes(self):
        for messages in (
            "",
            "build-apk.sh: no git tag: version 0.0-unknown\n",
            "build-apk.sh: no git tag: version 0.0-unknown\n"
            "build-apk.sh: no git history: version code 1\n",
        ):
            with self.subTest(messages=messages):
                result = self.run_build_check(messages + "BUILD SUCCESSFUL\nbuild-apk.sh: version 0.0-unknown (2382)\n")
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn("build check passed", result.stdout)

    def test_missing_parts_still_fail(self):
        for message in (
            "build-apk.sh: no build/gpu: the app will draw on the CPU, where that is chosen",
            "build-apk.sh: no complete gamepad plug-in; run scripts/build-gamepad.sh for controller feedback",
            "build-apk.sh: no build/guest-hooks/ios",
            "build-apk.sh: no Go: the app cannot prepare a downloaded firmware",
        ):
            with self.subTest(message=message):
                result = self.run_build_check(
                    "build-apk.sh: no git tag: version 0.0-unknown\n" + message + "\nBUILD SUCCESSFUL\n",
                )
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertNotIn("build check passed", result.stdout)

    def test_build_failure_still_fails(self):
        result = self.run_build_check("BUILD FAILED\n", status=7)
        self.assertEqual(result.returncode, 7, result.stdout + result.stderr)
        self.assertNotIn("build check passed", result.stdout)


if __name__ == "__main__":
    unittest.main()
