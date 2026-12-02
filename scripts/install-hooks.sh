#!/bin/sh
# Install the pre-commit check that keeps secrets and private details out of commits.
# Your own private words go in .git/info/private-patterns (one regular expression per line), and the paths
# of your local secret files in .git/info/secret-files. Neither file is ever committed.
set -e
top=$(git rev-parse --show-toplevel)
hook="$top/.git/hooks/pre-commit"
printf '#!/bin/sh\nexec python3 "%s/scripts/check-secrets.py"\n' "$top" > "$hook"
chmod +x "$hook"
mkdir -p "$top/.git/info"
touch "$top/.git/info/private-patterns" "$top/.git/info/secret-files"
echo "Installed $hook"
