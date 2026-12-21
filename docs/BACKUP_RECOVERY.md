# Backup and Recovery — Status

The JSON prototype has no dependable Vercel persistence or backup schedule. Vercel `/tmp` can reset and is isolated by function instance. Do not treat the preview as durable data storage.

For a PostgreSQL deployment, define encrypted point-in-time/database backups, retention, object-storage backups, recovery-point/recovery-time objectives, migration rollback strategy and run restore drills in a separate environment. No backup or restore has yet been configured or tested; no destructive data migration should be run before a verified backup exists.
