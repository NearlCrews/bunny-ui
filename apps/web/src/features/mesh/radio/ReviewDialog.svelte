<script lang="ts" generics="T extends ReviewedWrite">
  import { pageHeading } from "../../../shared/focus";
  import Button from "../../../ui/Button.svelte";
  import ConfirmDialog from "../../../ui/ConfirmDialog.svelte";
  import type { ReviewedWrite } from "../review-actions";
  import type { Review } from "./page-state.svelte";

  let {
    review,
    title,
    description,
    action,
    opener,
    blocked,
    loading = false,
    onconfirm,
  }: {
    review: Review<T>;
    title: string;
    description: string;
    action: string;
    /** Names the control that opened the dialog, in `data-review-trigger`. */
    opener: string;
    /** Why the change is not possible now. */
    blocked: string;
    loading?: boolean;
    onconfirm: () => void;
  } = $props();
</script>

{#if review.waiting}
  <div class="ui-notice">
    <p>
      BunnyUI could not confirm your last change. It may already be done. Finish
      it before you start another one.
    </p>
    <Button data-review-trigger="resume" onclick={() => review.resume()}>
      Finish the last change
    </Button>
  </div>
{/if}
<p class="field-error" role="alert">{review.open ? "" : review.error}</p>

<ConfirmDialog
  open={review.open}
  {title}
  {description}
  {action}
  variant="primary"
  pending={review.saving}
  canConfirm={!blocked && !loading}
  error={review.error || blocked}
  focusTarget={() =>
    document.querySelector<HTMLElement>(
      `[data-review-trigger="${CSS.escape(review.returnTo)}"]`,
    )}
  focusFallback={pageHeading}
  focusPending={loading}
  {onconfirm}
  oncancel={() => review.dismiss(opener)}
/>
