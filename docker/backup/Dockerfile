# SkoolHaus backups: pg_dump and pg_restore from the same Postgres version as the
# database, and boto3 to copy backups to an S3-compatible bucket.
FROM postgres:17
RUN apt-get update \
    && apt-get install -y --no-install-recommends python3-boto3 \
    && rm -rf /var/lib/apt/lists/*
COPY backup-once.sh backup-loop.sh restore.sh drill.sh upload.py /opt/backup/
RUN chmod +x /opt/backup/*.sh
ENTRYPOINT []
CMD ["/opt/backup/backup-loop.sh"]
