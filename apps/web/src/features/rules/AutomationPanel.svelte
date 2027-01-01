<script lang="ts">
  import { onDestroy, type Snippet } from "svelte";
  import { errorMessage, isUnauthorized, MutationKey } from "../../shared/api";
  import { keepFocus, pageHeading } from "../../shared/focus";
  import { dateTime, pluralize } from "../../shared/format";
  import {
    type AutomationSettings,
    type RuleCatalog,
    rulesApi,
  } from "../../shared/rules-api";
  import { turnOnSending } from "../../shared/sending";
  import Advanced from "../../ui/Advanced.svelte";
  import Button from "../../ui/Button.svelte";
  import Notice from "../../ui/Notice.svelte";
  import SendingPaused from "../../ui/SendingPaused.svelte";
  import { airtime, type BudgetForm } from "./draft";

  let {
    form = $bindable(),
    settings,
    limits,
    networks,
    canCommand,
    isAdmin,
    onreload,
    onsaved,
    onexpired,
    children,
  }: {
    form: BudgetForm;
    settings: AutomationSettings;
    limits: RuleCatalog["limits"];
    networks: ReadonlyArray<{ id: string; name: string }>;
    canCommand: boolean;
    isAdmin: boolean;
    onreload: () => void;
    onsaved: (settings: AutomationSettings) => void;
    onexpired: () => void;
    /** The rules, between what stops them and how all of them are limited. */
    children: Snippet;
  } = $props();
  /** Airtime of a message with 40 characters, as the server estimates it. */
  const MESSAGE_SECONDS = 0.8;
  const uid = $props.id();
  const keys = new MutationKey();
  let saving = $state(false);
  let error = $state("");
  let status = $state("");
  let budgetResult = $state(false);
  let destroyed = false;
  const shownRadio = $derived(form.radio ?? settings.source_budget_ms / 1000);
  const shownNetwork = $derived(
    form.network ?? settings.network_budget_ms / 1000,
  );

  async function save(
    changes: Partial<{ automation_paused: boolean; accept_clock: boolean }>,
    done: string,
    budgets = false,
  ): Promise<void> {
    if (saving || (budgets && (shownRadio === "" || shownNetwork === "")))
      return;
    const body = {
      automation_paused: settings.automation_paused,
      source_budget_ms: budgets
        ? Math.round(Number(shownRadio) * 1000)
        : settings.source_budget_ms,
      network_budget_ms: budgets
        ? Math.round(Number(shownNetwork) * 1000)
        : settings.network_budget_ms,
      revision: settings.revision,
      ...changes,
    };
    saving = true;
    budgetResult = budgets;
    error = status = "";
    try {
      const next = await rulesApi.saveSettings(body, keys.forBody(body));
      if (destroyed) return;
      onsaved(next);
      keys.reset();
      if (budgets) form.radio = form.network = null;
      status = done;
    } catch (failure) {
      if (destroyed) return;
      if (isUnauthorized(failure)) onexpired();
      else error = errorMessage(failure);
    } finally {
      if (!destroyed) saving = false;
    }
  }
  onDestroy(() => {
    destroyed = true;
  });
</script>

{#snippet result()}
  <p class="action-status" role="status">{status}</p>
  <p class="field-error" role="alert">{error}</p>
{/snippet}

{#snippet needsCommand(id: string)}
  {#if !canCommand}<p class="field-hint" id={`${uid}-${id}`}>
      Only an account that can send radio commands can resume automation.
    </p>{/if}
{/snippet}

{#snippet budget(
  id: string,
  name: string,
  value: number | "",
  most: number,
  set: (value: number | "") => void,
)}
  <div class="ui-field">
    <label for={`${uid}-${id}`}>{name}</label>
    <input
      id={`${uid}-${id}`}
      type="number"
      inputmode="decimal"
      required
      min={limits.min_budget_ms / 1000}
      max={most / 1000}
      step="any"
      {value}
      disabled={saving}
      aria-describedby={`${uid}-${id}-hint`}
      oninput={({ currentTarget }) => {
        const value = currentTarget.valueAsNumber;
        set(Number.isFinite(value) ? value : "");
      }}
    />
    <p class="field-hint" id={`${uid}-${id}-hint`}>
      About {pluralize(
        Math.floor(Number(value) / MESSAGE_SECONDS),
        "short message",
      )} an hour on LongFast. From {limits.min_budget_ms / 1000} to {most /
        1000} seconds.
    </p>
  </div>
{/snippet}

{#snippet pause()}
  {const locked = $derived(settings.automation_paused && !canCommand)}
  <Button
    pending={saving}
    disabled={locked}
    aria-describedby={locked ? `${uid}-resume` : undefined}
    onclick={() =>
      void keepFocus(
        () =>
          settings.automation_paused
            ? save({ automation_paused: false }, "Automation resumed.")
            : save(
                { automation_paused: true },
                "Automation paused. Requests that waited were canceled.",
              ),
        [pageHeading],
      )}
  >
    {settings.automation_paused ? "Resume every rule" : "Pause every rule"}
  </Button>
  {#if settings.automation_paused}{@render needsCommand("resume")}{/if}
{/snippet}

{#if settings.clock_paused_at}
  <Notice title="Rules wait for the clock" tone="error">
    <p>
      The clock of this computer moved back on {dateTime(
        settings.clock_paused_at,
      )}. Check the time, then continue from the current time.
    </p>
    <Button
      pending={saving}
      disabled={!canCommand}
      aria-describedby={canCommand ? undefined : `${uid}-clock`}
      onclick={() =>
        void keepFocus(
          () => save({ accept_clock: true }, "Automation continues."),
          [pageHeading],
        )}
    >
      Continue from the current time
    </Button>
    {@render needsCommand("clock")}
  </Notice>
{/if}
{#if settings.transmissions_paused}
  <SendingPaused
    consequence="Rules run and show notices, but nothing is sent."
    canTurnOn={canCommand && isAdmin}
    onchanged={onreload}
    onturnon={() => turnOnSending(onexpired)}
  />
{/if}
{#if settings.automation_paused}
  <Notice title="Every rule is paused">{@render pause()}</Notice>
{/if}
{#if !budgetResult || !form.open}{@render result()}{/if}
{@render children()}
<Advanced
  label={settings.automation_paused
    ? "Advanced: airtime limits"
    : "Advanced: pause every rule, and airtime limits"}
  bind:open={form.open}
>
  {#if !settings.automation_paused}
    <div>{@render pause()}</div>
  {/if}
  <p class="field-hint">
    While one radio sends, the radios around it have to wait. These limits keep
    your rules from filling the channel: at a limit, rules skip what they would
    send until time is free again. What you send yourself does not count.
  </p>
  <form
    class="rule-budgets"
    data-held="/rules"
    onsubmit={(event) => {
      event.preventDefault();
      void save({}, "Limits saved.", true);
    }}
  >
    {@render budget(
      "radio",
      "Each radio may send for (seconds an hour)",
      shownRadio,
      limits.max_source_budget_ms,
      (value) => {
        form.radio = value;
      },
    )}
    {@render budget(
      "network",
      "All radios of one mesh group together (seconds an hour)",
      shownNetwork,
      limits.max_network_budget_ms,
      (value) => {
        form.network = value;
      },
    )}
    {#if budgetResult && form.open}{@render result()}{/if}
    <div class="actions">
      <Button type="submit" pending={saving}>Save limits</Button>
    </div>
  </form>
  {#each settings.usage as use (`${use.kind}:${use.id}`)}
    {const name = $derived(
      use.kind === "network"
        ? networks.find((item) => item.id === use.id)?.name
        : use.name,
    )}
    <div class="rule-usage">
      <span id={`${uid}-${use.kind}-${use.id}`}>
        {use.kind === "network" ? "Mesh group" : "Radio"}:
        <bdi>{name ?? use.id}</bdi>
      </span>
      <progress
        aria-labelledby={`${uid}-${use.kind}-${use.id}`}
        max={use.budget_ms}
        value={Math.min(use.used_ms, use.budget_ms)}
      ></progress>
      <span class="metadata">
        {airtime(use.used_ms)} of {airtime(use.budget_ms)} in the last hour
      </span>
    </div>
  {:else}<p class="metadata">Rules sent nothing in the last hour.</p>{/each}
  {#if settings.dropped_signals}
    <p class="metadata">
      Events dropped because too many waited: {settings.dropped_signals}
    </p>
  {/if}
</Advanced>
