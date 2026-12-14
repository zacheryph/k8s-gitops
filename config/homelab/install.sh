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

sa_dir=/var/run/secrets/kubernetes.io/serviceaccount
for file in token ca.crt namespace; do
  if [[ ! -r "$sa_dir/$file" || ! -s "$sa_dir/$file" ]]; then
    printf 'Run this installer inside the agent pod with its service account mounted. Missing or unreadable: %s\n' "$sa_dir/$file" >&2
    exit 1
  fi
done

kubeconfig=${KUBECONFIG:-$HOME/.kube/config}
if [[ "$kubeconfig" == *:* ]]; then
  printf 'Set KUBECONFIG to a single file or unset it before installing.\n' >&2
  exit 1
fi
if [[ -L "$kubeconfig" || ( -e "$kubeconfig" && ! -f "$kubeconfig" ) ]]; then
  printf 'Expected a regular kubeconfig file at: %s\n' "$kubeconfig" >&2
  exit 1
fi

kubeconfig_dir=$(dirname -- "$kubeconfig")
mkdir -p -- "$kubeconfig_dir"
umask 077
temp_dir=$(mktemp -d -- "$kubeconfig_dir/.homelab-kubeconfig.XXXXXX")
trap 'rm -rf -- "$temp_dir"' EXIT

# The pod rotates this token. Keep a reference to its file in kubeconfig.
cat > "$temp_dir/in-cluster" <<EOF
apiVersion: v1
kind: Config
clusters:
- name: homelab-in-cluster
  cluster:
    server: https://kubernetes.default.svc
    certificate-authority: $sa_dir/ca.crt
users:
- name: homelab-in-cluster
  user:
    tokenFile: $sa_dir/token
contexts:
- name: homelab-in-cluster
  context:
    cluster: homelab-in-cluster
    user: homelab-in-cluster
    namespace: $(< "$sa_dir/namespace")
current-context: homelab-in-cluster
EOF

# The first file wins for the default context and the managed entries.
if [[ -e "$kubeconfig" ]]; then
  KUBECONFIG="$temp_dir/in-cluster:$kubeconfig" kubectl config view --raw > "$temp_dir/config"
else
  kubectl --kubeconfig "$temp_dir/in-cluster" config view --raw > "$temp_dir/config"
fi
mv -T -- "$temp_dir/config" "$kubeconfig"
printf 'Selected homelab-in-cluster in %s\n' "$kubeconfig"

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
