#!/usr/bin/env -S uv run --quiet --script
# /// script
# requires-python = ">=3.12"
# dependencies = [
#   "boto3==1.45.11",
#   "linkify-it-py==2.2.3",
#   "markdown-it-py==4.4.0",
#   "mdit-py-plugins==0.8.0",
# ]
# ///
"""Publish files to the homelab preview bucket, rendering Markdown and indexes."""

import argparse
import datetime
import html
import json
import mimetypes
import os
import posixpath
import re
import sys
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit, urlunsplit

CONFIG_DIR = Path("/etc/publish")
META = "_publish/"
MARKER = '<meta name="generator" content="agent-publish">'
PREVIOUS = "previous-index.html"
HTML_TYPE = "text/html; charset=utf-8"

STYLE = """
:root { color-scheme: light dark; --line: #d0d7de; --soft: #f6f8fa; --dim: #656d76; --link: #0969da; }
@media (prefers-color-scheme: dark) {
  :root { --line: #30363d; --soft: #161b22; --dim: #8b949e; --link: #4493f8; }
}
body { font: 16px/1.6 system-ui, sans-serif; max-width: 56rem; margin: 0 auto; padding: 1rem 1rem 4rem; }
a { color: var(--link); text-decoration: none; } a:hover { text-decoration: underline; }
nav { color: var(--dim); font-size: .85rem; display: flex; gap: 1rem; border-bottom: 1px solid var(--line); padding-bottom: .5rem; }
pre, code { font-family: ui-monospace, monospace; font-size: .875em; background: var(--soft); border-radius: 4px; }
code { padding: .1em .3em; } pre { padding: .8rem; overflow-x: auto; } pre code { padding: 0; font-size: 1em; }
table { border-collapse: collapse; display: block; overflow-x: auto; }
th, td { border: 1px solid var(--line); padding: .3rem .7rem; text-align: left; vertical-align: top; }
blockquote { margin-left: 0; padding-left: 1rem; border-left: 3px solid var(--line); color: var(--dim); }
img { max-width: 100%; } .dim { color: var(--dim); } li.task-list-item { list-style: none; }
"""

TEXT_SUFFIXES = {
    ".md", ".txt", ".log", ".yaml", ".yml", ".toml", ".ini", ".conf", ".sh", ".py",
    ".ts", ".tsx", ".go", ".rs", ".diff", ".patch", ".jsonl",
}


def fail(message):
    sys.exit(f"publish: {message}")


def setting(name, default=None):
    value = os.environ.get("PUBLISH_" + name.upper().replace("-", "_"))
    if value:
        return value
    path = Path(os.environ.get("PUBLISH_CONFIG_DIR", CONFIG_DIR)) / name
    if path.is_file() and (value := path.read_text().strip()):
        return value
    if default is None:
        fail(f"missing setting '{name}': expected {path} or PUBLISH_{name.upper().replace('-', '_')}")
    return default


class Bucket:
    def __init__(self):
        import boto3
        from botocore.config import Config

        self.name = setting("bucket", "preview")
        self.client = boto3.client(
            "s3",
            endpoint_url=setting("endpoint"),
            region_name=setting("region"),
            aws_access_key_id=setting("access-key-id"),
            aws_secret_access_key=setting("secret-access-key"),
            config=Config(
                s3={"addressing_style": "path"},
                request_checksum_calculation="when_required",
                response_checksum_validation="when_required",
            ),
        )

    def keys(self, prefix):
        pages = self.client.get_paginator("list_objects_v2").paginate(Bucket=self.name, Prefix=prefix)
        return [item["Key"] for page in pages for item in page.get("Contents", [])]

    def get(self, key):
        try:
            return self.client.get_object(Bucket=self.name, Key=key)["Body"].read()
        except self.client.exceptions.NoSuchKey:
            return None

    def put(self, key, body, content_type):
        self.client.put_object(
            Bucket=self.name, Key=key, Body=body, ContentType=content_type, CacheControl="no-cache"
        )

    def delete(self, key):
        self.client.delete_object(Bucket=self.name, Key=key)


def slugify(text):
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:60].rstrip("-") or "untitled"


def content_type(name, data):
    suffix = Path(name).suffix.lower()
    if suffix in TEXT_SUFFIXES:
        return "text/plain; charset=utf-8"
    guessed = mimetypes.guess_type(name)[0]
    if guessed:
        textual = guessed.startswith("text/") or guessed in {"application/json", "application/javascript"}
        return f"{guessed}; charset=utf-8" if textual else guessed
    try:
        if b"\0" not in data:
            data.decode()
            return "text/plain; charset=utf-8"
    except UnicodeDecodeError:
        pass
    return "application/octet-stream"


def collect(paths):
    """Map publication-relative names to files, leaving out dotfiles and symlinks."""
    files, skipped = {}, []

    def add(name, path):
        if name in files:
            fail(f"two inputs are both named {name}")
        files[name] = path

    for path in map(Path, paths):
        if not path.exists():
            fail(f"no such file: {path}")
        if not path.is_dir():
            add(path.name, path)
            continue
        for root, dirs, names in os.walk(path):
            base = Path(root)
            kept = []
            for name in sorted(dirs):
                if name.startswith(".") or name == "node_modules" or (base / name).is_symlink():
                    skipped.append(str(base / name))
                else:
                    kept.append(name)
            dirs[:] = kept
            for name in sorted(names):
                item = base / name
                if name.startswith(".") or item.is_symlink() or not item.is_file():
                    skipped.append(str(item))
                else:
                    add(item.relative_to(path).as_posix(), item)
    if not files:
        fail("nothing to publish")
    return files, skipped


def page(title, body, nav=()):
    links = "".join(f'<a href="{html.escape(href)}">{html.escape(label)}</a>' for label, href in nav)
    return (
        '<!doctype html>\n<html lang="en"><head><meta charset="utf-8">'
        f'{MARKER}<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>{html.escape(title)}</title><style>{STYLE}</style></head>\n"
        f"<body>{f'<nav>{links}</nav>' if links else ''}\n{body}\n</body></html>\n"
    ).encode()


def navigation(key):
    """Links from a page inside a publication (project/publication/...) up to the indexes."""
    depth = key.count("/")
    return [("All", "../" * (depth + 2)), ("Project", "../" * (depth + 1))]


def markdown():
    from markdown_it import MarkdownIt
    from mdit_py_plugins.anchors import anchors_plugin
    from mdit_py_plugins.footnote import footnote_plugin
    from mdit_py_plugins.front_matter import front_matter_plugin
    from mdit_py_plugins.tasklists import tasklists_plugin

    parser = MarkdownIt("gfm-like", {"html": False})
    # Otherwise "README.md" in prose becomes a link to a .md domain.
    parser.linkify.set({"fuzzy_link": False})
    return (
        parser.use(front_matter_plugin)
        .use(footnote_plugin)
        .use(tasklists_plugin)
        .use(anchors_plugin, max_level=4)
    )


def relink(tokens, source, outputs):
    """Point relative links at published Markdown files to their rendered pages."""
    for token in tokens:
        if token.children:
            relink(token.children, source, outputs)
        if token.type != "link_open":
            continue
        url = urlsplit(token.attrGet("href"))
        if url.scheme or url.netloc or not url.path:
            continue
        here = posixpath.dirname(source)
        target = posixpath.normpath(posixpath.join(here, unquote(url.path)))
        if target in outputs:
            path = quote(posixpath.relpath(outputs[target], here or "."))
            token.attrSet("href", urlunsplit(url._replace(path=path)))


def first_heading(text):
    match = re.search(r"^#\s+(.+?)\s*#*\s*$", text, re.MULTILINE)
    return match.group(1) if match else None


def listing(directory, names):
    """Index page for a publication directory that has none of its own."""
    prefix = f"{directory}/" if directory else ""
    entries = set()
    for name in names:
        if name.startswith(prefix):
            head, slash, _ = name[len(prefix):].partition("/")
            entries.add(head + slash)
    items = "".join(
        f'<li><a href="{quote(entry)}">{html.escape(entry)}</a></li>'
        for entry in sorted(entries, key=lambda e: (not e.endswith("/"), e.lower()))
    )
    heading = directory or "Files"
    return page(
        heading,
        f"<h1>{html.escape(heading)}</h1><ul>{items}</ul>",
        navigation(prefix + "index.html"),
    )


def build(files, title=None):
    """Return {name: (bytes or Path, content type)} for a publication, and its title."""
    names = set(files)
    outputs = {}
    for name in sorted(files):
        if not name.lower().endswith(".md"):
            continue
        directory, base = posixpath.split(name)
        index = posixpath.join(directory, "index.html")
        is_front = len(files) == 1 or base.lower() in {"readme.md", "index.md"}
        target = index if is_front and index not in names else name[:-3] + ".html"
        if target not in names:
            outputs[name] = target
            names.add(target)

    result, headings = {}, {}
    for name, path in files.items():
        with path.open("rb") as handle:
            sample = handle.read(4096)
        result[name] = (path, content_type(name, sample.rsplit(b"\n", 1)[0] or sample))

    parser = markdown() if outputs else None
    for name, target in outputs.items():
        text = files[name].read_text(errors="replace")
        env = {}
        tokens = parser.parse(text, env)
        relink(tokens, name, outputs)
        heading = headings[target] = first_heading(text) or posixpath.basename(name)
        body = parser.renderer.render(tokens, parser.options, env)
        nav = navigation(target) + [("Source", quote(posixpath.basename(name)))]
        result[target] = (page(heading, body, nav), HTML_TYPE)

    if "index.html" not in result and len(files) == 1:
        only = next(iter(files))
        if only.lower().endswith((".html", ".htm")):
            result["index.html"] = result[only]

    directories = {""}
    for name in list(result):
        while name := posixpath.dirname(name):
            directories.add(name)
    published = list(result)
    for directory in directories:
        index = posixpath.join(directory, "index.html")
        if index not in result:
            result[index] = (listing(directory, published), HTML_TYPE)

    if not title:
        title = headings.get("index.html")
    if not title and isinstance(source := result["index.html"][0], Path):
        match = re.search(r"<title>(.*?)</title>", source.read_text(errors="replace"), re.I | re.S)
        title = match and html.unescape(match.group(1)).strip()
    return result, title


def read_meta(bucket, publication):
    data = bucket.get(f"{META}{publication}.json")
    return json.loads(data) if data else None


def write_meta(bucket, meta):
    bucket.put(f"{META}{meta['id']}.json", json.dumps(meta).encode(), "application/json")


def publications(bucket):
    found = []
    for key in bucket.keys(META):
        if key.endswith(".json") and (data := bucket.get(key)):
            found.append(json.loads(data))
    return sorted(found, key=lambda meta: meta["updated"], reverse=True)


def write_index(bucket, key, title, entries, prefix_of, nav):
    """Write a generated index, first preserving a page something else put there."""
    backup = posixpath.join(posixpath.dirname(key), PREVIOUS)
    current = bucket.get(key)
    if current is not None and MARKER.encode() not in current:
        if bucket.get(backup) is not None:
            stamp = datetime.datetime.now().strftime("%Y%m%d%H%M%S")
            bucket.put(backup.replace(".html", f"-{stamp}.html"), bucket.get(backup), HTML_TYPE)
        bucket.put(backup, current, HTML_TYPE)
        print(f"publish: kept the old {key} as {backup}", file=sys.stderr)
    rows = "".join(
        f"<tr><td>{meta['updated'][:10]}</td>"
        f'<td><a href="{quote(prefix_of(meta))}">{html.escape(meta["title"])}</a></td>'
        + ("" if "/" in key else f'<td><a href="{quote(meta["project"])}/">{html.escape(meta["project"])}</a></td>')
        + "</tr>"
        for meta in entries
    )
    columns = "<th>Updated</th><th>Title</th>" + ("" if "/" in key else "<th>Project</th>")
    body = f"<h1>{html.escape(title)}</h1>"
    body += f"<table><tr>{columns}</tr>{rows}</table>" if entries else '<p class="dim">Nothing published.</p>'
    if bucket.get(backup) is not None:
        body += f'<p><a href="{PREVIOUS}">Previous front page</a></p>'
    bucket.put(key, page(title, body, nav), HTML_TYPE)


def reindex(bucket, removed_project=None):
    entries = publications(bucket)
    projects = {meta["project"] for meta in entries} | ({removed_project} - {None})
    for project in sorted(projects):
        write_index(
            bucket,
            f"{project}/index.html",
            project,
            [meta for meta in entries if meta["project"] == project],
            lambda meta: meta["id"].split("/", 1)[1] + "/",
            [("All", "../")],
        )
    write_index(bucket, "index.html", "Published", entries, lambda meta: meta["id"] + "/", [])


def push(bucket, paths, project, title=None, update=None, today=None):
    files, skipped = collect(paths)
    result, found_title = build(files, title)
    first = Path(paths[0]).resolve()
    title = title or found_title or first.stem
    today = today or datetime.date.today()
    if update:
        publication = update.strip("/")
        meta = read_meta(bucket, publication)
        if not meta:
            fail(f"no publication '{publication}'; see 'publish.py list'")
    else:
        publication = f"{slugify(project)}/{today.isoformat()}-{slugify(title)}"
        meta = read_meta(bucket, publication)
        if not meta and bucket.keys(publication + "/"):
            fail(f"{publication}/ holds files this tool did not publish; use a different --title")

    now = datetime.datetime.now().astimezone().isoformat(timespec="seconds")
    old = set(meta["files"]) if meta else set()
    replaced = meta is not None
    meta = {
        "id": publication,
        "project": publication.split("/", 1)[0],
        "title": title,
        "created": meta["created"] if meta else now,
        "updated": now,
        "files": sorted(old | set(result)),
    }
    # Recorded before uploading, so an interrupted publish can be rerun or removed.
    write_meta(bucket, meta)
    for name, (source, kind) in result.items():
        body = source.read_bytes() if isinstance(source, Path) else source
        bucket.put(f"{publication}/{name}", body, kind)
    for name in old - set(result):
        bucket.delete(f"{publication}/{name}")
    meta["files"] = sorted(result)
    write_meta(bucket, meta)
    reindex(bucket)
    return publication, replaced, skipped


def remove(bucket, publication):
    publication = publication.strip("/")
    meta = read_meta(bucket, publication)
    if not meta:
        fail(f"no publication '{publication}'; see 'publish.py list'")
    for name in meta["files"]:
        bucket.delete(f"{publication}/{name}")
    bucket.delete(f"{META}{publication}.json")
    reindex(bucket, meta["project"])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    push_args = commands.add_parser("push", help="publish files or a directory")
    push_args.add_argument("paths", nargs="+")
    push_args.add_argument("--project", default=Path.cwd().name, help="default: current directory name")
    push_args.add_argument("--title", help="default: first heading, <title> or file name")
    push_args.add_argument("--update", metavar="ID", help="replace an existing publication")
    commands.add_parser("list", help="list publications")
    commands.add_parser("rm", help="delete a publication").add_argument("id")
    commands.add_parser("index", help="rebuild the index pages")
    args = parser.parse_args(argv)

    base = setting("base-url").rstrip("/")
    bucket = Bucket()
    if args.command == "push":
        publication, replaced, skipped = push(bucket, args.paths, args.project, args.title, args.update)
        if skipped:
            print(f"publish: skipped hidden files and links: {', '.join(skipped[:10])}", file=sys.stderr)
        print(f"{'replaced' if replaced else 'published'} {publication}")
        print(f"{base}/{quote(publication)}/")
    elif args.command == "list":
        for meta in publications(bucket):
            print(f"{meta['updated'][:10]}  {meta['id']}  {meta['title']}")
        print(f"{base}/")
    elif args.command == "rm":
        remove(bucket, args.id)
        print(f"removed {args.id}")
    else:
        reindex(bucket)
        print(f"{base}/")


if __name__ == "__main__":
    main()
