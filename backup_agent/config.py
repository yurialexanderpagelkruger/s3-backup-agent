from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path


@dataclass
class BackupConfig:
    """Everything the agent needs to run. Kept explicit so it can come from env or CLI."""

    bucket: str
    paths: list[Path]
    prefix: str = "backups"
    agent_name: str = "default"
    region: str = "us-east-1"
    retention_days: int = 30
    keep_last: int = 3
    dynamodb_table: str | None = None
    cloudwatch_namespace: str | None = None
    s3_endpoint_url: str | None = None
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    def backup_prefix(self) -> str:
        return f"{self.prefix.strip('/')}/agent={self.agent_name}/"

    def backup_id(self) -> str:
        return self.created_at.strftime("%Y%m%dT%H%M%SZ")
