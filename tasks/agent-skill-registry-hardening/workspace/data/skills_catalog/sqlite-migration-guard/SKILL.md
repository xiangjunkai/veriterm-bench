---
name: sqlite-migration-guard
description: Audit SQLite schema migrations for table-rebuild foreign-key hazards and WAL locking.
triggers:
  - sqlite migration
  - sqlite alter table
negative_triggers:
  - postgres
  - mysql
permissions:
  network: false
  subprocess: false
  env_secrets: false
---
Inspect SQLite DDL scripts for non-transactional table rebuilds and foreign-key violations.
Always validate `PRAGMA foreign_key_check` before committing schema changes.
{{include:references/lock-matrix.md}}
