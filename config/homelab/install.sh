#!/usr/bin/env bash
set -euo pipefail

bundle_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
sources=()
destinations=()

add_link() {
  sources+=("$1")
  destinations+=("$2")
}

add_link "$bundle_dir/AGENTS.md" "$HOME/.agents/AGENTS.md"
add_link "$bundle_dir/AGENTS.md" "$HOME/.codex/AGENTS.md"
add_link "$bundle_dir/AGENTS.md" "$HOME/.claude/CLAUDE.md"

for skill in "$bundle_dir"/skills/*; do
  [[ -f "$skill/SKILL.md" ]] || continue
  for agent_dir in .agents .codex .claude; do
    add_link "$skill" "$HOME/$agent_dir/skills/${skill##*/}"
  done
done

conflict=0
for i in "${!destinations[@]}"; do
  source=${sources[i]}
  destination=${destinations[i]}
  if [[ -L "$destination" && "$destination" -ef "$source" ]]; then
    continue
  fi
  if [[ -e "$destination" || -L "$destination" ]]; then
    printf 'Existing path conflicts with the install: %s\n' "$destination" >&2
    conflict=1
  elif [[ ( -e "${destination%/*}" || -L "${destination%/*}" ) && ! -d "${destination%/*}" ]]; then
    printf 'Expected a directory at: %s\n' "${destination%/*}" >&2
    conflict=1
  fi
done
(( conflict == 0 )) || exit 1

for i in "${!destinations[@]}"; do
  source=${sources[i]}
  destination=${destinations[i]}
  if [[ -L "$destination" && "$destination" -ef "$source" ]]; then
    continue
  fi
  mkdir -p -- "${destination%/*}"
  ln -sT -- "$source" "$destination"
  printf '%s -> %s\n' "$destination" "$source"
done
