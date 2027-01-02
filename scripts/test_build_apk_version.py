# SPDX-License-Identifier: GPL-3.0-or-later
"""Check the versions build-apk.sh gives Gradle with and without Git history."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


class ApkVersion(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        (self.root / "scripts").mkdir()
        source = Path(__file__).with_name("build-apk.sh").read_text()
        version_setup, boundary, _ = source.partition('mkdir -p "$O/lib/arm64-v8a"')
        self.assertTrue(boundary, "APK version setup boundary not found")
        (self.root / "scripts/version.sh").write_text(version_setup)
        tools = self.root / "tools"
        tools.mkdir()
        for name in ("dirname", "sed", "rm", "mkdir", "git"):
            (tools / name).symlink_to(shutil.which(name))
        self.env = dict(PATH=str(tools), HOME=str(self.root), ANDROID_HOME=str(self.root / "sdk"),
                        GIT_CEILING_DIRECTORIES=str(self.root.parent), GIT_CONFIG_NOSYSTEM="1")

    def check_version(self, name, code, **overrides):
        done = subprocess.run(["/bin/sh", "scripts/version.sh"], cwd=self.root,
                              env={**self.env, **overrides}, capture_output=True, text=True,
                              timeout=30)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        written = (self.root / "build/apk/version.properties").read_text()
        self.assertEqual(written, f"name={name}\ncode={code}\n")
        return done.stdout

    def git(self, *arguments):
        subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.org",
                        *arguments], cwd=self.root, env={**self.env, "PATH": os.environ["PATH"]},
                       check=True, capture_output=True, timeout=30)

    def check_ci_log(self, output, expected_status):
        (self.root / "build").mkdir(exist_ok=True)
        (self.root / "build/apk.log").write_text(output)
        workflow = Path(__file__).resolve().parents[1] / ".github/workflows/apk.yml"
        commands = workflow.read_text().splitlines()
        guard = next(line.strip() for line in commands
                     if line.strip().startswith("if grep '^build-apk.sh: no' "))
        done = subprocess.run(["bash", "-e", "-o", "pipefail", "-c", guard], cwd=self.root,
                              capture_output=True, text=True, timeout=30)
        self.assertEqual(done.returncode, expected_status, done.stdout + done.stderr)

    def test_source_archive(self):
        self.check_version("0.0-unknown", "1")

    def test_missing_git(self):
        (Path(self.env["PATH"]) / "git").unlink()
        self.check_version("0.0-unknown", "1")

    def test_name_override(self):
        self.check_version("preview", "1", VERSION_NAME="preview")

    def test_code_override(self):
        self.check_version("0.0-unknown", "12", VERSION_CODE="12")

    def test_tagged_checkout(self):
        self.git("init")
        self.git("commit", "--allow-empty", "-m", "first")
        self.git("commit", "--allow-empty", "-m", "second")
        self.git("tag", "v0.3")
        self.check_version("0.3", "2")
        self.check_version("release", "23", VERSION_NAME="release", VERSION_CODE="23")

    def test_untagged_checkout_passes_ci(self):
        self.git("init")
        self.git("commit", "--allow-empty", "-m", "first")
        output = self.check_version("0.0-unknown", "1")
        self.assertIn("no git tag", output)
        output += "build-apk.sh: version 0.0-unknown (1)\n"
        self.check_ci_log(output, 0)
        workflow = Path(__file__).resolve().parents[1] / ".github/workflows/apk.yml"
        version_output = next(line.strip() for line in workflow.read_text().splitlines()
                              if line.strip().startswith('echo "version=$(sed -n '))
        output_file = self.root / "workflow-output"
        done = subprocess.run(["/bin/sh", "-e", "-c", version_output], cwd=self.root,
                              env={**os.environ, "GITHUB_OUTPUT": str(output_file)},
                              capture_output=True, text=True, timeout=30)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(output_file.read_text(), "version=0.0-unknown\n")

    def test_missing_components_still_fail_ci(self):
        for warning in ("no build/gpu: missing GPU", "no build/gpu/driver: missing driver",
                        "no Go: missing fwprep", "no build/camera/ISP.mediacapture: missing camera",
                        "no complete gamepad plug-in", "no git history: version code 1"):
            with self.subTest(warning=warning):
                output = ("build-apk.sh: warning: no git tag; using version 0.0-unknown\n"
                          f"build-apk.sh: {warning}\n"
                          "build-apk.sh: version 0.0-unknown (1)\n")
                self.check_ci_log(output, 1)


if __name__ == "__main__":
    unittest.main()
