"""Shared reply data and retry delays for command flows."""

from dataclasses import dataclass
from typing import Optional

BACKOFF_STEPS_SECONDS = (600.0, 1800.0, 3600.0, 10800.0, 21600.0)


@dataclass(frozen=True)
class BotReply:
    message_id: object
    channel_id: object
    text: str
    reference_id: Optional[object] = None
