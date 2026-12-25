### SQLite DDL Transaction & Foreign-Key Rebuild Rules
- Wrap 12-step table rebuilds inside explicit `BEGIN IMMEDIATE` transactions.
- Execute `PRAGMA foreign_keys=OFF` outside the transaction before dropping shadow tables.
- Run `PRAGMA foreign_key_check` prior to final commit across all dependent child tables.
- Verify WAL checkpoint starvation thresholds when migrating tables exceeding 100k rows.
