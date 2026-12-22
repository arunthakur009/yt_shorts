"""YouTube publishing provider protocol."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from studio.schemas import PublishRequest, PublishResult


@runtime_checkable
class YouTubePublishingProvider(Protocol):
    """Protocol for YouTube upload providers (implemented in later stages)."""

    def publish(self, request: PublishRequest) -> PublishResult:
        """Upload an approved Short and metadata to YouTube."""
        ...
