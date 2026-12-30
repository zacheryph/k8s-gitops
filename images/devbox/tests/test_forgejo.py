"""Run with python3 -m unittest discover -s images/devbox/tests -v.

Uses a local HTTP API and a fake real-git binary; no live credentials required.
GitAndLfs runs the host's git and git-lfs against a local Forgejo-like server.
Only the image's absolute executable paths are relocated into the fixture.
"""
import base64
import hashlib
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
        self.assertIn("count: 0", result.stdout)

    def test_git_wrapper_configures_credential_helper_for_forgejo(self):
        self.run_cmd(self.client, "refresh",
                     env=self.env | {"FORGEJO_URL": "https://git.example.test/"})
        env = self.env | {"GIT_CONFIG_COUNT": "1",
                          "GIT_CONFIG_KEY_0": "include.path",
                          "GIT_CONFIG_VALUE_0": "/x"}
        result = self.run_cmd(self.git, "status", env=env)
        self.assertEqual(result.stdout.splitlines(), [
            "args: status",
            "count: 3",
            "include.path=/x",
            "credential.https://git.example.test.helper=",
            "credential.https://git.example.test.helper="
            "/usr/local/bin/devbox-forgejo credential",
        ])

        self.run_cmd(self.client, "refresh",
                     env=self.env | {"FORGEJO_URL": ""})
        result = self.run_cmd(self.git, "status", env=env)
        self.assertIn("count: 1", result.stdout)
        self.assertNotIn("credential", result.stdout)

    def test_credential_helper_reads_fresh_token(self):
        self.run_cmd(self.client, "refresh")
        # The wrapper checked the configured token file; ignore the environment.
        env = self.env | {"FORGEJO_TOKEN_FILE": "/nonexistent"}
        rotated = self.make_token(self.payload | {"exp": 1900000001})
        for token in (self.token, rotated):
            self.jwt.write_text(token)
            result = self.run_cmd(self.client, "credential", "get", env=env)
            self.assertEqual(result.stdout.splitlines(), [
                "capability[]=authtype", "capability[]=state",
                "authtype=Bearer", "ephemeral=1",
                "state[]=devbox-forgejo:1", f"credential={token}"])
        for action in ("store", "erase"):
            result = self.run_cmd(self.client, "credential", action, env=env)
            self.assertEqual(result.stdout + result.stderr, "")
        self.assertEqual(self.jwt.read_text(), rotated)
        for bad in ("", "bad token\n"):
            self.jwt.write_text(bad)
            result = self.run_cmd(self.client, "credential", "get", env=env)
            self.assertEqual(result.stdout, "quit=true\n")

    def test_credential_helper_stops_after_repeated_requests(self):
        self.run_cmd(self.client, "refresh")

        def get(count):
            return subprocess.run(
                [self.client, "credential", "get"], text=True,
                input=f"protocol=https\nstate[]=devbox-forgejo:{count}\n",
                capture_output=True, env=self.env, check=True)

        result = get(19)
        self.assertIn("state[]=devbox-forgejo:20\n", result.stdout)
        self.assertIn(f"credential={self.token}\n", result.stdout)
        result = get(20)
        self.assertEqual(result.stdout, "quit=true\n")
        self.assertIn("the server keeps refusing the token", result.stderr)


# The wrapper itself may be first on PATH in a devbox.
HOST_GIT = "/usr/bin/git" if os.path.exists("/usr/bin/git") else shutil.which("git")


class ForgejoServer(http.server.ThreadingHTTPServer):
    """Private git repositories (git http-backend) with LFS, like Forgejo.

    Requests need exactly one Authorization header holding the token. LFS batch
    replies echo it in the action headers.
    """

    def __init__(self, repos, token):
        super().__init__(("127.0.0.1", 0), ForgejoHandler)
        self.repos = repos
        self.token = token
        self.objects = {}
        self.requests = []  # (method, path, [Authorization, ...])
        self.url = f"http://127.0.0.1:{self.server_port}"


class ForgejoHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, code, body=b"", content_type="text/plain", headers=()):
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        for name, value in headers:
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def read_body(self):
        if self.headers.get("Transfer-Encoding") != "chunked":
            return self.rfile.read(int(self.headers.get("Content-Length") or 0))
        body = b""
        while size := int(self.rfile.readline(), 16):
            body += self.rfile.read(size)
            self.rfile.readline()
        self.rfile.readline()
        return body

    def handle_request(self):
        body = self.read_body()
        path, _, query = self.path.partition("?")
        auth = self.headers.get_all("Authorization") or []
        self.server.requests.append((self.command, path, auth))
        if auth != [f"Bearer {self.server.token}"]:
            return self.reply(401, b"Unauthorized", headers=[
                ("WWW-Authenticate", 'Basic realm="Forgejo"')])
        if "/info/lfs/" in path:
            return self.lfs(path, body, auth[0])
        self.git(path, query, body)

    do_GET = do_POST = do_PUT = handle_request

    def lfs(self, path, body, auth):
        objects = self.server.objects
        name = path.rpartition("/")[2]
        if path.endswith("/objects/batch"):
            batch = json.loads(body)
            base = self.server.url + path.removesuffix("/objects/batch")

            def action(kind, oid):
                return {"href": f"{base}/{kind}/{oid}",
                        "header": {"Authorization": auth}}

            replies = []
            for obj in batch["objects"]:
                oid = obj["oid"]
                if batch["operation"] == "download":
                    actions = {"download": action("objects", oid)}
                else:
                    actions = {"upload": action("objects", oid),
                               "verify": action("verify", oid)}
                replies.append(obj | {"actions": actions})
            return self.reply(
                200, json.dumps({"transfer": "basic", "objects": replies}).encode(),
                "application/vnd.git-lfs+json")
        if "/info/lfs/objects/" in path and self.command == "PUT":
            objects[name] = body
            return self.reply(200)
        if "/info/lfs/objects/" in path and name in objects:
            return self.reply(200, objects[name], "application/octet-stream")
        if "/info/lfs/verify/" in path and name in objects:
            return self.reply(200)
        # Includes the locking API; git-lfs then asks for the token again.
        self.reply(404)

    def git(self, path, query, body):
        out = subprocess.run(
            [HOST_GIT, "http-backend"], input=body, capture_output=True,
            env={"PATH": os.environ["PATH"], "GIT_PROJECT_ROOT": self.server.repos,
                 "GIT_HTTP_EXPORT_ALL": "1", "REMOTE_USER": "paseo",
                 "GIT_CONFIG_NOSYSTEM": "1",
                 "REQUEST_METHOD": self.command, "PATH_INFO": path,
                 "QUERY_STRING": query,
                 "CONTENT_TYPE": self.headers.get("Content-Type", ""),
                 "CONTENT_LENGTH": str(len(body)),
                 "HTTP_CONTENT_ENCODING": self.headers.get("Content-Encoding", ""),
                 "GIT_PROTOCOL": self.headers.get("Git-Protocol", "")},
        ).stdout
        head, _, content = out.partition(b"\r\n\r\n")
        headers = dict(line.split(": ", 1) for line in head.decode().split("\r\n"))
        self.reply(int(headers.pop("Status", "200").split()[0]), content,
                   headers.pop("Content-Type", "text/plain"), headers.items())


class GitAndLfs(unittest.TestCase):
    TOKEN = "header.payload.signature"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.home = self.root / "home"
        self.bin = self.root / "bin"
        repos = self.root / "repos"
        for path in (self.home, self.bin, repos):
            path.mkdir()
        self.server = self.start_server(repos)
        self.jwt = self.root / "jwt"
        self.jwt.write_text(self.TOKEN)
        for name in ("git", "devbox-forgejo"):
            script = self.bin / name
            script.write_text((BIN / name).read_text()
                              .replace("/usr/bin/git", HOST_GIT)
                              .replace("/usr/local/bin/", f"{self.bin}/"))
            script.chmod(0o755)
        # Another credential helper and a password prompt, recording their use.
        self.used = self.root / "used"
        for name in ("other-helper", "askpass"):
            script = self.bin / name
            script.write_text(f"#!/bin/sh\necho {name} \"$1\" >>'{self.used}'\n")
            script.chmod(0o755)
        self.env = {k: v for k, v in os.environ.items()
                    if not k.startswith(("GIT_", "FORGEJO_"))}
        self.env.update(
            HOME=str(self.home), PATH=f"{self.bin}:{os.environ['PATH']}",
            FORGEJO_URL=self.server.url, FORGEJO_TOKEN_FILE=str(self.jwt),
            GIT_CONFIG_NOSYSTEM="1", GIT_ASKPASS=str(self.bin / "askpass"),
            GIT_TERMINAL_PROMPT="0", NO_PROXY="127.0.0.1",
            # Caller-supplied entries, needed for the commit and the push.
            GIT_CONFIG_COUNT="3",
            GIT_CONFIG_KEY_0="user.name", GIT_CONFIG_VALUE_0="Test",
            GIT_CONFIG_KEY_1="user.email", GIT_CONFIG_VALUE_1="test@example.test",
            GIT_CONFIG_KEY_2="credential.helper",
            GIT_CONFIG_VALUE_2=str(self.bin / "other-helper"))
        self.run_cmd("devbox-forgejo", "refresh")
        subprocess.run([HOST_GIT, "init", "-q", "--bare", "-b", "main",
                        repos / "repo.git"], check=True, env=self.env)
        self.url = f"{self.server.url}/repo.git"

    def start_server(self, repos):
        server = ForgejoServer(repos, self.TOKEN)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server

    def run_cmd(self, *args, cwd=None, ok=True, **env):
        result = subprocess.run(args, text=True, capture_output=True, timeout=60,
                                stdin=subprocess.DEVNULL,
                                env=self.env | env, cwd=cwd or self.root)
        output = result.stdout + result.stderr
        self.assertNotIn(self.server.token, output)
        if ok:
            self.assertEqual(result.returncode, 0, output)
        return result

    def make_commit(self):
        work = self.root / "work"
        self.run_cmd("git", "init", "-q", "-b", "main", work)
        (work / "file").write_text("text\n")
        self.run_cmd("git", "add", ".", cwd=work)
        self.run_cmd("git", "commit", "-qm", "test", cwd=work)
        return work

    def assert_token_not_leaked(self):
        """One header per request; no prompt, other helper or file has the token."""
        self.assertEqual({len(auth) for _, _, auth in self.server.requests}
                         - {0, 1}, set())
        self.assertFalse(self.used.exists(),
                         self.used.exists() and self.used.read_text())
        for path in self.root.rglob("*"):
            if path.is_file() and path != self.jwt:
                self.assertNotIn(self.jwt.read_bytes(), path.read_bytes(), path)

    def test_git_push_clone_fetch_and_rotation(self):
        work = self.make_commit()
        self.run_cmd("git", "push", self.url, "main", cwd=work)
        clone = self.root / "clone"
        self.run_cmd("git", "clone", "-q", self.url, clone)
        self.assertEqual((clone / "file").read_text(), "text\n")
        self.server.token = "header.rotated.signature"
        self.jwt.write_text(self.server.token)
        self.run_cmd("git", "fetch", cwd=clone)
        self.assertIn("refs/heads/main",
                      self.run_cmd("git", "ls-remote", self.url).stdout)
        self.assert_token_not_leaked()

    def test_rejected_token_fails_without_prompting(self):
        self.server.token = "header.other.signature"
        result = self.run_cmd("git", "ls-remote", self.url, ok=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn(self.TOKEN, result.stdout + result.stderr)
        self.assert_token_not_leaked()

    def test_other_remote_does_not_get_token(self):
        other = self.start_server(self.root / "repos")
        self.run_cmd("git", "ls-remote", f"{other.url}/repo.git", ok=False)
        self.assertEqual([auth for _, _, auth in other.requests if auth], [])
        # Its helpers and prompts still work as without the wrapper.
        self.assertIn("other-helper get", self.used.read_text())
        self.assertIn("askpass", self.used.read_text())

    def make_lfs_commit(self, *contents):
        work = self.make_commit()
        self.run_cmd("git", "lfs", "install", "--local", cwd=work)
        self.run_cmd("git", "lfs", "track", "*.bin", cwd=work)
        for i, data in enumerate(contents):
            (work / f"{i}.bin").write_bytes(data)
        self.run_cmd("git", "add", ".", cwd=work)
        self.run_cmd("git", "commit", "-qm", "lfs", cwd=work)
        self.run_cmd("git", "remote", "add", "origin", self.url, cwd=work)
        return work

    @unittest.skipUnless(shutil.which("git-lfs"), "git-lfs is not installed")
    def test_lfs_stops_when_token_is_rejected(self):
        work = self.make_lfs_commit(b"data\0")
        self.server.token = "header.other.signature"
        # git-lfs 3.7.1 retries forever without the helper's request count;
        # other versions may give up first. run_cmd fails the test on a hang.
        result = self.run_cmd("git", "lfs", "push", "origin", "main",
                              cwd=work, ok=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn(self.TOKEN, result.stdout + result.stderr)
        self.assert_token_not_leaked()

    @unittest.skipUnless(shutil.which("git-lfs"), "git-lfs is not installed")
    def test_lfs_upload_verify_and_download_send_one_authorization_header(self):
        # Enough for two batches of 100.
        contents = [b"%d\0" % i for i in range(101)]
        work = self.make_lfs_commit(*contents)
        self.run_cmd("git", "push", "origin", "main", cwd=work)
        oids = {hashlib.sha256(data).hexdigest(): data for data in contents}
        self.assertEqual(self.server.objects, oids)

        clone = self.root / "clone"
        self.run_cmd("git", "clone", "-q", self.url, clone)
        self.run_cmd("git", "lfs", "install", "--local", cwd=clone)
        self.run_cmd("git", "lfs", "pull", cwd=clone)
        self.run_cmd("git", "lfs", "fsck", cwd=clone)
        for i, data in enumerate(contents):
            self.assertEqual((clone / f"{i}.bin").read_bytes(), data)

        n = len(contents)
        transfers = [r for r in self.server.requests
                     if "/lfs/objects/" in r[1] and not r[1].endswith("/batch")
                     or "/lfs/verify/" in r[1]]
        self.assertEqual(sorted(method for method, _, _ in transfers),
                         ["GET"] * n + ["POST"] * n + ["PUT"] * n)
        for _, _, auth in transfers:
            self.assertEqual(auth, [f"Bearer {self.TOKEN}"])
        self.assert_token_not_leaked()


if __name__ == "__main__":
    unittest.main()
