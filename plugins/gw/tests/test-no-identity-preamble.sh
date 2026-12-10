#!/usr/bin/env bash
# The gw identity check is the SessionStart hook's job: it probes gw once per
# session and, on failure, injects `WARNING: the gw on PATH is not gw-cli …`.
# No skill may carry its own `gw util describe-surface --json` preamble; a
# skill reads that warning from its context instead of probing again.
# A line ending in `describe-surface` counts too, so a wrapped preamble cannot
# slip past by putting `--json` on the next line.
set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
PLUGIN_ROOT="${PLUGIN_ROOT_OVERRIDE:-$(cd "$SCRIPT_DIR/.." && pwd)}"
PATTERN='describe-surface( --json|[[:space:]]*$)'
HITS=0

while IFS= read -r hit; do
    [[ -z "$hit" ]] && continue
    echo "  [FAIL] ${hit#"$PLUGIN_ROOT"/}"
    HITS=$((HITS + 1))
done < <(grep -rnE -- "$PATTERN" "$PLUGIN_ROOT/skills" || true)

if [[ "$HITS" -gt 0 ]]; then
    echo "STATUS: FAILED ($HITS hit(s)) — drop the describe-surface identity preamble; the SessionStart hook probes gw once per session"
    exit 1
fi
echo "  [PASS] no skill under plugins/gw/skills runs describe-surface as an identity check"
echo "STATUS: PASSED"
