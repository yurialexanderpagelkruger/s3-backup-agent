import json
import tarfile
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import boto3

from .config import BackupConfig
from .manifest import Manifest, collect_files, sha256_file


class BackupAgent:
    """Uploads versioned, checksummed backups to S3 and keeps a small index."""

    def __init__(self, config: BackupConfig, s3_client=None, dynamodb=None, cloudwatch=None):
        self.config = config
        self.s3 = s3_client or boto3.client("s3", region_name=config.region,
                                            endpoint_url=config.s3_endpoint_url)
        self.dynamodb = dynamodb
        self.cloudwatch = cloudwatch

    # ---------------------------------------------------------------- backup
    def backup(self) -> Manifest:
        config = self.config
        backup_id = config.backup_id()
        base_key = f"{config.backup_prefix()}backup={backup_id}/"
        archive_key = f"{base_key}backup.tar.gz"
        manifest_key = f"{base_key}manifest.json"

        root = self._common_root()
        files = collect_files(config.paths, root=root)

        with tempfile.TemporaryDirectory() as tmp:
            archive_path = Path(tmp) / "backup.tar.gz"
            self._create_archive(archive_path, root)
            archive_bytes = archive_path.stat().st_size
            archive_sha = sha256_file(archive_path)

            manifest = Manifest(
                backup_id=backup_id,
                agent=config.agent_name,
                host=self._hostname(),
                created_at=config.created_at.isoformat(),
                archive_key=archive_key,
                archive_sha256=archive_sha,
                archive_bytes=archive_bytes,
                files=files,
            )

            self.s3.upload_file(str(archive_path), config.bucket, archive_key)
            self.s3.put_object(
                Bucket=config.bucket,
                Key=manifest_key,
                Body=manifest.to_json().encode("utf-8"),
                ContentType="application/json",
            )

        self._index(manifest)
        self._publish_metrics(manifest)
        self._apply_retention()
        return manifest

    def _common_root(self) -> Path:
        """The directory the manifest paths are relative to (keeps the top folder name)."""
        import os

        bases = [Path(raw).resolve().parent for raw in self.config.paths]
        return Path(os.path.commonpath([str(b) for b in bases]))

    def _create_archive(self, destination: Path, root: Path) -> None:
        with tarfile.open(destination, "w:gz") as tar:
            for raw in self.config.paths:
                path = Path(raw).resolve()
                tar.add(path, arcname=path.relative_to(root).as_posix(), recursive=True)

    # ------------------------------------------------------------------ list
    def list_backups(self) -> list[Manifest]:
        paginator = self.s3.get_paginator("list_objects_v2")
        manifests: list[Manifest] = []
        for page in paginator.paginate(Bucket=self.config.bucket, Prefix=self.config.backup_prefix()):
            for obj in page.get("Contents", []):
                if obj["Key"].endswith("manifest.json"):
                    body = self.s3.get_object(Bucket=self.config.bucket, Key=obj["Key"])["Body"].read()
                    manifests.append(Manifest.from_json(body.decode("utf-8")))
        return sorted(manifests, key=lambda m: m.created_at, reverse=True)

    def get_manifest(self, backup_id: str) -> Manifest:
        key = f"{self.config.backup_prefix()}backup={backup_id}/manifest.json"
        body = self.s3.get_object(Bucket=self.config.bucket, Key=key)["Body"].read()
        return Manifest.from_json(body.decode("utf-8"))

    # ---------------------------------------------------------------- verify
    def verify(self, backup_id: str) -> tuple[bool, list[str]]:
        """Download the archive and compare its hash with the manifest. No extraction."""
        manifest = self.get_manifest(backup_id)
        with tempfile.TemporaryDirectory() as tmp:
            local = Path(tmp) / "backup.tar.gz"
            self.s3.download_file(self.config.bucket, manifest.archive_key, str(local))
            actual = sha256_file(local)
        problems = []
        if actual != manifest.archive_sha256:
            problems.append(f"archive checksum mismatch: {actual} != {manifest.archive_sha256}")
        return (not problems, problems)

    # --------------------------------------------------------------- restore
    def restore(self, backup_id: str, destination: Path) -> list[str]:
        """Download, verify and extract a backup. Returns the list of restored files."""
        manifest = self.get_manifest(backup_id)
        destination.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory() as tmp:
            local = Path(tmp) / "backup.tar.gz"
            self.s3.download_file(self.config.bucket, manifest.archive_key, str(local))
            if sha256_file(local) != manifest.archive_sha256:
                raise ValueError("Archive checksum does not match the manifest; aborting restore")
            with tarfile.open(local, "r:gz") as tar:
                self._safe_extract(tar, destination)

        restored = []
        for entry in manifest.files:
            candidate = destination / entry.path
            if not candidate.exists():
                raise FileNotFoundError(f"File listed in manifest is missing after restore: {entry.path}")
            if candidate.stat().st_size != entry.size:
                raise ValueError(f"Size mismatch after restore: {entry.path}")
            restored.append(entry.path)
        return restored

    @staticmethod
    def _safe_extract(tar: tarfile.TarFile, destination: Path) -> None:
        destination = destination.resolve()
        for member in tar.getmembers():
            target = (destination / member.name).resolve()
            if not str(target).startswith(str(destination)):
                raise ValueError(f"Refusing to extract path outside destination: {member.name}")
        tar.extractall(destination)

    # ------------------------------------------------------------- internals
    def _index(self, manifest: Manifest) -> None:
        if not self.config.dynamodb_table:
            return
        table = self.dynamodb.Table(self.config.dynamodb_table)
        table.put_item(
            Item={
                "agent": manifest.agent,
                "backup_id": manifest.backup_id,
                "created_at": manifest.created_at,
                "archive_bytes": manifest.archive_bytes,
                "files": len(manifest.files),
            }
        )

    def _publish_metrics(self, manifest: Manifest) -> None:
        if not self.config.cloudwatch_namespace:
            return
        self.cloudwatch.put_metric_data(
            Namespace=self.config.cloudwatch_namespace,
            MetricData=[
                {
                    "MetricName": "BackupSizeBytes",
                    "Value": float(manifest.archive_bytes),
                    "Unit": "Bytes",
                    "Dimensions": [{"Name": "Agent", "Value": manifest.agent}],
                },
                {
                    "MetricName": "BackupFiles",
                    "Value": float(len(manifest.files)),
                    "Unit": "Count",
                    "Dimensions": [{"Name": "Agent", "Value": manifest.agent}],
                },
            ],
        )

    def _apply_retention(self) -> None:
        cutoff = datetime.now(timezone.utc) - timedelta(days=self.config.retention_days)
        manifests = self.list_backups()  # newest first
        keep = set(m.backup_id for m in manifests[: self.config.keep_last])

        for manifest in manifests:
            if manifest.backup_id in keep:
                continue
            created = datetime.fromisoformat(manifest.created_at)
            if created >= cutoff:
                continue
            prefix = f"{self.config.backup_prefix()}backup={manifest.backup_id}/"
            paginator = self.s3.get_paginator("list_objects_v2")
            for page in paginator.paginate(Bucket=self.config.bucket, Prefix=prefix):
                for obj in page.get("Contents", []):
                    self.s3.delete_object(Bucket=self.config.bucket, Key=obj["Key"])

    @staticmethod
    def _hostname() -> str:
        import socket

        return socket.gethostname()
