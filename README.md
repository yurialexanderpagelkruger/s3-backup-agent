# s3-backup-agent

Versioned, checksummed backups of Linux directories to **Amazon S3**, with an optional
**DynamoDB** index and **CloudWatch** metrics. Small enough to read in ten minutes, real
enough to run from cron.

![Python](https://img.shields.io/badge/Python-3.11+-3776AB?logo=python&logoColor=white)
![AWS](https://img.shields.io/badge/AWS-S3%20%7C%20DynamoDB%20%7C%20CloudWatch-FF9900?logo=amazonaws&logoColor=white)
![Tests](https://img.shields.io/badge/tests-8%20passing-brightgreen)
![License](https://img.shields.io/badge/license-MIT-blue)

![Architecture](docs/architecture.png)

## Why this exists

`rsync` to a bucket is not a backup: you cannot prove what is inside, you cannot tell whether
a file was truncated in transit, and retention is whatever happens to be there. This agent
answers three questions before anything else: **what** was backed up (manifest with a SHA-256
per file), **is it intact** (archive checksum, verified again on restore), and **when do we
delete** (retention by age with a minimum number of copies kept).

## How it works

```
  /srv/data ──▶ tar.gz ──▶ SHA-256 ──▶ s3://bucket/backups/agent=web/backup=<ts>/backup.tar.gz
                              │
                              └────────▶ manifest.json  (per-file size + sha256)
                                              │
                        ┌─────────────────────┼─────────────────────┐
                        ▼                     ▼                     ▼
                  DynamoDB index        CloudWatch metrics     retention sweep
                  (agent, backup_id)    size / file count      age + keep_last
```

Every backup lands under a deterministic prefix:

```
backups/agent=<name>/backup=<YYYYMMDDTHHMMSSZ>/
    backup.tar.gz
    manifest.json
```

## Install

```bash
python -m venv .venv
.venv\Scripts\activate        # Windows
pip install -e ".[dev]"
```

## Use

```bash
export BACKUP_BUCKET=my-backups
export BACKUP_AGENT=web-01
export AWS_REGION=us-east-1

backup-agent backup /srv/data /etc/nginx
backup-agent list
backup-agent verify 20261126T141500Z
backup-agent restore 20261126T141500Z ./restored
```

Optional integrations, both off by default:

```bash
export BACKUP_DYNAMODB_TABLE=backup-index
export BACKUP_CLOUDWATCH_NAMESPACE=BackupAgent
export BACKUP_RETENTION_DAYS=30
export BACKUP_KEEP_LAST=3
```

From cron, once a night:

```
15 3 * * * BACKUP_BUCKET=my-backups BACKUP_AGENT=web-01 backup-agent backup /srv/data
```

## Safety properties

| Property | How |
|---|---|
| Integrity | SHA-256 of the archive in the manifest; restore aborts on mismatch |
| Per-file traceability | Every file is listed with size and SHA-256 |
| Path traversal | Extraction refuses any member that resolves outside the destination |
| Accidental deletion | Retention always keeps the last `keep_last` backups |
| Restore verification | Files are re-checked for presence and size after extraction |

## Tests

```bash
pytest -q
```

```
8 passed in 6.51s
```

![Tests](docs/tests.png)

The suite runs against **moto**, so S3, DynamoDB and CloudWatch are emulated in-process: no
AWS account, no credentials, no network. It covers upload, listing, checksum verification,
corruption detection, restore with content comparison, retention, and the metrics/index
side effects.

## Layout

```
backup_agent/
  config.py     explicit configuration object
  manifest.py   manifest model + hashing helpers
  storage.py    BackupAgent: backup / list / verify / restore / retention
  cli.py        argparse entry point
tests/
  test_backup.py
```

## License

MIT
