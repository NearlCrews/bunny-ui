# Storage and history

Status: implemented and verified under owned synthetic M3d acceptance, December 24, 2026.

## User task and location

Understand how much history is available, see whether storage pressure is limiting collection, set the storage limit and free-space reserve, and export supported metadata. Storage lives at `/settings/storage`, in the advanced section of Settings. It is not another primary mesh workspace. History summaries remain evidence with their time, dimensions, coverage, and finality, rather than a separate visual language.

## Shared contracts

Use the existing dark tokens, page heading, Field, Button, Notice, TableRegion, and lazy feature boundary. No new color role, font, global stylesheet, or navigation system is required. An independently navigated storage screen loads only when opened. The catalog includes deterministic normal, restricted, unavailable, and summary-only retention states without requiring a database or a radio.

Storage policy and export actions require `admin`. Read-only collection and summary health belong to `observe:read`. Every operation uses the supported API. A policy change carries its revision and a retained request identifier; an uncertain save does not silently issue a second mutation with a new identity. Policy edits do not change the fixed 90-day detail requirement. A smaller limit can restrict future detail collection, and that consequence is explained before saving when current measurements establish it. Inline previews explain the 85% raw-frame and 92% duplicate/telemetry restrictions. A modal confirms the 97% or free-reserve stop. Read-only users can open the same page without requesting policy or export APIs.

## Normal behavior

The page shows how much space is used, the limit, and `Download a copy`. The download, the history, and the exact values are in the advanced section, which shows the raw-detail availability floor, the start and end of a contiguous range of recorded final hourly and daily buckets, pending rollups, last maintenance, and explicit missing measurements. Final computation does not establish continuous observations, complete RF coverage, or the absence of gaps, losses, and late changes. Database and recovery-log bytes count toward the configured limit; free space is measured on the database volume. The first limit controls application storage, and the reserve protects free space shared with other data.

Show the actual pressure stage with text and semantic status treatment. Distinguish warning, raw-byte restriction, duplicate/optional telemetry restriction, and detail collection stopped. Show what remains available. Current-state, counter, and coverage records must not imply missing raw detail is queryable. A missing measurement is Unknown and never a zero-byte measurement. Forecasts remain unavailable until enough measured growth exists.

Policy fields say GB and mean binary gigabytes, with lossless conversion at the interface boundary, and the details show the exact bytes; the API and persistence store integer bytes. Zero is a valid free-space reserve. Existing values stay visible while refreshing. A revision conflict loads the current policy and retains the typed value. Successful save updates the displayed revision and status. An ended session preserves the same inert view and drafts until sign-in completes; sign-out clears session-owned state.

Exports identify their time range, record kind, format, and completeness. Each response is a bounded page with a continuation cursor. A page download is labeled as a page, not the complete retained dataset. Metadata exports exclude message bodies, secrets, and raw frames. CSV neutralizes spreadsheet-formula prefixes in text. Summary distinct counts are labeled non-additive across buckets, and unsupported expired-range dimensions return an explanatory error instead of an estimate.

## Interaction and failure states

Initial loading, a successful empty result, a failed request, and stale retained data are different states. A failed refresh keeps the last successful summary and its measurement time. Policy and status failures are scoped, so an unavailable probe does not erase the policy. Permission loss removes administrative actions and cancels privileged pending reads. Observation panels remain mounted while observation permission remains. A later authoritative identity refresh can restore administrative controls and retained drafts. A failed new summary query preserves the successful result and its own continuation identity; Retry remains bound to the failed query.

Inputs have visible labels, units, errors, `aria-invalid`, and first-invalid focus. Keyboard users can complete policy save, conflict recovery, and export. A self-removing action restores focus to a surviving control or heading in the same region. Shared layer dismissal and modal behavior remain authoritative. Controls wrap at 320px, keep readable text and touch targets, and honor reduced motion. Table explanations wrap outside horizontal scrolling regions, and short captions retain table names for assistive technology. Paired controls align at their top edges despite different hint and error heights. Select hints form accessible descriptions. Final buckets with later changes explicitly say that late changes were recorded.

## Acceptance evidence

Use fictional deterministic metadata and controlled time. Real-browser cases cover desktop and 320px layouts, enlarged text, keyboard completion, failed and retained refreshes, missing volume measurements, actual restrictive pressure stages, revision conflicts, uncertain retries, session expiry, read-only permissions, and bounded downloads. Verify source collection indicators remain distinct from storage and processing health. The [compiled reference](../2026-12-24-storage-history/README.md) contains controlled normal, unavailable, and restricted states before milestone 6a. The M3d result records the current verification and acceptance status.
