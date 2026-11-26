from datetime import datetime, timedelta, timezone
from pathlib import Path

import boto3
import pytest
from moto import mock_aws

from backup_agent.config import BackupConfig
from backup_agent.storage import BackupAgent

BUCKET = "test-backups"


@pytest.fixture()
def aws():
    with mock_aws():
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket=BUCKET)

        dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
        dynamodb.create_table(
            TableName="backup-index",
            KeySchema=[
                {"AttributeName": "agent", "KeyType": "HASH"},
                {"AttributeName": "backup_id", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": "agent", "AttributeType": "S"},
                {"AttributeName": "backup_id", "AttributeType": "S"},
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        cloudwatch = boto3.client("cloudwatch", region_name="us-east-1")

        yield {
            "s3": s3,
            "dynamodb": dynamodb,
            "cloudwatch": cloudwatch,
        }


@pytest.fixture()
def source(tmp_path: Path) -> Path:
    folder = tmp_path / "data"
    folder.mkdir()
    (folder / "app.conf").write_text("listen 80\n", encoding="utf-8")
    (folder / "notes.txt").write_text("backup me\n", encoding="utf-8")
    nested = folder / "nested"
    nested.mkdir()
    (nested / "db.sql").write_text("select 1;\n", encoding="utf-8")
    return folder


def make_agent(aws, source, **overrides):
    config = BackupConfig(
        bucket=BUCKET,
        paths=[source],
        agent_name="test-agent",
        dynamodb_table="backup-index",
        cloudwatch_namespace="BackupAgent",
        **overrides,
    )
    return BackupAgent(
        config,
        s3_client=aws["s3"],
        dynamodb=aws["dynamodb"],
        cloudwatch=aws["cloudwatch"],
    )


def test_backup_uploads_archive_and_manifest(aws, source):
    agent = make_agent(aws, source)
    manifest = agent.backup()

    keys = [obj["Key"] for obj in aws["s3"].list_objects_v2(Bucket=BUCKET)["Contents"]]
    assert manifest.archive_key in keys
    assert any(key.endswith("manifest.json") for key in keys)
    assert len(manifest.files) == 3
    assert manifest.archive_bytes > 0
    assert len(manifest.archive_sha256) == 64


def test_list_returns_backups_newest_first(aws, source):
    old = make_agent(aws, source, created_at=datetime.now(timezone.utc) - timedelta(days=2))
    old.backup()
    new = make_agent(aws, source)
    new.backup()

    backups = new.list_backups()
    assert len(backups) == 2
    assert backups[0].created_at > backups[1].created_at


def test_verify_detects_intact_archive(aws, source):
    agent = make_agent(aws, source)
    manifest = agent.backup()
    ok, problems = agent.verify(manifest.backup_id)
    assert ok is True
    assert problems == []


def test_verify_detects_corruption(aws, source):
    agent = make_agent(aws, source)
    manifest = agent.backup()
    aws["s3"].put_object(Bucket=BUCKET, Key=manifest.archive_key, Body=b"corrupted")

    ok, problems = agent.verify(manifest.backup_id)
    assert ok is False
    assert any("checksum mismatch" in problem for problem in problems)


def test_restore_returns_original_content(aws, source, tmp_path):
    agent = make_agent(aws, source)
    manifest = agent.backup()

    destination = tmp_path / "restored"
    restored = agent.restore(manifest.backup_id, destination)

    assert sorted(restored) == ["data/app.conf", "data/nested/db.sql", "data/notes.txt"]
    assert (destination / "data" / "app.conf").read_text(encoding="utf-8") == "listen 80\n"
    assert (destination / "data" / "nested" / "db.sql").read_text(encoding="utf-8") == "select 1;\n"


def test_restore_refuses_corrupted_archive(aws, source, tmp_path):
    agent = make_agent(aws, source)
    manifest = agent.backup()
    aws["s3"].put_object(Bucket=BUCKET, Key=manifest.archive_key, Body=b"not a tarball")

    with pytest.raises(ValueError, match="checksum"):
        agent.restore(manifest.backup_id, tmp_path / "restored")


def test_retention_keeps_only_the_newest(aws, source):
    old = make_agent(
        aws, source, created_at=datetime.now(timezone.utc) - timedelta(days=10),
        retention_days=0, keep_last=1,
    )
    old.backup()
    new = make_agent(aws, source, retention_days=0, keep_last=1)
    new.backup()

    remaining = new.list_backups()
    assert len(remaining) == 1
    assert remaining[0].backup_id == new.config.backup_id()


def test_dynamodb_index_and_cloudwatch_metric(aws, source):
    agent = make_agent(aws, source)
    manifest = agent.backup()

    table = aws["dynamodb"].Table("backup-index")
    item = table.get_item(Key={"agent": "test-agent", "backup_id": manifest.backup_id})["Item"]
    assert item["files"] == 3

    metrics = aws["cloudwatch"].list_metrics(Namespace="BackupAgent")["Metrics"]
    names = {metric["MetricName"] for metric in metrics}
    assert {"BackupSizeBytes", "BackupFiles"} <= names
