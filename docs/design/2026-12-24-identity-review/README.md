# Identity review reference

Compiled application captures from owned synthetic fixtures, December 24, 2026. The identity responses and public keys are fictional. These images demonstrate the shared node-inspector treatment, not a live radio, an actual key conflict, or command-path acceptance.

- [Desktop conflict and review controls, 1440 pixels](identity-conflict-1440.png).
- [Observer evidence in the compact inspector, 320 pixels](identity-observer-320.png).

The section starts collapsed to preserve the mesh workspace. Opening it loads current identity evidence independently of the traffic window. Key trust, the selected public key, update time, conflicts, and unverified claims remain distinct. Only an administrator can prepare a decision. A separate confirmation states the effect, and the API checks the reviewed revision and idempotency key.

The workspace owns drafts and pending decisions. Switching between the docked inspector and modal sheet preserves them, including the original request key and reviewed revision after a lost response. A fresh read may show a newer server revision while the uncertain retry retains its original body. Node changes and workspace teardown end that draft's lifetime. Confirmation controls explain missing authority or a paused view and cannot submit while unavailable.

The final compiled application suite passed 158 cases as part of the complete foundation gate. These captures were refreshed from that passing fixture and visually inspected. Earlier eight-case and 54-case focused selections remain historical correction evidence. Identity checks cover keyboard opening and cancellation, focus restoration, explicit pinning, a lost response followed by a compact-layout retry, observer-only controls, 320-pixel reflow, 200% text, and accessibility scanning. The compact capture uses normal text size; the same view was also checked at 200% text. Reproduce with:

```sh
uv run --locked python scripts/test_foundation_browser.py --test-file identity.spec.ts
```

Follow the [shared design system](../system/README.md) for future controls. See the accepted M4a result for complete verification and scope.
