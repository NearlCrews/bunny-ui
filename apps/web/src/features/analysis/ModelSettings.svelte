<script lang="ts">
  import { tick } from "svelte";
  import {
    analysisApi,
    type ProviderInput,
    type SettingsView,
  } from "../../shared/analysis-api";
  import { pageHeading } from "../../shared/focus";
  import { focusInvalidControl } from "../../shared/form-validation";
  import Button from "../../ui/Button.svelte";
  import Field from "../../ui/Field.svelte";
  import { type BudgetName, budgetProblems, dollars, micros } from "./budgets";
  import ChangeResult from "./ChangeResult.svelte";
  import { money } from "./labels";
  import { providerInput } from "./provider";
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
  // An edit wins over the stored value until it is saved.
  let edited = $state<Partial<Record<BudgetName, string>>>({});
  let model = $state<string | null>(null);
  const chosen = $derived(
    view.models?.find((item) => item.id === (model ?? settings.model)),
  );
  let problems = $state<Partial<Record<BudgetName, string>>>({});
  let form = $state<HTMLFormElement>();
  const change = new SettingsChange<SettingsView>(
    (next) => onchanged(next),
    () => onexpired(),
    pageHeading,
  );
  const limits = $derived({
    run: edited.run ?? dollars(settings.budgets?.run ?? 0),
    day: edited.day ?? dollars(settings.budgets?.day ?? 0),
    month: edited.month ?? dollars(settings.budgets?.month ?? 0),
  });
  const BUDGETS: ReadonlyArray<{ id: BudgetName; label: string }> = [
    { id: "run", label: "For one question, in USD" },
    { id: "day", label: "For one day, in USD" },
    { id: "month", label: "For one month, in USD" },
  ];

  async function save(): Promise<void> {
    problems = budgetProblems(limits);
    if (Object.keys(problems).length) {
      await tick();
      focusInvalidControl(form);
      return;
    }
    const body: ProviderInput = {
      ...providerInput(settings),
      ...(model === null ? {} : { model }),
      run_limit: micros(limits.run) ?? 0,
      day_limit: micros(limits.day) ?? 0,
      month_limit: micros(limits.month) ?? 0,
    };
    if (
      await change.run(
        "settings",
        body,
        (key) => analysisApi.saveProvider(body, key),
        "Model and limits saved.",
      )
    ) {
      edited = {};
      model = null;
    }
  }
</script>

<section class="page-column" aria-labelledby="model-heading">
  <h2 id="model-heading">Model and spending limits</h2>
  <form
    class="page-column"
    novalidate
    bind:this={form}
    onsubmit={(event) => {
      event.preventDefault();
      void save();
    }}
  >
    <div class="ui-field">
      <label for="analysis-model">Model</label>
      <select
        id="analysis-model"
        name="model"
        disabled={change.working === "settings"}
        aria-describedby="analysis-model-hint"
        bind:value={
          () => model ?? settings.model ?? "", (value) => (model = value)
        }
      >
        {#each view.models ?? [] as item (item.id)}<option value={item.id}>
            {item.name}
          </option>{/each}
      </select>
      <p class="field-hint" id="analysis-model-hint">
        {#if chosen}
          {money(chosen.input_price)} to read and {money(chosen.output_price)} to
          write one million tokens, in USD, as of {chosen.checked}. A token is a
          part of a word.
        {/if}
      </p>
    </div>
    {#each BUDGETS as { id, label } (id)}<Field
        id={`analysis-limit-${id}`}
        {label}
        disabled={change.working === "settings"}
        error={problems[id] ?? ""}
        bind:value={
          () => limits[id],
          (value) => {
            edited = { ...edited, [id]: value };
            problems = { ...problems, [id]: undefined };
          }
        }
      />{/each}
    <p class="metadata">
      A question stops before it could cost more. A new one starts only if a
      whole question still fits in the day and the month. Used today: {money(
        view.spent.day ?? 0,
      )}. Days and months are counted in UTC.
    </p>
    <ChangeResult {change} />
    <div class="actions">
      <Button
        type="submit"
        pending={change.working === "settings"}
        disabled={Boolean(change.working)}
      >
        Save model and limits
      </Button>
    </div>
  </form>
</section>
