#!/bin/sh
set -eu

# Install into a dedicated container volume, never the operator's real ~/.claude.
CLAUDE_DIR="$HOME/.claude"
mkdir -p "$CLAUDE_DIR/agents" "$CLAUDE_DIR/hooks"
cp /opt/koliz/agents/*.md "$CLAUDE_DIR/agents/"
# The skills, and the file that the pstack ones read, in the same layout as in this repository.
mkdir -p "$CLAUDE_DIR/skills" "$CLAUDE_DIR/docs/harness"
cp -R /opt/koliz/skills/. "$CLAUDE_DIR/skills/"
cp /opt/koliz/docs/harness/claude-code.md "$CLAUDE_DIR/docs/harness/"
# The agents' hooks run from hooks/team. Link it to the image's copy, whose files are on the
# read-only root filesystem, and replace whatever an earlier session left there (the home volume persists).
# The link itself is in that writable volume: this stops leftovers and edits, not an agent that replaces it.
rm -rf "$CLAUDE_DIR/hooks/team"
ln -s /opt/koliz/hooks "$CLAUDE_DIR/hooks/team"

# The anti-cheat's fallback when its own record of the start commit is gone. It needs a commit, not the
# empty tree that run.sh passes for a repository without any.
if git -C /work rev-parse -q --verify "${KOLIZ_BASE_SHA:-}^{commit}" >/dev/null 2>&1; then
  export DD_TEST_INTEGRITY_BASE="$KOLIZ_BASE_SHA"
fi

# Keep running after Ctrl-C/TERM reach Claude, so uncommitted work is still saved as a branch.
trap : INT TERM
status=0
claude --agent koliz --settings /etc/koliz/settings.json "$@" || status=$?
/usr/local/bin/koliz-snapshot /work || echo "Could not save uncommitted work." >&2
exit "$status"
