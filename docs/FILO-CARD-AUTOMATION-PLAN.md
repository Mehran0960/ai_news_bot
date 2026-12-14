# Filo post-publication cards: implementation contract

## Current evidence
- Filo's native card editor is available from the video edit page, not the initial upload form.
- The editor supports two card types: `f` (follow) and `v` (video).
- Each card has `type`, `startTime` ([hours, minutes, seconds]), `data`, and `position`.
- The editor caps a video at five cards and exposes a save operation through the video edit API.
- Read-only probes confirmed the editor tab, card modal, and video selector. Controlled follow-card pilots in both Goushibaaz and OfferChin were saved and re-read successfully; Goushibaaz also has a verified type-v pilot. The bounded OfferChin scheduled automation was merged to main in PR #318; the first scheduled live card transaction has not yet been observed.

## Required execution order
1. Confirm a unique video code and verify that the video is public and active.
2. Open that exact video's edit form and verify its title and status.
3. Read the current video metadata and existing cards.
4. Store the complete edit-form model in the encrypted rollback vault and verify the backup round-trip before any write.
5. Add a follow card only if an equivalent one does not already exist.
6. Add a video card only when a relevant, public video from the same account has been positively identified.
7. Keep the card count at or below five; use non-overlapping, sensible timestamps before the final seconds of the video.
8. Save once, then reload the edit form and verify the persisted card list and all pre-existing metadata.
9. If verification fails, restore the original complete model from the verified backup and confirm restoration.
10. Record a per-video idempotency result so retries cannot create duplicates.

## Non-negotiable safety rules
- This is a post-publication enhancement, never a prerequisite for upload or publication.
- Any card-editor error is isolated and must not change a successful publication result, retry an upload, or block the next scheduled publication.
- Never edit a pending, unconfirmed, locked, or ambiguously identified video.
- Preserve title, description, category, playlist, visibility/status, comments, audience flags, download/republication settings, thumbnail, and all unrelated metadata exactly.
- Never submit a guessed or partial edit payload. The current edit API uses a full video model; read the complete model first and compare before/after.
- Unbounded writes remain disabled. The bounded scheduled rollout may modify at most one eligible target video per transaction run, and may add only missing cards within the five-card maximum. Every write requires a verified encrypted backup, exact target identity, reload verification, and rollback on verification failure.
- If the video-card selector cannot be opened or a relevant same-account video cannot be verified, omit the video card; do not choose randomly.

## Acceptance criteria
- Unit tests cover card construction, timestamp bounds, five-card limit, duplicate detection, and missing related-video behavior.
- Integration test demonstrates one follow card saved and reloaded without changing any unrelated metadata.
- A second run is idempotent.
- Injected login, selector, API, timeout, and verification failures leave publication status unchanged and do not trigger another upload.
- The production publisher's existing schedule, cadence, queue, and account-level limits remain unchanged.


## Bounded scheduled rollout — merged to main
- The existing card transaction workflow is dispatched every 30 minutes by the existing ChatGPT dispatch bridge, at a minute offset from Goushibaaz. The bridge invokes it as workflow_dispatch so the Cloudflare Vault OIDC allowlist is unchanged.
- Each run reads product Filo receipts from affilio_radar/state.json and confirmed editorial Filo receipts from editorial_delivery_history, and processes at most one eligible target video. Editorial entries are included only when destinations.filo.status == sent; manual_review, pending, retry, and unknown outcomes are excluded. The product publisher, editorial publisher, FIFO queues, channel cadence, and upload state are not modified by the card script.
- A target must have a valid project-owned Filo video code, be public according to the authenticated account's own-video list, be unlocked, and pass an exact video-code/title identity check in the edit form. Pending-review, unconfirmed, locked, and ambiguous targets are skipped.
- A follow card is added only when none exists. A type-v recommendation is added only when another public video from this same account and project passes the conservative topic-family/token match. No random related video is selected.
- Before any write, the full edit model is saved and round-trip checked in the encrypted rollback vault. The transaction verifies saved cards, prior cards, and all unrelated metadata after reload; on mismatch it restores the original model.
- Archive coverage uses a rolling window: the newest 24 project videos are checked first, followed by a rotating slice of up to 96 older records keyed by the transaction workflow run number. Older videos are not permanently excluded after the newest records are complete.
- The card task is post-publication and non-blocking. PR #318 is merged and both bridge and transaction workflows are active on main. A video awaiting Filo review is reconsidered on a later scheduled run after it becomes public/editable. The first live scheduled transaction still needs an observed run result.
