---
name: financial-table-reconciler
description: Reconcile extracted financial statement tables using row/column cross-foot totals and span hierarchy.
triggers:
  - financial table
  - cross-foot reconciliation
  - balance sheet totals
negative_triggers:
  - sql table
---
Use exact `Decimal` arithmetic to verify row subtotals against consolidated column totals.
