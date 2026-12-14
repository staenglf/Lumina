"""Unique identifiers for model objects (layers, media, surfaces, effects)."""

import uuid


def new_id() -> str:
    return uuid.uuid4().hex[:12]
