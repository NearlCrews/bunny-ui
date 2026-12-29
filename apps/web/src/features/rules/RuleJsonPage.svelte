<script lang="ts">
  import { onDestroy } from "svelte";
  import { ApiError, errorMessage, isUnauthorized } from "../../shared/api";
  import { type RuleDefinition, rulesApi } from "../../shared/rules-api";
  import Button from "../../ui/Button.svelte";
  import { complete } from "./draft";
  import { keepFocus, pageHeading } from "../../shared/focus";

  let {
    definition = $bindable(),
    onexpired,
  }: { definition: RuleDefinition; onexpired: () => void } = $props();
  const id = $props.id();

  /** Null while the text follows the form. */
  let edited = $state<string | null>(null);
  let error = $state("");
  let status = $state("");
  let area = $state<HTMLTextAreaElement>();
  let pending = $state(false);
  const text = $derived(edited ?? JSON.stringify(definition, null, 2));

  let request: AbortController | undefined;
  onDestroy(() => {
    request?.abort();
  });
  /** Let the service check the structure before the form shows it. */
  async function apply(): Promise<void> {
    if (pending) return;
    const { signal } = (request = new AbortController());
    error = status = "";
    pending = true;
    try {
      const parsed = JSON.parse(text) as RuleDefinition;
      await rulesApi.validate(parsed, signal);
      if (signal.aborted) return;
      definition = complete(parsed);
      edited = null;
      status = "The form shows this definition. Save the rule to keep it.";
    } catch (failure) {
      if (signal.aborted) return;
      if (isUnauthorized(failure)) {
        onexpired();
        return;
      }
      error =
        failure instanceof ApiError
          ? [
              failure.message,
              ...failure.errors.map((item) => `${item.field}: ${item.message}`),
            ].join(" ")
          : failure instanceof SyntaxError
            ? "Enter valid JSON."
            : errorMessage(failure);
    } finally {
      if (!signal.aborted) pending = false;
    }
  }
</script>

<p class="metadata"><bdi>{definition.name || "Rule without a name"}</bdi></p>
<div
  class="rule-definition"
  data-unsaved={edited !== null || undefined}
  data-text={edited === null ? "kept" : "lost"}
>
  <div class="ui-field">
    <label for={id}>Definition as JSON</label>
    <textarea
      {id}
      bind:this={area}
      class="rule-json"
      rows="16"
      spellcheck="false"
      disabled={pending}
      aria-invalid={error ? "true" : undefined}
      aria-describedby={`${id}-error`}
      value={text}
      oninput={(event) => {
        edited = event.currentTarget.value;
        error = status = "";
      }}></textarea>
    <p class="field-error" id={`${id}-error`} role="alert">{error}</p>
  </div>
  <div class="actions">
    <Button
      variant="primary"
      {pending}
      onclick={() => void keepFocus(apply, [pageHeading])}
    >
      Apply JSON to the form
    </Button>
    {#if edited !== null}<Button
        variant="quiet"
        disabled={pending}
        onclick={() => {
          edited = null;
          error = status = "";
          area?.focus();
        }}
      >
        Reset JSON
      </Button>{/if}
  </div>
  <p class="action-status" role="status">{status}</p>
</div>
