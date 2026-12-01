#!/usr/bin/env bash
# Export the committed tree as a brand-new repository with one commit and no history.
#
#   PUBLIC_AUTHOR_NAME="Your Name" PUBLIC_AUTHOR_EMAIL="you@users.noreply.github.com" \
#     scripts/export-public.sh <dest>
#
# - Takes HEAD exactly as committed (`git archive`), so uncommitted work and anything marked
#   `export-ignore` in .gitattributes stay behind.
# - <dest> must not exist or must be empty.
# - Makes ONE commit on branch `main`; author and committer come from the two variables above.
# - Never adds a remote and never pushes. Review <dest>, then push it yourself.
set -euo pipefail

dest=${1:-}
if [ -z "$dest" ] || [ $# -ne 1 ]; then
  echo "usage: PUBLIC_AUTHOR_NAME=... PUBLIC_AUTHOR_EMAIL=... $0 <dest>" >&2
  exit 2
fi
if [ -z "${PUBLIC_AUTHOR_NAME:-}" ] || [ -z "${PUBLIC_AUTHOR_EMAIL:-}" ]; then
  echo "export-public: set PUBLIC_AUTHOR_NAME and PUBLIC_AUTHOR_EMAIL (the identity the public commit will carry)" >&2
  exit 2
fi

src=$(git -C "$(dirname "$0")" rev-parse --show-toplevel)
if [ -e "$dest" ] && [ ! -d "$dest" ]; then
  echo "export-public: $dest exists and is not a directory" >&2
  exit 1
fi
if [ -d "$dest" ] && [ -n "$(ls -A "$dest")" ]; then
  echo "export-public: $dest is not empty; refusing to export into it" >&2
  exit 1
fi
if [ -n "$(git -C "$src" status --porcelain)" ]; then
  echo "export-public: note: the working tree has uncommitted changes; only HEAD is exported" >&2
fi

mkdir -p "$dest"
dest=$(cd "$dest" && pwd)
git -C "$src" archive --format=tar HEAD | tar -x -C "$dest"

# A clean slate: ignore the exporter's global/system git config (hooks, signing, templates, identity).
export GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1
export GIT_AUTHOR_NAME="$PUBLIC_AUTHOR_NAME" GIT_AUTHOR_EMAIL="$PUBLIC_AUTHOR_EMAIL"
export GIT_COMMITTER_NAME="$PUBLIC_AUTHOR_NAME" GIT_COMMITTER_EMAIL="$PUBLIC_AUTHOR_EMAIL"
git -C "$dest" init -q -b main
git -C "$dest" add -A
git -C "$dest" commit -q -m "FPV Fleet Manager" -m "Initial public release."

echo "exported $(git -C "$src" rev-parse --short HEAD) to $dest"
git -C "$dest" log --format='  %h %an <%ae> %s'
echo "nothing was pushed; review the tree, then add a remote and push it yourself"
