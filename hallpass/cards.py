"""'Why we did this' decision cards. Owned by feat/dashboard-story.
Each body is at most two sentences."""
from __future__ import annotations

CARDS: dict[str, dict[str, str]] = {
    "secrets_in_1password": {
        "title": "🔐 Why secrets live in 1Password, not the prompt",
        "body": "A prompt can be stolen by injection; a pass can't be talked into more keys.",
    },
    "passes_expire": {
        "title": "⏳ Why presents melt away after the job",
        "body": "Access that ends with the job can't be abused tomorrow.",
    },
    "passes_shrink": {
        "title": "🎁 Why a helper's present is always smaller",
        "body": "A helper can never hold more than the elf that hired it.",
    },
    "signed_approval": {
        "title": "🔏 Why the store needs Santa's seal, not the elf's word",
        "body": "Elves can be fooled; an HMAC signature minted after your tap can't be faked.",
    },
    "no_2fa_for_elves": {
        "title": "🔑 Why the elf never sees the 2FA code",
        "body": "Hall Pass logs in for it; there's nothing to leak.",
    },
    "rotate_not_revoke": {
        "title": "🎀 Why we re-wrap the key, not just take it back",
        "body": "Revoking stops the elf; rotating makes anything it already copied worthless.",
    },
    "receipts_no_secrets": {
        "title": "📜 Why Santa's logbook has no secrets",
        "body": "You can replay everything and leak nothing.",
    },
    "cascade_revoke": {
        "title": "🛷 Why one tap grounds the whole sleigh",
        "body": "Every helper's access hangs off the pass that hired it. Pull the root and every branch goes dark at once.",
    },
}


def card(card_id: str) -> dict[str, str]:
    c = CARDS[card_id]
    return {"id": card_id, "title": c["title"], "body": c["body"]}
