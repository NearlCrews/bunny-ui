<script lang="ts">
  import { analysisApi, type SettingsView } from "../../shared/analysis-api";
  import { pageHeading } from "../../shared/focus";
  import { dateTime } from "../../shared/format";
  import Button from "../../ui/Button.svelte";
  import ConfirmDialog from "../../ui/ConfirmDialog.svelte";
  import FactGrid from "../../ui/FactGrid.svelte";
  import KeyForm from "./KeyForm.svelte";
  import { money } from "./labels";
  import { keyState } from "./provider";
  import { SettingsChange } from "./settings-change.svelte";

  let {
    view,
    onchanged,
    onexpired,
  }: {
    view: SettingsView;
    /** Without a value, the stored state must be read again. */
    onchanged: (next?: SettingsView) => void;
    onexpired: () => void;
  } = $props();

  const revision = $derived(view.settings.revision ?? 0);
  const key = $derived(view.settings.key);
  const stored = $derived(keyState(key?.state));
  const facts = $derived(
    Object.entries({
      State: stored.label,
      "Limit at OpenRouter":
        key?.limit == null
          ? ""
          : [
              money(key.limit),
              key.resets && `resets ${key.resets}`,
              key.remaining != null && `${money(key.remaining)} left`,
            ]
              .filter(Boolean)
              .join(", "),
      "Works until": key?.expires_at ? dateTime(key.expires_at) : "",
      "Last checked": key?.checked_at ? dateTime(key.checked_at) : "",
    }).filter(([, value]) => value),
  );
  let deleting = $state(false);
  const change = new SettingsChange<SettingsView>(
    (next) => onchanged(next),
    () => onexpired(),
    pageHeading,
  );

  async function remove(): Promise<void> {
    if (
      await change.run(
        "delete",
        ["delete", revision],
        (request) => analysisApi.deleteKey(revision, request),
        "Key deleted.",
      )
    )
      deleting = false;
  }
</script>

<section class="page-column" aria-labelledby="key-heading">
  <h2 id="key-heading">OpenRouter key</h2>
  <FactGrid {facts} />
  <p class="field-error" role="alert">{deleting ? "" : change.error}</p>
  <p class="action-status" role="status">{change.status}</p>
  {#if stored.stored}
    {#if !stored.needed}<KeyForm {revision} {change} />{/if}
    <div class="actions">
      <Button
        variant="danger"
        disabled={Boolean(change.working)}
        onclick={() => {
          change.clear();
          deleting = true;
        }}
      >
        Delete key
      </Button>
    </div>
  {/if}
</section>

<ConfirmDialog
  open={deleting}
  title="Delete the OpenRouter key?"
  description="Questions stop until you save another key. Calculated facts and earlier answers stay. This does not revoke the key at OpenRouter."
  action="Delete key"
  pending={change.working === "delete"}
  pendingLabel="Deleting…"
  error={change.error}
  focusFallback={pageHeading}
  onconfirm={() => void remove()}
  oncancel={() => {
    change.clear();
    deleting = false;
  }}
/>
