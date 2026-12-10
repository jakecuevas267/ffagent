"""Config bundle: `ffagent.yaml` and the playbooks fetched from an S3 prefix at startup, for hosts with
nothing to mount (Fargate tasks, a bare EC2 host). Set FFAGENT_BUNDLE=s3://bucket/prefix; the deploy
module uploads the bundle and grants the task or instance role read access to just that prefix.

Only two kinds of object are accepted, so a bucket can never write arbitrary files into the app:
`ffagent.yaml` and `playbook/<name>.md`."""
from __future__ import annotations

import os
import posixpath
import re
from pathlib import Path

ENV = "FFAGENT_BUNDLE"
_ALLOWED = re.compile(r"^(ffagent\.yaml|playbook/[A-Za-z0-9_.-]+\.md)$")


def parse_s3(uri: str) -> tuple[str, str]:
    if not uri.startswith("s3://"):
        raise ValueError(f"{ENV} must be an s3://bucket/prefix URI, got {uri!r}")
    bucket, _, prefix = uri[5:].partition("/")
    if not bucket:
        raise ValueError(f"{ENV} has no bucket: {uri!r}")
    return bucket, prefix.strip("/")


def _keys(client, bucket: str, prefix: str) -> list[str]:
    keys, token = [], None
    while True:
        kw = {"Bucket": bucket, "Prefix": prefix + "/" if prefix else ""}
        if token:
            kw["ContinuationToken"] = token
        r = client.list_objects_v2(**kw)
        keys += [o["Key"] for o in r.get("Contents", [])]
        token = r.get("NextContinuationToken") if r.get("IsTruncated") else None
        if not token:
            return keys


def sync(uri: str, dest: Path | str = ".", client=None) -> list[str]:
    """Download the bundle into `dest`. Returns the relative paths written; unknown objects are skipped."""
    bucket, prefix = parse_s3(uri)
    if client is None:
        import boto3  # optional dependency (the `ssm` extra)
        client = boto3.client("s3")
    dest = Path(dest)
    written = []
    for key in _keys(client, bucket, prefix):
        rel = posixpath.relpath(key, prefix) if prefix else key
        if not _ALLOWED.match(rel):
            continue
        body = client.get_object(Bucket=bucket, Key=key)["Body"].read()
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(body)
        written.append(rel)
    return written


def sync_from_env(dest: Path | str = ".") -> list[str] | None:
    """Sync when FFAGENT_BUNDLE is set; None when it is not."""
    uri = os.environ.get(ENV)
    return sync(uri, dest) if uri else None
