#!/bin/sh
set -eu

# Install into a dedicated container volume, never the operator's real ~/.claude.
CLAUDE_DIR="$HOME/.claude"
mkdir -p "$CLAUDE_DIR/agents" "$CLAUDE_DIR/hooks/team" "$CLAUDE_DIR/tools/koliz"
cp /opt/koliz/agents/*.md "$CLAUDE_DIR/agents/"
cp /opt/koliz/hooks/team_loop.py "$CLAUDE_DIR/hooks/team/team_loop.py"
cp /opt/koliz/tools/task_state.py "$CLAUDE_DIR/tools/koliz/task_state.py"
chmod 0755 "$CLAUDE_DIR/hooks/team/team_loop.py" "$CLAUDE_DIR/tools/koliz/task_state.py"

# Keep running after Ctrl-C/TERM reach Claude, so uncommitted work is still saved as a branch.
trap : INT TERM
status=0
claude --settings /etc/koliz/settings.json "$@" || status=$?
/usr/local/bin/koliz-snapshot /work || echo "Could not save uncommitted work." >&2
exit "$status"
