"""Server-owned settings; database credentials are never exportable config."""

from dataclasses import dataclass, field
import os


@dataclass(frozen=True)
class StudioSettings:
    database_url: str = field(repr=False)
    max_active_runs: int = 2
    pool_size: int = 4
    live_enabled: bool = False
    live_authorization: str = ""

    def __post_init__(self):
        if not self.database_url:
            raise ValueError("AGENT_HARNESS_DATABASE_URL is required")
        if self.max_active_runs < 1 or self.pool_size < 1:
            raise ValueError("Service limits must be positive")

    @classmethod
    def from_environment(cls):
        return cls(database_url=os.environ.get("AGENT_HARNESS_DATABASE_URL", ""),
                   live_enabled=os.environ.get("AGENT_HARNESS_STUDIO_LIVE_ENABLED") == "true",
                   live_authorization=os.environ.get("AGENT_HARNESS_STUDIO_LIVE_AUTHORIZATION", "").strip())
