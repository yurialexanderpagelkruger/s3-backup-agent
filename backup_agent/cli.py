import argparse
import json
import os
import sys
from pathlib import Path

from .config import BackupConfig
from .storage import BackupAgent


def _env(name: str, default: str | None = None) -> str | None:
    return os.environ.get(name, default)


def _build_agent(args) -> BackupAgent:
    bucket = args.bucket or _env("BACKUP_BUCKET")
    if not bucket:
        raise SystemExit("Missing bucket: pass --bucket or set BACKUP_BUCKET")

    config = BackupConfig(
        bucket=bucket,
        paths=[Path(p) for p in args.paths],
        prefix=args.prefix or _env("BACKUP_PREFIX", "backups"),
        agent_name=args.agent or _env("BACKUP_AGENT", "default"),
        region=args.region or _env("AWS_REGION", "us-east-1"),
        retention_days=int(args.retention_days or _env("BACKUP_RETENTION_DAYS", "30")),
        keep_last=int(args.keep_last or _env("BACKUP_KEEP_LAST", "3")),
        dynamodb_table=args.table or _env("BACKUP_DYNAMODB_TABLE"),
        cloudwatch_namespace=_env("BACKUP_CLOUDWATCH_NAMESPACE"),
        s3_endpoint_url=_env("AWS_ENDPOINT_URL"),
    )
    return BackupAgent(config)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="backup-agent",
        description="Versioned, checksummed backups of directories to Amazon S3.",
    )
    parser.add_argument("--bucket")
    parser.add_argument("--prefix")
    parser.add_argument("--agent", help="Logical name of this machine or service")
    parser.add_argument("--region")
    parser.add_argument("--retention-days", type=int)
    parser.add_argument("--keep-last", type=int)
    parser.add_argument("--table", help="Optional DynamoDB table for the backup index")

    sub = parser.add_subparsers(dest="command", required=True)

    backup_cmd = sub.add_parser("backup", help="Create and upload a backup")
    backup_cmd.add_argument("paths", nargs="+")

    list_cmd = sub.add_parser("list", help="List available backups")

    verify_cmd = sub.add_parser("verify", help="Check the archive checksum of a backup")
    verify_cmd.add_argument("backup_id")

    restore_cmd = sub.add_parser("restore", help="Download and extract a backup")
    restore_cmd.add_argument("backup_id")
    restore_cmd.add_argument("destination", type=Path)

    args = parser.parse_args(argv)

    if args.command == "backup":
        agent = _build_agent(args)
        manifest = agent.backup()
        print(
            json.dumps(
                {
                    "backup_id": manifest.backup_id,
                    "archive_key": manifest.archive_key,
                    "files": len(manifest.files),
                    "bytes": manifest.archive_bytes,
                    "sha256": manifest.archive_sha256,
                },
                indent=2,
            )
        )
        return 0

    agent = _build_agent(argparse.Namespace(paths=[], bucket=args.bucket, prefix=args.prefix,
                                           agent=args.agent, region=args.region,
                                           retention_days=args.retention_days,
                                           keep_last=args.keep_last, table=args.table))

    if args.command == "list":
        for manifest in agent.list_backups():
            print(
                f"{manifest.backup_id}  {manifest.created_at}  "
                f"{manifest.archive_bytes:>10} bytes  {len(manifest.files):>3} files  "
                f"{manifest.archive_key}"
            )
        return 0

    if args.command == "verify":
        ok, problems = agent.verify(args.backup_id)
        print("OK" if ok else "\n".join(problems))
        return 0 if ok else 1

    if args.command == "restore":
        restored = agent.restore(args.backup_id, args.destination)
        print(f"Restored {len(restored)} files to {args.destination}")
        return 0

    return 2


if __name__ == "__main__":
    sys.exit(main())
