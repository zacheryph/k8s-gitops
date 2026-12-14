# Homelab agent configuration

On the homelab host, run this from a permanent checkout of `k8s-gitops` and start a new agent session.

```sh
./config/homelab/install.sh
```

| Destination | Instructions | Skill links |
| --- | --- | --- |
| Shared | `~/.agents/AGENTS.md` | `~/.agents/skills/<name>` |
| Codex | `~/.codex/AGENTS.md` | `~/.codex/skills/<name>` |
| Claude Code | `~/.claude/CLAUDE.md` | `~/.claude/skills/<name>` |

All instruction links point to [AGENTS.md](AGENTS.md), and each skill link points to its directory under [skills/](skills/). Codex and Pi discover skills through the shared path. Codex reads the Codex instruction link, and Claude Code reads the Claude instruction link.

Changes to existing instructions and skills are available through their links after a Git update. Rerun the installer to link new skills. It checks for conflicting paths before creating links and can be run again after a successful install.

Cloning the repo on another machine leaves the bundle inactive. Installation is per user and applies across that user's projects.
