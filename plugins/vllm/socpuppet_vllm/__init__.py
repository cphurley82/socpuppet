"""🧵 socpuppet's platform plugin for vLLM: vLLM, serving from the cards.

🚧 So far it has `generate`, which serves a prompt through vLLM's Python
API: on this machine's CPU, as plain vLLM does, for the tokens the cards
must give.
"""

from __future__ import annotations


def register() -> str | None:
    """Say which platform is socpuppet's, or None: vLLM's entry point.

    The cards' platform once SOCPUPPET_CARDS says where the cards are;
    None until then, and vLLM runs as it would without the plugin.
    """
    from socpuppet_vllm.cards import told

    return "socpuppet_vllm.platform.CardPlatform" if told() else None
