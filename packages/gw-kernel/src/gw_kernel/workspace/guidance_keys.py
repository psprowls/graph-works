"""The guidance settings' keys and fixed wording, shared by the catalog, the reader and the refusal.

Pure constants, imported by `manifest` (the catalog entries), `workflow_file`
(the refusal of the old scalar) and `guidance_setting` (the reader and the
`gw config set` notices), so none of them imports another to reach them.
"""

from __future__ import annotations

from typing import Final

#: Whether `gw work next` computes a guidance packet.
ENABLED_KEY: Final = "workflow.guidance.enabled"
#: Whether plan and execute ask the hosted judge; `true` is the consent in `JUDGE_CONSENT`.
JUDGE_KEY: Final = "workflow.guidance.judge"
#: The retired `on|off` scalar the two keys above replace, with no compatibility reading.
OLD_GUIDANCE_KEY: Final = "workflow.guidance"
#: The refusal for a workflow file that still holds the old scalar (D-007).
OLD_GUIDANCE_ERROR: Final = (
    "workflow.guidance: on|off was replaced by workflow.guidance.enabled (true/false); see also workflow.guidance.judge"
)

#: What turning the judge on consents to, verbatim from the rollout answer. If
#: what is sent or who receives it changes, this changes in the same code change.
JUDGE_CONSENT: Final = (
    "Sends this workspace's text to outside services. At plan and execute, `gw work next` sends the work "
    "item's title, description, tags, type and affects, its full design document, the file paths named in "
    "its plan (at execute), and the text and page title of every live claim and ADR decision about its "
    "repository. It goes to TypeSafe's Jev model through Vercel AI Gateway, billed to your "
    "`AI_GATEWAY_API_KEY`. Source files, ledger decisions and transcripts are not sent, but anything quoted "
    "in a design document is. Those companies' own terms govern what they keep."
)
#: The notice for a judge turned on while guidance is off (D-008).
JUDGE_NO_EFFECT: Final = "the judge has no effect until `workflow.guidance.enabled` is true"

__all__ = [
    "ENABLED_KEY",
    "JUDGE_CONSENT",
    "JUDGE_KEY",
    "JUDGE_NO_EFFECT",
    "OLD_GUIDANCE_ERROR",
    "OLD_GUIDANCE_KEY",
]
