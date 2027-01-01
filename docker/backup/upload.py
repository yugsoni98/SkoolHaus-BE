"""Copy one backup set to an S3-compatible bucket (AWS S3, R2, MinIO, Spaces).

    python3 upload.py /backups/20270101T203000Z

BACKUP_S3_BUCKET, BACKUP_S3_PREFIX, BACKUP_S3_ENDPOINT_URL (empty for AWS),
BACKUP_S3_REGION, BACKUP_S3_ACCESS_KEY_ID and BACKUP_S3_SECRET_ACCESS_KEY (empty to use
the machine's own role). Objects are stored with server-side encryption. Turn on
versioning and an object lock or lifecycle rule on the bucket, so a backup can't be
deleted or overwritten from this server.
"""

import os
import sys
from pathlib import Path

import boto3


def main(folder: str) -> None:
    env = os.environ
    bucket = env["BACKUP_S3_BUCKET"]
    prefix = env.get("BACKUP_S3_PREFIX", "").strip("/")
    client = boto3.client(
        "s3",
        endpoint_url=env.get("BACKUP_S3_ENDPOINT_URL") or None,
        region_name=env.get("BACKUP_S3_REGION") or None,
        aws_access_key_id=env.get("BACKUP_S3_ACCESS_KEY_ID") or None,
        aws_secret_access_key=env.get("BACKUP_S3_SECRET_ACCESS_KEY") or None,
    )
    src = Path(folder)
    for f in sorted(src.iterdir()):
        key = "/".join(p for p in (prefix, src.name, f.name) if p)
        client.upload_file(str(f), bucket, key, ExtraArgs={"ServerSideEncryption": "AES256"})
        print(f"[backup] uploaded {key}")


if __name__ == "__main__":
    main(sys.argv[1])
