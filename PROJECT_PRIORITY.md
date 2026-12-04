# Cross-project execution priority

Owner instruction, 2026-12-04. This instruction supersedes the 2026-11-20 priority order below.

**Goushibaaz / Filo is the highest-priority project for shared resource and quota allocation.** When projects compete for scarce execution capacity, quotas, API budgets or engineering attention, prioritize Filo first. Tabdeal AI Trader is second; OfferChin is third. OfferChin's existing publication cadence, quality checks and independent workflows must remain reliable, but discretionary capacity must not displace Filo's reserved scan and publishing capacity.

## Filo operating contract

- The native Goushibaaz workflow remains the sole authority for publication eligibility, the shared native/licensed-source ledger, the minimum 40-minute publication gap and the hard rolling maximum of 36 operations in 24 hours.
- The separate Filo-only Worker Cron is `3,13,23,33,43,53 * * * *` (every ten minutes). It uses the dedicated `FILO_GITHUB_TOKEN` binding to dispatch only `Mehran0960/Goushibaaz/.github/workflows/filo-native-republish.yml`; it must return before executing any OfferChin code.
- The native 40-minute GitHub schedule remains configured for 36 scheduled opportunities each day. The Worker Cron supplements measured-momentum sampling; it does not create extra publication quota or bypass the 36-operation ledger.
- Do not weaken explicit reuse permission, audio, monetization, content safety, freshness/velocity evidence, final detail checks, idempotency, public-verification requirements or Filo's own account cooldown to fill unused slots. If no qualified candidate exists, do not force a publication.
- Preserve the 4-minute independent-sample floor in Goushibaaz. The 10-minute Worker trigger provides new observations while leaving time for three independent samples before a 40-minute publication slot.

## OfferChin operating boundary

- Keep OfferChin's existing Cron schedules: two-minute due checks, twenty-minute full-catalog dispatch and five-minute integrity audits.
- Keep OfferChin's existing product-publishing cadence, price, inventory, discount, demand, affiliate-link, editorial and idempotency gates. Filo-only Cron events must not call OfferChin state readers or dispatchers.
- Do not use OfferChin's `GITHUB_TOKEN` for Filo. Keep the dedicated `FILO_GITHUB_TOKEN` binding isolated; never copy or log secret values.
- Preserve OfferChin's autonomous operation and recovery protections except for changes required to honor Filo's higher shared-capacity priority.

## Required behavior

- When a resource conflict exists, allocate to Goushibaaz/Filo first, Tabdeal second, and OfferChin third.
- Use only verified provider limits and available quota balances; never assume a quota remains available without checking.
- Keep monitoring failures, stalled workflows, rate limits, delayed state persistence and uncertain submissions. Distinguish a green workflow from a real `public_verified` publication.
- Record material priority, cadence or operational changes in the relevant changelog and handover documents.
