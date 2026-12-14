# OfferChin Filo post-publication cards: implementation contract

## Verified behavior
- Filo's video editor supports follow cards (type f) and related-video cards (type v), each with a type, timestamp, data object, and position. The editor allows no more than five cards per video.
- The controlled OfferChin follow-card pilot on public video QO6tdMI was saved and re-read successfully at 00:00:05. The complete edit model was backed up through the encrypted Cloudflare Vault and unrelated metadata was preserved.
- The pilot proves the native follow-card write path for one video only; it does not prove broad rollout or related-video selection.

## Automatic product-video flow (this change)
1. After a successful OfferChin Filo product-queue upload, the uploader first persists affilio_radar/state.json.
2. Only then does it non-blockingly dispatch the existing filo-card-transaction.yml workflow. Card failures cannot change the upload result, retry an upload, or stop the next Filo slot.
3. The card job reads only recent Filo records from the published ledger with a valid Filo video code and a submission time on or after 2026-12-14T00:00:00Z.
4. Each candidate is opened in the authenticated Filo account and independently checked. A write is permitted only when the exact video code matches, status_id == 1, the edit form is unlocked, and the title/form evidence matches. Submitted or pending-review state alone is never treated as public confirmation.
5. A follow card is added if none exists. For clips at least 24 seconds long, a related-video card is added only when a distinct public video from the same authenticated account passes the conservative topic match (two meaningful title tokens, or matching category plus at least one shared token). Ambiguous ties and weak matches are rejected. A follow-only save remains eligible for a later related-video retry.
6. Existing cards and metadata are preserved, no more than five cards are allowed, and a per-video idempotency ledger prevents duplicate attempts.
7. The full edit model is saved and retrieved through the encrypted Cloudflare Vault before any write. After the write, the form is re-read and verified. Failed verification attempts a full restore from the original backup.

## Scope and safeguards
- Initial automation covers the OfferChin product Filo queue recorded in affilio_radar/state.json. It does not yet include the separate editorial-video queue handled by editorial_publisher.py; those records need their own confirmed video-code ledger before they can safely be targeted.
- The initial rollout fence intentionally excludes submissions before 2026-12-14 00:00 UTC. Older videos are not mass-edited.
- Pending-review, locked, unknown, or ambiguous targets are deferred without a PUT. The worker retries deferred public checks no more often than every six hours when a later upload cycle dispatches card processing.
- Encrypted rollback backups remain in the Cloudflare Vault for seven days. The Vault enforces GitHub OIDC claims for this repository, the main branch, and this exact filo-card-transaction.yml workflow.
- No video upload, publication, deletion, product selection, Filo cadence, cross-channel schedule, audience flags, download settings, or other metadata is changed by the card workflow.

## Validation
- affilio_radar/test_filo_card_auto_apply.py covers the cutoff/status filter, conservative related-video matching, card order, and persisted-card verification.
- The auto-apply workflow runs the unit tests before touching Filo. A passing unit test is not a claim that the live workflow has already run.
- Existing publisher scheduling and the Filo-specific upload interval remain unchanged.
