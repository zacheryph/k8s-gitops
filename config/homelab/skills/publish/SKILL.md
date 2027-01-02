---
name: publish
description: Publish Markdown, HTML, or a directory of files to the homelab preview site and return a URL the user can open. Use when asked to publish, post, share, or put something where the user can view it, and for reports, plans, research or dashboards that are easier to read in a browser than in chat.
---

# Publish to the preview site

`publish.py` sits next to this file. Call it by that path.

```sh
publish.py push report.md                    # one file; Markdown is rendered
publish.py push ./site --title "Flux triage" # a directory, relative links kept
publish.py push report.md --update <id>      # replace an earlier publication
publish.py list
publish.py rm <id>
```

`push` prints the publication's id and URL. Give the user the URL.

- `--project` groups publications and defaults to the current directory's name. Pass the project or repository name when you are in a worktree or a scratch directory.
- The id is `<project>/<date>-<title>`. Publishing the same title again that day replaces it.
- Every `.md` file becomes a `.html` page; `README.md`, `index.md` or a lone file becomes the directory's front page. Raw HTML inside Markdown is shown as text: publish an `.html` file when you need it.
- Directories without an `index.html` get a file listing. The front page, each project page and the shared stylesheet are rewritten on every push.
- Fenced code blocks are syntax highlighted when they name a language, such as ```` ```yaml ````.
- Rendered pages share `_assets/style.css`, so a style change reaches them all on the next `push` or `index`. Your own `.html` files are uploaded unchanged.
- Anyone on the home network can read the site without logging in. Never publish secrets, tokens, or decrypted configuration. Dotfiles and symlinks in a directory are skipped.
- Remove only publications you made or were asked to remove.

If settings are missing, report it: the credentials are mounted at `/etc/publish/` by `services/development/paseo.yaml`.
