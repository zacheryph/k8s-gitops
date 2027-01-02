"""Run with python3 -m unittest discover -s scripts/tests -v.

Markdown rendering and the S3 client need the script's uv dependencies, so these
tests cover publishing without Markdown against an in-memory bucket.
"""
import contextlib
import datetime
import importlib.util
import io
from pathlib import Path
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[2] / "config/homelab/skills/publish/publish.py"
spec = importlib.util.spec_from_file_location("publish", SCRIPT)
publish = importlib.util.module_from_spec(spec)
spec.loader.exec_module(publish)

DAY = datetime.date(2027, 1, 1)


class MemoryBucket:
    def __init__(self):
        self.objects = {}

    def keys(self, prefix):
        return [key for key in self.objects if key.startswith(prefix)]

    def get(self, key):
        return self.objects.get(key)

    def put(self, key, body, content_type):
        self.objects[key] = body

    def delete(self, key):
        self.objects.pop(key, None)


class Publish(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.bucket = MemoryBucket()

    def site(self, *names):
        root = self.root / "site"
        for name in names:
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(path.stem)
        return root

    def push(self, path, **options):
        with contextlib.redirect_stderr(io.StringIO()):
            return publish.push(self.bucket, [path], "Home Lab", today=DAY, **options)

    def test_skips_hidden_files_and_links(self):
        root = self.site("a.txt", ".env")
        (root / "link.txt").symlink_to(root / ".env")
        publication, _, skipped = self.push(root, title="Files")
        self.assertEqual(len(skipped), 2)
        self.assertNotIn(f"{publication}/.env", self.bucket.objects)
        self.assertNotIn(f"{publication}/link.txt", self.bucket.objects)

    def test_writes_listings_and_indexes(self):
        root = self.site("a.txt", "sub/b.txt")
        publication, replaced, _ = self.push(root, title="My Files")
        self.assertEqual((publication, replaced), ("home-lab/2027-01-01-my-files", False))
        self.assertIn(b'href="sub/"', self.bucket.objects[f"{publication}/index.html"])
        self.assertIn(b'href="b.txt"', self.bucket.objects[f"{publication}/sub/index.html"])
        self.assertIn(b"My Files", self.bucket.objects["index.html"])
        self.assertIn(b'href="2027-01-01-my-files/"', self.bucket.objects["home-lab/index.html"])

    def test_republishing_drops_files_that_are_gone(self):
        root = self.site("a.txt", "b.txt")
        publication, _, _ = self.push(root, title="Files")
        (root / "b.txt").unlink()
        self.assertTrue(self.push(root, title="Files")[1])
        self.assertNotIn(f"{publication}/b.txt", self.bucket.objects)

    def test_keeps_a_front_page_it_did_not_write(self):
        self.bucket.objects["index.html"] = b"<h1>old</h1>"
        self.push(self.site("a.txt"), title="Files")
        self.assertEqual(self.bucket.objects["previous-index.html"], b"<h1>old</h1>")
        self.assertIn(b"previous-index.html", self.bucket.objects["index.html"])

    def test_refuses_to_overwrite_unknown_files(self):
        self.bucket.objects["home-lab/2027-01-01-files/x"] = b"x"
        with self.assertRaises(SystemExit):
            self.push(self.site("a.txt"), title="Files")

    def test_remove_deletes_only_that_publication(self):
        publication, _, _ = self.push(self.site("a.txt"), title="Files")
        self.bucket.objects["other"] = b"x"
        publish.remove(self.bucket, publication)
        self.assertEqual(
            sorted(self.bucket.objects),
            ["_assets/style.css", "home-lab/index.html", "index.html", "other"],
        )

    def test_pages_link_the_shared_stylesheet(self):
        publication, _, _ = self.push(self.site("a.txt", "sub/b.txt"), title="Files")
        self.assertIn("_assets/style.css", self.bucket.objects)
        for key, up in {
            "index.html": "",
            "home-lab/index.html": "../",
            f"{publication}/index.html": "../../",
            f"{publication}/sub/index.html": "../../../",
        }.items():
            self.assertIn(f'href="{up}_assets/style.css"'.encode(), self.bucket.objects[key])


if __name__ == "__main__":
    unittest.main()
