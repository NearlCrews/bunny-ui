<script lang="ts">
  import { analysisApi, type SettingsView } from "../../shared/analysis-api";
  import { pageHeading } from "../../shared/focus";
  import ChangeResult from "./ChangeResult.svelte";
  import KeyForm from "./KeyForm.svelte";
  import { money } from "./labels";
  import { keyState, providerInput } from "./provider";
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

  const settings = $derived(view.settings);
  const key = $derived(keyState(settings.key?.state));
  const change = new SettingsChange<SettingsView>(
    (next) => onchanged(next),
    () => onexpired(),
    pageHeading,
  );

  function turn(enabled: boolean): void {
    const body = { ...providerInput(settings), enabled };
    void change.run(
      "enable",
      body,
      (request) => analysisApi.saveProvider(body, request),
      enabled ? "Questions are on." : "Questions are off.",
    );
  }
</script>

<section class="page-column" aria-labelledby="questions-heading">
  <h2 id="questions-heading">Questions</h2>
  <p>
    OpenRouter is a paid service that runs AI models. It gets what you type,
    earlier answers, and calculated facts. BunnyUI adds no messages, exact
    positions, or radio names.
  </p>
  {#if key.stored}
    <label class="ui-switch">
      <span>
        <strong>Answer questions with AI</strong>
        <span class="metadata">
          {settings.key?.state === "unchecked"
            ? "BunnyUI is checking the key."
            : `${money(view.spent.month ?? 0)} of ${money(settings.budgets?.month ?? 0)} used this month.`}
        </span>
      </span>
      <input
        type="checkbox"
        role="switch"
        checked={settings.enabled ?? false}
        aria-busy={change.working === "enable" || undefined}
        onchange={({ currentTarget }) => {
          const on = currentTarget.checked;
          // The switch follows the server.
          currentTarget.checked = !on;
          turn(on);
        }}
      />
    </label>
  {/if}
  {#if key.problem}<p class="field-error">{key.problem}</p>{/if}
  <ChangeResult {change} />
  {#if key.needed}<KeyForm
      revision={settings.revision ?? 0}
      {change}
      primary
    />{/if}
</section>
