# Affilio aggregate revenue audit

This workflow is a manual, read-only audit of the authenticated publisher panel.

- It reuses the repository's existing `AFFILIO_USER` and `AFFILIO_PASS` GitHub Actions secrets.
- It observes only the official Affilio report endpoints used by the panel.
- It requests 30-day and 90-day summaries and emits aggregate counts and totals only.
- It does not print names, publisher/media/product identifiers, raw report rows, credentials, cookies, tokens, or personal profile fields.
- It does not modify links, products, campaigns, posts, panel settings, or Cloudflare resources.
- It does not declare income earned or payable: the output is a panel snapshot and must be reconciled with finalized commission and payout semantics.

The workflow is manual-only. Run it from GitHub Actions after this branch is reviewed and merged, or dispatch it from this branch if repository permissions allow. The workflow's self-test checks the aggregation functions without accessing the panel.

Pagination requests up to 100 links per page and is capped at 10 pages per period. The panel's `total_is_capped` flag is preserved; if the reported total is capped or fewer rows are read than reported, `coverage_complete` is false and totals must be treated as partial.
