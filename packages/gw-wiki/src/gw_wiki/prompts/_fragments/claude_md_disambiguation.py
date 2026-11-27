# Rewritten from the retired plugin's "cross-tool compatibility" note: the
# project context is the workspace's own style-and-log convention under
# `<config_dir>/conventions/` (or, before re-bootstrap, its root AGENTS.md),
# never a catalogued repo's files, and the bundle has no context file of its
# own. The block's heading label names the file actually read.

CLAUDE_MD_DISAMBIGUATION = """\
**Note:** the project context above comes from the workspace's style-and-log convention (or its root `AGENTS.md` before re-bootstrap); the label in each heading names the file. It defines the workspace's style and log conventions; a repository's own `CLAUDE.md` or `AGENTS.md` does not. The wiki has no `CLAUDE.md` of its own — how its pages are structured comes from the bundle's `schema/` and `sections/` declarations, which are the authority on page shape. Where the two speak to the same thing, the declarations govern the page and the project context governs the prose.\
"""


__all__ = ["CLAUDE_MD_DISAMBIGUATION"]
