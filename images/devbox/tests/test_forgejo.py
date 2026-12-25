"""Run with python3 -m unittest discover -s images/devbox/tests -v.

Uses a local HTTP API and a fake real-git binary; no live credentials required.
Only the image's absolute executable paths are relocated into the fixture.
"""
import base64
import http.server
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import unittest


BIN = Path(__file__).resolve().parents[1] / "rootfs/usr/local/bin"


def b64url(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


class Forgejo(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.requests = []
        test = self

        class API(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                test.requests.append((self.path, self.headers.get("Authorization")))
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(
                    {"login": "paseo", "email": "paseo@example.test"}).encode())

            def log_message(self, *args):
                pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), API)
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.payload = {
            "iss": "https://kubernetes.default.svc",
            "sub": "system:serviceaccount:development:paseo",
            "aud": ["u:109:test-audience"],
            "exp": 1900000000,
            "kubernetes.io": {"pod": {"name": "paseo-test"}},
        }
        self.token = self.make_token(self.payload)
        self.jwt = self.root / "jwt"
        self.jwt.write_text(self.token)
        self.conf = self.root / ".config/git/forgejo.gitconfig"
        self.env = {k: v for k, v in os.environ.items()
                    if not k.startswith(("GIT_CONFIG", "FORGEJO_"))}
        self.env.update(
            HOME=str(self.root),
            FORGEJO_URL=f"http://127.0.0.1:{self.server.server_port}",
            FORGEJO_TOKEN_FILE=str(self.jwt),
            GIT_TERMINAL_PROMPT="0", NO_PROXY="127.0.0.1")
        self.env["PATH"] = str(self.root) + ":" + self.env["PATH"]
        self.client = self.root / "devbox-forgejo"
        self.client.write_text((BIN / "devbox-forgejo").read_text())
        self.client.chmod(0o755)
        self.real_git = self.root / "real-git"
        host_git = shutil.which("git")
        self.real_git.write_text(
            "#!/usr/bin/env bash\n"
            f"if [ \"${{1:-}}\" = config ]; then exec '{host_git}' \"$@\"; fi\n"
            "printf 'args:'; printf ' %s' \"$@\"; printf '\\n'\n"
            "printf 'count: %s\\n' \"${GIT_CONFIG_COUNT:-0}\"\n"
            "n=${GIT_CONFIG_COUNT:-0}\n"
            "i=0\n"
            "while [ \"$i\" -lt \"$n\" ]; do\n"
            "  eval \"k=\\${GIT_CONFIG_KEY_$i-}\"\n"
            "  eval \"v=\\${GIT_CONFIG_VALUE_$i-}\"\n"
            "  printf '%s=%s\\n' \"$k\" \"$v\"\n"
            "  i=$((i+1))\n"
            "done\n")
        self.real_git.chmod(0o755)
        self.git = self.root / "wrapped-git"
        self.git.write_text((BIN / "git").read_text()
                            .replace("/usr/bin/git", str(self.real_git)))
        self.git.chmod(0o755)

    def make_token(self, payload):
        return (b64url(b'{"alg":"RS256"}') + "."
                + b64url(json.dumps(payload).encode()) + ".sig")

    def run_cmd(self, *args, env=None, ok=True):
        result = subprocess.run(args, text=True, capture_output=True,
                                env=env or self.env, cwd=self.root)
        if ok:
            self.assertEqual(result.returncode, 0, result.stderr)
        return result

    def test_check_shows_claims_and_user_without_printing_token(self):
        self.run_cmd(self.client, "refresh")
        self.assertTrue(self.conf.exists())
        result = self.run_cmd(self.client, "check")
        self.assertEqual(self.requests,
                         [("/api/v1/user", f"Bearer {self.token}")])
        self.assertIn("system:serviceaccount:development:paseo", result.stdout)
        self.assertIn("u:109:test-audience", result.stdout)
        self.assertIn("paseo (paseo@example.test)", result.stdout)
        self.assertNotIn(self.token, result.stdout + result.stderr)
        self.assertEqual(self.run_cmd(self.client, "token").stdout,
                         self.token + "\n")

    def test_api_uses_bearer_header_and_strips_leading_slash(self):
        self.run_cmd(self.client, "refresh")
        result = self.run_cmd(self.client, "api", "/api/v1/user")
        self.assertEqual(self.requests,
                         [("/api/v1/user", f"Bearer {self.token}")])
        self.assertIn("paseo", result.stdout)

    def test_refresh_requires_url_and_token(self):
        self.run_cmd(self.client, "refresh")
        self.assertTrue(self.conf.exists())
        self.run_cmd(self.client, "refresh",
                     env=self.env | {"FORGEJO_URL": ""})
        self.assertFalse(self.conf.exists())
        result = self.run_cmd(self.client, "api", "/api/v1/user", ok=False,
                              env=self.env | {"FORGEJO_URL": ""})
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("FORGEJO_URL", result.stderr)
        self.run_cmd(self.client, "refresh")
        self.jwt.write_text("")
        self.run_cmd(self.client, "refresh")
        self.assertFalse(self.conf.exists())
        result = self.run_cmd(self.client, "check", ok=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("No service-account token", result.stderr)
        self.assertEqual(self.requests, [])

    def test_invalid_token_is_rejected(self):
        self.run_cmd(self.client, "refresh")
        self.jwt.write_text("bad token\n")
        result = self.run_cmd(self.client, "api", "/api/v1/user", ok=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("invalid token", result.stderr)
        self.assertEqual(self.requests, [])
        result = self.run_cmd(self.git, "status")
        self.assertNotIn("extraHeader", result.stdout)

    def test_git_wrapper_injects_fresh_bearer_header_for_forgejo(self):
        self.run_cmd(self.client, "refresh",
                     env=self.env | {"FORGEJO_URL": "https://git.example.test"})
        env = self.env | {"GIT_CONFIG_COUNT": "1",
                          "GIT_CONFIG_KEY_0": "include.path",
                          "GIT_CONFIG_VALUE_0": "/x"}
        result = self.run_cmd(self.git, "status", env=env)
        self.assertIn("args: status", result.stdout)
        self.assertIn("count: 2", result.stdout)
        self.assertIn("include.path=/x", result.stdout)
        self.assertIn(
            f"http.https://git.example.test/.extraHeader="
            f"Authorization: Bearer {self.token}", result.stdout)

        rotated = self.make_token(self.payload | {"exp": 1900000001})
        self.jwt.write_text(rotated)
        result = self.run_cmd(self.git, "fetch", env=env)
        self.assertIn(f"Authorization: Bearer {rotated}", result.stdout)
        self.assertNotIn(self.token, result.stdout)

        self.run_cmd(self.client, "refresh",
                     env=self.env | {"FORGEJO_URL": ""})
        result = self.run_cmd(self.git, "status", env=env)
        self.assertIn("count: 1", result.stdout)
        self.assertNotIn("extraHeader", result.stdout)


if __name__ == "__main__":
    unittest.main()
