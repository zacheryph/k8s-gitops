"""Run with python3 -m unittest discover -s scripts/tests -v."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "octo-sts"


class SecretSetup(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="octo sts ")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / "scripts").mkdir()
        self.script = self.root / "scripts/octo-sts"
        shutil.copyfile(SCRIPT, self.script)
        self.security = self.root / "platform/security"
        self.security.mkdir(parents=True)
        self.kustomization = self.security / "kustomization.yaml"
        self.original = "resources:\n- namespace.yaml\n- octo-sts.yaml\n- other.yaml\n"
        self.kustomization.write_text(self.original)
        self.kustomization.chmod(0o644)
        self.key = self.root / "test key.pem"
        self.key.write_text("-----BEGIN PRIVATE KEY-----\nfixture\n-----END PRIVATE KEY-----\n")
        binaries = self.root / "bin"
        binaries.mkdir()
        sops = binaries / "sops"
        sops.write_text("#!/bin/sh\nprintf 'encrypted-test-fixture\\n'\n")
        sops.chmod(0o755)
        # Catch GNU-only in-place editing even when the tests run on Linux.
        sed = binaries / "sed"
        sed.write_text("#!/bin/sh\necho 'unexpected sed invocation' >&2\nexit 99\n")
        sed.chmod(0o755)
        self.env = os.environ | {"PATH": str(binaries) + os.pathsep + os.environ["PATH"]}

    def setup_secret(self):
        return subprocess.run(["bash", str(self.script), "setup", "12345", str(self.key)],
                              env=self.env, text=True, capture_output=True)

    def test_setup_inserts_once_preserves_mode_and_handles_spaces(self):
        for _ in range(2):
            result = self.setup_secret()
            self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.kustomization.read_text(), self.original.replace(
            "- octo-sts.yaml\n", "- octo-sts.yaml\n- octo-sts-github-app.secret.yaml\n"))
        self.assertEqual(self.kustomization.stat().st_mode & 0o777, 0o644)
        self.assertEqual(list(self.security.glob("kustomization.yaml.*")), [])

    def test_missing_anchor_keeps_original_and_encrypted_secret(self):
        original = "resources:\n- namespace.yaml\n"
        self.kustomization.write_text(original)
        result = self.setup_secret()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("could not add", result.stderr)
        self.assertEqual(self.kustomization.read_text(), original)
        self.assertEqual((self.security / "octo-sts-github-app.secret.yaml").read_text(),
                         "encrypted-test-fixture\n")
        self.assertEqual(list(self.security.glob("kustomization.yaml.*")), [])


if __name__ == "__main__":
    unittest.main()
