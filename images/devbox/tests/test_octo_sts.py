"""Run with python3 -m unittest discover -s images/devbox/tests -v.

Uses a local HTTP broker and fake real-gh binary; no live credentials required.
Only the image's absolute executable paths are relocated into the fixture.
"""
import http.server
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import unittest
import urllib.parse


BIN = Path(__file__).resolve().parents[1] / "rootfs/usr/local/bin"


class OctoSTS(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.requests = []
        self.status = 200
        self.response = None
        test = self

        class Broker(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                query = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                test.requests.append((query, self.headers.get("Authorization")))
                self.send_response(test.status)
                self.end_headers()
                self.wfile.write(json.dumps(
                    (test.response if test.response is not None else
                     {"token": "ghs_" + query["scope"][0]}) if test.status == 200
                    else {"message": "test rejection"}
                ).encode())

            def log_message(self, *args):
                pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Broker)
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.jwt = self.root / "jwt"
        self.jwt.write_text("test-service-account-jwt")
        self.conf = self.root / ".config/git/octo-sts.gitconfig"
        self.env = {k: v for k, v in os.environ.items()
                    if not k.startswith(("GIT_CONFIG", "GH_", "GITHUB_", "OCTO_STS_"))}
        self.env.update(HOME=str(self.root), XDG_RUNTIME_DIR=str(self.root),
                        OCTO_STS_URL=f"http://127.0.0.1:{self.server.server_port}",
                        OCTO_STS_IDENTITY="test", OCTO_STS_TOKEN_FILE=str(self.jwt),
                        GIT_TERMINAL_PROMPT="0", NO_PROXY="127.0.0.1")
        self.env["PATH"] = str(self.root) + ":" + self.env["PATH"]
        self.real = self.root / "real-gh"
        # Prints the credential it would send; "personal" means gh's own login
        # (or none). `auth token` succeeds only once a personal login exists.
        self.personal_login = self.root / "personal-login"
        self.real.write_text("#!/usr/bin/env bash\n"
                             "if [ \"${2:-}\" = git-credential ]; then\n"
                             "  cat >/dev/null; printf 'username=personal\\npassword=personal\\n'\n"
                             f"elif [ \"${{1:-}}${{2:-}}\" = authtoken ]; then\n"
                             f"  [ -e '{self.personal_login}' ] && echo personal-login-fixture\n"
                             "else printf '%s\\n' \"${GH_TOKEN:-${GITHUB_TOKEN:-personal}}\"; fi\n")
        self.real.chmod(0o755)
        self.client = self.root / "devbox-octo-sts"
        self.client.write_text((BIN / self.client.name).read_text()
                               .replace("/usr/local/bin/devbox-octo-sts", str(self.client))
                               .replace("/usr/local/libexec/gh", str(self.real)))
        self.client.chmod(0o755)
        self.gh = self.root / "gh"
        self.gh.write_text((BIN / "gh").read_text()
                           .replace("/usr/local/libexec/gh", str(self.real)))
        self.gh.chmod(0o755)

    def run_cmd(self, *args, input=None, env=None, ok=True, cwd=None):
        result = subprocess.run(args, input=input, text=True, capture_output=True,
                                env=env or self.env, cwd=cwd or self.root)
        if ok:
            self.assertEqual(result.returncode, 0, result.stderr)
        return result

    def request(self, owner="acme", host="github.com"):
        return f"protocol=https\nhost={host}\npath={owner}/repo\n\n"

    def test_cache_is_owner_scoped_private_expires_and_erases(self):
        self.assertEqual(self.run_cmd(self.client, "token", "acme/repo").stdout, "ghs_acme\n")
        self.run_cmd(self.client, "token", "acme/other")
        self.run_cmd(self.client, "token", "another/repo")
        self.assertEqual(len(self.requests), 2)
        cache = next(self.root.glob("devbox-octo-sts-*"))
        self.assertEqual(cache.stat().st_mode & 0o777, 0o700)
        self.assertEqual((cache / "acme").stat().st_mode & 0o777, 0o600)
        (cache / "acme").write_text("1 expired\n")
        self.run_cmd(self.client, "token", "acme/repo")
        self.run_cmd(self.client, "erase", input=self.request())
        self.jwt.write_text("rotated-jwt")
        self.run_cmd(self.client, "token", "acme/repo")
        self.assertEqual(len(self.requests), 4)
        self.assertEqual(self.requests[-1], ({"scope": ["acme"], "identity": ["test"]},
                                            "Bearer rotated-jwt"))

    def test_cache_isolated_between_identities(self):
        self.run_cmd(self.client, "token", "acme")
        env = self.env | {"OCTO_STS_IDENTITY": "other"}
        self.run_cmd(self.client, "token", "acme", env=env)
        self.assertEqual(len(self.requests), 2)

    def test_opaque_bearer_tokens_round_trip_through_cache_git_and_gh(self):
        self.run_cmd(self.client, "refresh")
        for index, token in enumerate(["ghs_fixture", "ghs_ab-cD.ef_GH.ij-kl",
                                       "opaque.~+/-_0123456789=="]):
            with self.subTest(token=token):
                owner = f"owner{index}"
                self.response = {"token": token}
                result = self.run_cmd(self.client, "token", owner)
                self.assertEqual(result.stdout, token + "\n")
                self.assertEqual(result.stderr, "")
                # The next calls must reuse the identical cached credential.
                result = self.run_cmd(self.client, "get", input=self.request(owner))
                self.assertIn(f"password={token}\n", result.stdout)
                self.assertEqual(self.run_cmd(self.gh, "pr", "list", "-R",
                                              f"{owner}/repo").stdout, token + "\n")
        self.assertEqual(len(self.requests), 3)

    def test_invalid_success_response_fails_closed_without_leaking_token(self):
        invalid = [{}, {"token": None}, {"token": 123}, {"token": []},
                   {"token": ""}, {"token": "sensitive fixture"},
                   {"token": "sensitive\npassword=injected"},
                   {"token": "sensitive\n"}, {"token": "sensitive\rheader"}, {"token": "sensitive\u0000"},
                   "sensitive-response", ["sensitive-response"]]
        self.run_cmd(self.client, "refresh")
        for response in invalid:
            with self.subTest(response=response):
                self.response = response
                result = self.run_cmd(self.client, "token", "acme", ok=False)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(result.stdout, "")
                self.assertIn("missing or invalid token", result.stderr)
                self.assertNotIn("sensitive", result.stderr)
                result = self.run_cmd(self.client, "get", input=self.request())
                self.assertEqual(result.stdout, "quit=true\n")
                self.assertNotIn("sensitive", result.stderr)
                result = self.run_cmd(self.gh, "pr", "list", "-R", "acme/repo", ok=False)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(result.stdout, "")
                self.assertNotIn("sensitive", result.stderr)

    def test_missing_policy_falls_through_but_errors_stop_git(self):
        self.status = 404
        result = self.run_cmd(self.client, "get", input=self.request())
        self.assertEqual(result.stdout, "")
        self.assertEqual(result.stderr, "")
        self.status = 403
        result = self.run_cmd(self.client, "get", input=self.request())
        self.assertEqual(result.stdout, "quit=true\n")
        self.assertIn("HTTP 403", result.stderr)
        self.assertEqual(self.run_cmd(self.client, "get", input=self.request(host="other.test")).stdout, "")

    def test_git_helper_precedence_and_login_shell_settings(self):
        self.run_cmd(self.client, "refresh")
        # Simulate gh auth setup-git in the persistent home.
        self.run_cmd("git", "config", "--global", "credential.https://github.com.helper",
                     "!false")
        env = {k: v for k, v in self.env.items() if not k.startswith("OCTO_STS_")}
        env.update(GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="include.path",
                   GIT_CONFIG_VALUE_0=str(self.conf))
        result = self.run_cmd("git", "credential", "fill", input=self.request(), env=env)
        self.assertIn("password=ghs_acme", result.stdout)
        self.status = 404
        result = self.run_cmd("git", "credential", "fill", input=self.request("missing"), env=env)
        self.assertIn("password=personal", result.stdout)
        self.status = 503
        result = self.run_cmd("git", "credential", "fill", input=self.request("failed"), env=env, ok=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("personal", result.stdout)
        self.jwt.unlink()
        self.run_cmd(self.client, "refresh")
        self.assertFalse(self.conf.exists())

    def test_identity_required_and_bad_owner_rejected(self):
        self.run_cmd(self.client, "refresh", env=self.env | {"OCTO_STS_IDENTITY": ""})
        self.assertFalse(self.conf.exists())
        result = self.run_cmd(self.client, "token", "../evil", ok=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.requests, [])

    def test_gh_targets_and_explicit_credentials(self):
        self.run_cmd(self.client, "refresh")
        self.run_cmd("git", "init", "-q")
        self.run_cmd("git", "remote", "add", "origin", "git@github.com:origin/repo.git")
        for args, owner in [(("pr", "list", "-R", "acme/repo"), "acme"),
                            (("pr", "list", "--repo=another/repo"), "another"),
                            (("api", "repos/apiowner/repo/pulls"), "apiowner"),
                            (("api", "repos/{owner}/{repo}/pulls"), "origin"),
                            (("repo", "clone", "clone/repo"), "clone"),
                            (("pr", "view", "https://github.com/url/repo/pull/1"), "url"),
                            (("pr", "list"), "origin")]:
            with self.subTest(args=args):
                self.assertEqual(self.run_cmd(self.gh, *args).stdout, f"ghs_{owner}\n")
        for env in [self.env | {"GH_TOKEN": "explicit"}, self.env | {"GITHUB_TOKEN": "explicit"}]:
            self.assertEqual(self.run_cmd(self.gh, "pr", "list", env=env).stdout, "explicit\n")
        for args in [("api", "user"), ("auth", "status"),
                     ("api", "--hostname", "enterprise.test", "repos/acme/repo"),
                     ("pr", "list", "-R", "https://enterprise.test/acme/repo")]:
            self.assertEqual(self.run_cmd(self.gh, *args).stdout, "personal\n")
        self.status = 404
        self.assertEqual(self.run_cmd(self.gh, "pr", "list", "-R", "missing/repo").stdout, "personal\n")
        self.status = 503
        result = self.run_cmd(self.gh, "pr", "list", "-R", "failed/repo", ok=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "")

    def test_gh_api_without_repository_uses_checkout_only_for_graphql_and_rate_limit(self):
        self.run_cmd(self.client, "refresh")
        self.run_cmd("git", "init", "-q")
        self.run_cmd("git", "remote", "add", "origin", "https://github.com/origin/repo.git")
        outside = self.root / "outside"
        outside.mkdir()
        # Keep git from finding the fixture checkout (or anything above it).
        env = self.env | {"GIT_CEILING_DIRECTORIES": str(self.root)}
        default = env | {"OCTO_STS_DEFAULT_OWNER": "default"}

        def gh(*args, cwd=None, env=env):
            return self.run_cmd(self.gh, *args, cwd=cwd, env=env).stdout

        # Paseo's pull request status queries, in a covered checkout.
        query = ("api", "graphql", "-f", "query=query PaseoBatchPullRequestStatus { viewer { login } }")
        self.assertEqual(gh(*query), "ghs_origin\n")
        self.assertEqual(gh("api", "-H", "Accept: application/json", "/graphql"), "ghs_origin\n")
        self.assertEqual(gh("api", "rate_limit"), "ghs_origin\n")
        self.assertEqual(gh("api", "--hostname", "github.com", "rate_limit?x=1"), "ghs_origin\n")
        # Outside a checkout: the default owner, else no token at all.
        self.assertEqual(gh(*query, cwd=outside, env=default), "ghs_default\n")
        requests = len(self.requests)
        self.assertEqual(gh(*query, cwd=outside), "personal\n")
        self.assertEqual(gh("api", "rate_limit", cwd=outside), "personal\n")
        # A repository path still wins over the checkout and the default owner.
        self.assertEqual(gh("api", "repos/apiowner/repo/pulls"), "ghs_apiowner\n")
        self.assertEqual(gh("api", "repos/apiowner/repo", cwd=outside, env=default),
                         "ghs_apiowner\n")
        requests += 1  # apiowner's exchange; default and origin are cached.
        # Other endpoints, other hosts and a field that merely says "graphql".
        for args in [("api", "--hostname", "github.com", "--silent", "user"),
                     ("api", "user"), ("api", "-f", "q=graphql", "search/issues"),
                     ("api", "--hostname", "enterprise.test", "graphql")]:
            with self.subTest(args=args):
                self.assertEqual(gh(*args), "personal\n")
        self.assertEqual(len(self.requests), requests)
        # A personal login answers whatever the query reaches: keep it.
        self.personal_login.touch()
        for args in [query, ("api", "rate_limit")]:
            with self.subTest(args=args, login="personal"):
                self.assertEqual(gh(*args), "personal\n")
                self.assertEqual(gh(*args, cwd=outside, env=default), "personal\n")
        self.assertEqual(gh("api", "repos/apiowner/repo"), "ghs_apiowner\n")
        self.assertEqual(len(self.requests), requests)
        self.personal_login.unlink()
        # No policy keeps gh's own behaviour; a broker failure stops gh.
        self.status = 404
        self.assertEqual(gh(*query, cwd=outside, env=env | {"OCTO_STS_DEFAULT_OWNER": "nopolicy"}),
                         "personal\n")
        self.status = 503
        result = self.run_cmd(self.gh, *query, cwd=outside, ok=False,
                              env=env | {"OCTO_STS_DEFAULT_OWNER": "failed"})
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "")


if __name__ == "__main__":
    unittest.main()
