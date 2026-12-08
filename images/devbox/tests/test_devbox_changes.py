"""Run with python3 -m unittest discover -s images/devbox/tests -v."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[3] / "scripts/devbox-changes"


class DevboxChanges(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / "images/devbox").mkdir(parents=True)
        self.env = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull,
                        GIT_CONFIG_NOSYSTEM="1",
                        GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.test",
                        GIT_COMMITTER_NAME="t",
                        GIT_COMMITTER_EMAIL="t@example.test")
        self.git("init", "-q")

    def git(self, *args):
        return subprocess.run(["git", *args], cwd=self.root, env=self.env,
                              check=True, capture_output=True,
                              text=True).stdout.strip()

    def commit(self, subject, dockerfile):
        (self.root / "images/devbox/Dockerfile").write_text(dockerfile)
        self.git("add", ".")
        self.git("commit", "-q", "--allow-empty", "-m", subject)
        return self.git("rev-parse", "HEAD")

    def report(self, old, new):
        return subprocess.run([sys.executable, str(SCRIPT), old, new],
                              cwd=self.root, env=self.env, check=True,
                              capture_output=True, text=True).stdout

    def test_lists_version_changes_and_commits(self):
        old = self.commit("start", (
            "FROM ubuntu:26.04@sha256:" + "a" * 64 + "\n"
            "# renovate: datasource=npm depName=@scope/tool\n"
            "ARG TOOL_VERSION=1.0.0\n"
            "ARG SAME_VERSION=3\n"
            "ARG GONE_VERSION=4\n"))
        new = self.commit("bump `@scope/tool`", (
            "FROM ubuntu:26.04@sha256:" + "b" * 64 + "\n"
            "# renovate: datasource=npm depName=@scope/tool\n"
            "ARG TOOL_VERSION=1.1.0\n"
            "ARG SAME_VERSION=3\n"))
        out = self.report(old, new)
        self.assertIn("| `@scope/tool` | 1.0.0 | 1.1.0 |", out)
        self.assertIn("| `ubuntu` | 26.04@sha256:aaaaaaaaaaaa |"
                      " 26.04@sha256:bbbbbbbbbbbb |", out)
        self.assertIn("| `gone` | 4 | — |", out)
        self.assertNotIn("`same`", out)
        self.assertIn("`bump @scope/tool`", out)
        self.assertNotIn("`start`", out)

    def test_unknown_deployed_commit(self):
        new = self.commit("start", "FROM ubuntu:26.04\n")
        self.assertIn("Could not compare", self.report("0" * 40, new))


if __name__ == "__main__":
    unittest.main()
