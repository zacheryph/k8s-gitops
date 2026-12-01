# Login shells (bb reads the login-shell PATH to find provider CLIs): keep
# $HOME's installs ahead of the image's, matching the container's ENV PATH.
for d in /usr/local/go/bin "$HOME/go/bin" "$HOME/.cargo/bin" "$HOME/.bun/bin" "$HOME/.local/bin" "$HOME/.local/share/mise/shims"; do
  case ":$PATH:" in *":$d:"*) ;; *) PATH="$d:$PATH" ;; esac
done
export PATH
export NPM_CONFIG_PREFIX="$HOME/.local" BUN_INSTALL="$HOME/.bun" GOPATH="$HOME/go" MISE_YES=1
# GitHub App git credentials (devbox-github-app), included after ~/.gitconfig.
# `su - dev` clears the container's ENV, so set it again here.
if [ -z "${GIT_CONFIG_COUNT:-}" ]; then
  export GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=include.path \
    GIT_CONFIG_VALUE_0=/home/dev/.config/git/github-app.gitconfig
fi
