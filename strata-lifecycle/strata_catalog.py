"""Which entries of Strata's ``/v1/models`` a Hermes turn can actually use.

Shared by both halves by path (stdlib only), so the provider list Hermes offers and the
chip's Load menu cannot disagree about what is a chat model.

Strata serves one tuned model and, when image generation is on, one image model. The
image model is listed in ``/v1/models`` with ``architecture.output_modalities: ["image"]``
and it cannot answer ``/v1/chat/completions`` -- offering it in the picker means a turn
that 400s and silently falls back to another provider. Name markers are the fallback for
builds that omit the architecture block.
"""

from __future__ import annotations

#: Substrings that mean "not a chat completion model", checked against the id.
NON_CHAT_MARKERS = (
    "embedding", "embed-", "-embed", "bge-", "e5-", "gte-", "rerank",
    "whisper", "sensevoice", "tts", "kittentts", "zonos", "vocoder",
    "stable-diffusion", "sdxl", "-image", "imagegen", "flux",
)


def is_chat_model(entry: object = None, model_id: str = "") -> bool:
    """True when a catalog entry can serve a chat completion.

    ``entry`` is the raw ``/v1/models`` item (a dict) or ``None`` when only the declared
    id is known. An entry that says it outputs something other than text wins over every
    name heuristic: Strata's own labelling is the best evidence available.
    """
    data = entry if isinstance(entry, dict) else {}
    arch = data.get("architecture")
    if isinstance(arch, dict):
        outs = arch.get("output_modalities")
        if isinstance(outs, list) and outs:
            return "text" in {str(x).lower() for x in outs}
    text = (model_id or str(data.get("id") or "")).strip().lower()
    if not text:
        return False
    for marker in NON_CHAT_MARKERS:
        if marker in text:
            return False
    return True


def chat_ids(catalog: list | None) -> list[str]:
    """Chat-capable ids from a ``/v1/models`` payload, order preserved, deduped."""
    out: list[str] = []
    for item in catalog or []:
        mid = item.get("id") if isinstance(item, dict) else None
        if not isinstance(mid, str) or not mid.strip():
            continue
        if not is_chat_model(item, mid):
            continue
        if mid not in out:
            out.append(mid)
    return out


def context_of(catalog: list | None, model_id: str = "") -> int:
    """The served window from the catalog entry, or 0 when it is not stated.

    Strata reports it under three names for the three client families (``max_model_len``
    for vLLM-shaped readers, ``context_length`` for OpenAI-shaped ones, ``limit.context``
    for llama-swap's), so read all of them before giving up.
    """
    for item in catalog or []:
        if not isinstance(item, dict):
            continue
        if model_id and item.get("id") != model_id:
            continue
        for key in ("max_model_len", "context_length", "max_context_length"):
            val = item.get(key)
            if isinstance(val, int) and not isinstance(val, bool) and val > 0:
                return val
        limit = item.get("limit")
        if isinstance(limit, dict):
            val = limit.get("context")
            if isinstance(val, int) and not isinstance(val, bool) and val > 0:
                return val
    return 0
