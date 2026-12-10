#!/usr/bin/env bash
# Tests for hooks/session-start — the Graph Works-native SessionStart bootstrap.
#
# Authored fresh rather than derived from the vendored subtree's suite: the
# native plugin carries nothing upstream-derived except the attributed
# hooks/run-hook.cmd. The subtree's own tests/hooks/test-session-start.sh
# stays where it is and goes on testing the subtree's unchanged hook until
# the cutover deletes both.
set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
PLUGIN_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
HOOK="$PLUGIN_ROOT/hooks/session-start"
WRAPPER="$PLUGIN_ROOT/hooks/run-hook.cmd"
HOOKS_JSON="$PLUGIN_ROOT/hooks/hooks.json"
PLUGIN_JSON="$PLUGIN_ROOT/.claude-plugin/plugin.json"
BOOTSTRAP="$PLUGIN_ROOT/skills/using-graph-works/SKILL.md"

FAILURES=0
TEST_HOME="$(mktemp -d)"
trap 'rm -rf "$TEST_HOME"' EXIT

pass() { echo "  [PASS] $1"; }
fail() { echo "  [FAIL] $1"; FAILURES=$((FAILURES + 1)); }

# assert_shape <description> <expected-shape> <env-assignments...> -- <command...>
# Runs the hook in a scrubbed environment and validates the JSON it prints.
# EXPECT_SHAPE selects which single context field must be present, and which
# two must be absent — Claude Code reads both additional_context and
# hookSpecificOutput without deduplication, so emitting more than one
# double-injects.
assert_shape() {
    local description="$1" shape="$2"; shift 2
    local output
    if ! output="$(env -i PATH="${PATH:-}" HOME="$TEST_HOME" "$@" 2>&1)"; then
        fail "$description"
        echo "      hook exited non-zero:"
        printf '%s\n' "$output" | sed 's/^/        /'
        return
    fi
    if printf '%s' "$output" | EXPECT_SHAPE="$shape" EXPECT_PROBE="${EXPECT_PROBE:-}" node -e '
const payload = JSON.parse(require("fs").readFileSync(0, "utf8"));
const has = (o, k) => Object.prototype.hasOwnProperty.call(o, k);
const die = (m) => { console.error(m); process.exit(1); };

const shape = process.env.EXPECT_SHAPE;
const fields = { nested: "hookSpecificOutput", cursor: "additional_context", sdk: "additionalContext" };
if (!(shape in fields)) die(`unknown shape: ${shape}`);
for (const [name, key] of Object.entries(fields)) {
  if (name !== shape && has(payload, key)) die(`${shape} output also carried ${key}`);
}
if (!has(payload, fields[shape])) die(`missing ${fields[shape]}`);

let context;
if (shape === "nested") {
  const out = payload.hookSpecificOutput;
  if (!out || typeof out !== "object" || Array.isArray(out)) die("hookSpecificOutput is not an object");
  if (out.hookEventName !== "SessionStart") die(`unexpected hookEventName: ${out.hookEventName}`);
  context = out.additionalContext;
} else {
  context = payload[fields[shape]];
}
if (typeof context !== "string" || context.trim() === "") die("injected context was empty");
if (!context.includes("gw:using-graph-works")) die("context does not label the bootstrap skill");
if (!context.includes("gw work next")) die("context does not carry the bootstrap body");
if (context.includes("using-superpowers")) die("context still references using-superpowers");

// EXPECT_PROBE (optional): "none" means the gw identity probe added nothing;
// a whole "WARNING: the gw on PATH …" line is the warning itself; any other
// value is the reason the generic probe warning must carry, appended
// immediately before the closing </EXTREMELY_IMPORTANT>.
const probe = process.env.EXPECT_PROBE || "";
const marker = "WARNING: the gw on PATH";
if (probe === "none") {
  if (context.includes(marker)) die("context carries a gw probe warning on success");
} else if (probe !== "") {
  // A value that is itself a whole warning line is matched as given.
  const line = probe.startsWith(marker)
    ? probe
    : `WARNING: the gw on PATH is not gw-cli (${probe}). For this session run gw as: uv run --package gw-cli gw \u2026`;
  if (!context.endsWith(`\n\n${line}\n</EXTREMELY_IMPORTANT>`)) die(`context does not end with the probe warning: ${line}`);
}
'; then
        pass "$description"
    else
        fail "$description"
        echo "      output:"
        printf '%s\n' "$output" | sed 's/^/        /'
    fi
}

echo "native SessionStart hook tests"

# Registration shape. shell:"bash" is what makes Claude Code on Windows
# dispatch through Git Bash instead of PowerShell/cmd.exe, whose parsers break
# on the quoted command string.
if node -e '
const hooks = JSON.parse(require("fs").readFileSync(process.argv[1], "utf8"));
const entry = hooks.hooks.SessionStart[0].hooks[0];
if (hooks.hooks.SessionStart[0].matcher !== "startup|clear|compact") {
  console.error(`unexpected SessionStart matcher: ${hooks.hooks.SessionStart[0].matcher}`);
  process.exit(1);
}
if (entry.shell !== "bash") {
  console.error(`SessionStart hook shell is ${JSON.stringify(entry.shell)}, expected "bash"`);
  process.exit(1);
}
if (!/run-hook\.cmd" session-start$/.test(entry.command)) {
  console.error(`unexpected SessionStart command shape: ${entry.command}`);
  process.exit(1);
}
' "$HOOKS_JSON"; then
    pass "hooks.json registers SessionStart with shell:bash dispatch"
else
    fail "hooks.json registers SessionStart with shell:bash dispatch"
fi

if node -e '
const hooks = JSON.parse(require("fs").readFileSync(process.argv[1], "utf8"));
const entry = hooks.hooks.PreToolUse[0].hooks[0];
if (hooks.hooks.PreToolUse[0].matcher !== "Skill") {
  console.error(`unexpected PreToolUse matcher: ${hooks.hooks.PreToolUse[0].matcher}`);
  process.exit(1);
}
if (!/run-hook\.cmd" skill-doc-routing$/.test(entry.command)) {
  console.error(`unexpected PreToolUse command shape: ${entry.command}`);
  process.exit(1);
}
' "$HOOKS_JSON"; then
    pass "hooks.json registers PreToolUse Skill routing"
else
    fail "hooks.json registers PreToolUse Skill routing"
fi

if node -e '
const plugin = JSON.parse(require("fs").readFileSync(process.argv[1], "utf8"));
if (plugin.name !== "gw") {
  console.error(`unexpected plugin.json name: ${plugin.name}`);
  process.exit(1);
}
if (plugin.version !== "0.1.0") {
  console.error(`unexpected plugin.json version: ${plugin.version}`);
  process.exit(1);
}
' "$PLUGIN_JSON"; then
    pass "plugin.json parses as valid JSON with name gw and version 0.1.0"
else
    fail "plugin.json parses as valid JSON with name gw and version 0.1.0"
fi

if [[ -f "$BOOTSTRAP" ]]; then
    pass "skills/using-graph-works/SKILL.md exists"
else
    fail "skills/using-graph-works/SKILL.md exists"
fi

assert_shape "Claude Code emits nested SessionStart additionalContext" nested \
    CLAUDE_PLUGIN_ROOT="$PLUGIN_ROOT" bash "$HOOK"

assert_shape "run-hook.cmd dispatches the named session-start script" nested \
    CLAUDE_PLUGIN_ROOT="$PLUGIN_ROOT" bash "$WRAPPER" session-start

assert_shape "Cursor emits top-level additional_context only" cursor \
    CURSOR_PLUGIN_ROOT="$PLUGIN_ROOT" CLAUDE_PLUGIN_ROOT="$PLUGIN_ROOT" bash "$HOOK"

assert_shape "Copilot CLI emits top-level additionalContext only" sdk \
    COPILOT_CLI=1 CLAUDE_PLUGIN_ROOT="$PLUGIN_ROOT" bash "$HOOK"

# gw identity probe. Each case runs the hook with PATH limited to a tool dir
# (symlinks to the handful of commands the hook and the fakes need) plus, when
# the case has one, a dir holding a fake `gw` — so the host's own gw never
# answers.
TOOLBIN="$TEST_HOME/toolbin"
mkdir -p "$TOOLBIN"
for tool in bash cat dirname mktemp sleep grep rm; do
    ln -s "$(command -v "$tool")" "$TOOLBIN/$tool"
done
BASH_BIN="$TOOLBIN/bash"
# Every probe case gets this TMPDIR, so the end of the suite can check that
# no path leaves the probe's temp file behind.
PROBE_TMPDIR="$TEST_HOME/probe-tmp"
mkdir -p "$PROBE_TMPDIR"

# fake_gw <name> <body>: writes an executable `gw` into $TEST_HOME/<name>/
# and prints that dir.
fake_gw() {
    local dir="$TEST_HOME/$1"
    mkdir -p "$dir"
    printf '#!%s\n%s\n' "$BASH_BIN" "$2" >"$dir/gw"
    chmod +x "$dir/gw"
    printf '%s' "$dir"
}

# assert_probe <description> <expect> <gw-dir or ""> [extra env...]
assert_probe() {
    local description="$1" expect="$2" gwdir="$3"; shift 3
    local path="$TOOLBIN"
    [[ -n "$gwdir" ]] && path="$gwdir:$TOOLBIN"
    EXPECT_PROBE="$expect" assert_shape "$description" nested \
        PATH="$path" TMPDIR="$PROBE_TMPDIR" "$@" CLAUDE_PLUGIN_ROOT="$PLUGIN_ROOT" "$BASH_BIN" "$HOOK"
}

good_dir="$(fake_gw good 'printf '"'"'{\n  "cli": "gw-cli",\n  "version": "0.0.0"\n}\n'"'"'')"
assert_probe "probe: gw-cli identity adds no warning" none "$good_dir"

donor_dir="$(fake_gw donor 'echo "gw, version 1.2.3"')"
assert_probe "probe: foreign gw output warns unrecognized output" "unrecognized output" "$donor_dir"

assert_probe "probe: no gw on PATH warns not on PATH" "not on PATH" ""

exit3_dir="$(fake_gw exit3 'exit 3')"
assert_probe "probe: gw exiting 3 warns exited 3" "exited 3" "$exit3_dir"

older_dir="$(fake_gw older '[ "$*" = "version --json" ] && { echo "No such option: --json" >&2; exit 2; }; echo "gw 0.5.0"')"
assert_probe "probe: an older gw-cli without version --json gets the reinstall line" \
    'WARNING: the gw on PATH is an older gw-cli without `gw version --json` (exited 2). Reinstall gw-cli from graph-works; until then run gw as: uv run --package gw-cli gw …' \
    "$older_dir"

exit2_dir="$(fake_gw exit2 'echo "usage: gw [-h] command"; exit 2')"
assert_probe "probe: a foreign gw exiting 2 warns exited 2" "exited 2" "$exit2_dir"

now_ms() { node -e 'console.log(Date.now())'; }

# assert_hung_probe <description> <fake-gw-body>: the fake backgrounds a child,
# records its pid in $CHILD_PID_FILE and waits, so the test can check that the
# deadline kill reached the whole process group and that the hook stayed
# within 5 s (measured in milliseconds).
assert_hung_probe() {
    local description="$1" body="$2"
    local pid_file="$TEST_HOME/$description.pid" dir start_ms elapsed_ms child_pid
    dir="$(fake_gw "hung-$RANDOM" "$body")"
    start_ms="$(now_ms)"
    assert_probe "probe: $description warns timed out" "timed out" "$dir" \
        CHILD_PID_FILE="$pid_file"
    elapsed_ms=$(( $(now_ms) - start_ms ))
    if [[ "$elapsed_ms" -lt 5000 ]]; then
        pass "probe: $description hook finishes in under 5 s (${elapsed_ms} ms)"
    else
        fail "probe: $description hook finishes in under 5 s (${elapsed_ms} ms)"
    fi
    child_pid="$(cat "$pid_file" 2>/dev/null || true)"
    if [[ -n "$child_pid" ]] && ! kill -0 "$child_pid" 2>/dev/null; then
        pass "probe: $description leaves no process behind"
    else
        fail "probe: $description leaves no process behind (pid '${child_pid}')"
        [[ -n "$child_pid" ]] && kill -KILL "$child_pid" 2>/dev/null
    fi
}

assert_hung_probe "hung gw" 'sleep 10 & echo $! >"$CHILD_PID_FILE"; wait'
assert_hung_probe "TERM-ignoring gw" \
    'trap "" TERM; sleep 10 & echo $! >"$CHILD_PID_FILE"; wait'

if [[ -z "$(ls -A "$PROBE_TMPDIR")" ]]; then
    pass "probe: no probe case leaves its temp file behind"
else
    fail "probe: no probe case leaves its temp file behind ($(ls -A "$PROBE_TMPDIR"))"
fi

if [[ "$FAILURES" -gt 0 ]]; then
    echo "STATUS: FAILED ($FAILURES failure(s))"
    exit 1
fi

echo "STATUS: PASSED"
