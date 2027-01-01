<script lang="ts">
  import { onDestroy, tick } from "svelte";
  import {
    api,
    errorMessage,
    isUnauthorized,
    mayHaveArrived,
    MutationKey,
  } from "../../shared/api";
  import { keepFocus, pageHeading } from "../../shared/focus";
  import { focusInvalidControl } from "../../shared/form-validation";
  import { sentenceCase, timeZoneName } from "../../shared/format";
  import { permissionLabels } from "../../shared/permissions";
  import type { IssuedCredential } from "../../shared/types";
  import { parseExpiry } from "../../shared/time-input";
  import Advanced from "../../ui/Advanced.svelte";
  import Button from "../../ui/Button.svelte";
  import Field from "../../ui/Field.svelte";

  let {
    onexpired,
    oncancel,
    onmade,
    onfailed,
  }: {
    onexpired: () => void;
    oncancel: () => void;
    /** A person can leave before the answer comes. */
    onmade: (key: IssuedCredential) => void;
    /** Only after the person left. Otherwise, this page says it. */
    onfailed: (text: string) => void;
  } = $props();

  const common = ["observe:read", "messages:read", "messages:send"];
  const others = Object.keys(permissionLabels).filter(
    (scope) => !common.includes(scope),
  );

  let name = $state("");
  let scopes = $state(["observe:read"]);
  let end = $state("");
  let nameError = $state("");
  let scopesError = $state("");
  let endError = $state("");
  let error = $state("");
  let saving = $state(false);
  let form = $state<HTMLFormElement>();
  let endInput = $state<HTMLInputElement>();
  const mutation = new MutationKey();
  let left = false;
  onDestroy(() => (left = true));

  async function create(): Promise<void> {
    if (saving) return;
    const wanted = name.trim();
    error = "";
    nameError = wanted ? "" : "Enter a name.";
    if (/\p{Cc}/u.test(wanted)) nameError = "Use only letters and signs.";
    scopesError = scopes.length ? "" : "Choose at least one.";
    const until = parseExpiry(end);
    endError = endInput?.validity.badInput
      ? "Enter the full date and time, or leave it empty."
      : until.ok
        ? ""
        : until.error;
    if (nameError || scopesError || endError || !until.ok) {
      await tick();
      focusInvalidControl(form);
      return;
    }
    const body = { name: wanted, scopes, expiresAt: until.iso };
    saving = true;
    try {
      const made = await api.createCredential(
        wanted,
        scopes,
        until.iso,
        mutation.forBody(body),
      );
      onmade(made);
    } catch (failure) {
      if (left) {
        onfailed(
          mayHaveArrived(failure)
            ? `It is not clear whether the key for ${wanted} was generated. If it is in this list, remove it, and generate a new one.`
            : `The key for ${wanted} was not generated. ${errorMessage(failure)}`,
        );
        return;
      }
      if (isUnauthorized(failure)) onexpired();
      error = errorMessage(failure);
    } finally {
      if (!left) saving = false;
    }
  }
</script>

{#snippet choice(scope: string)}
  <label>
    <input
      type="checkbox"
      value={scope}
      bind:group={scopes}
      aria-invalid={scopesError ? "true" : undefined}
      onchange={() => {
        scopesError = "";
      }}
    />
    <span>
      {scope === "messages:send"
        ? "Send messages with your radios"
        : sentenceCase(permissionLabels[scope] ?? scope)}
    </span>
  </label>
{/snippet}

<h1 id="page-heading" tabindex="-1">New API key</h1>
<form
  class="page-column"
  novalidate
  bind:this={form}
  onsubmit={(event) => {
    event.preventDefault();
    void keepFocus(create, [pageHeading]);
  }}
>
  <Field
    id="key-name"
    label="Name of the key"
    bind:value={name}
    error={nameError}
    required
    maxlength={80}
    hint="Such as the program that uses it. The key works until you remove it, or until its end date."
  />
  <fieldset
    class="choice-group"
    id="key-permissions"
    aria-describedby={scopesError ? "key-permissions-error" : undefined}
  >
    <legend>What may a program with this key do?</legend>
    {#each common as scope (scope)}{@render choice(scope)}{/each}
    {#if scopesError}<p id="key-permissions-error" class="field-error">
        {scopesError}
      </p>{/if}
  </fieldset>
  <Advanced label="Advanced: commands, administration, and end date">
    <fieldset class="choice-group">
      <legend>It may also</legend>
      {#each others as scope (scope)}{@render choice(scope)}{/each}
    </fieldset>
    <Field
      id="key-end"
      label={`Stops working at (${timeZoneName(new Date().toISOString())})`}
      type="datetime-local"
      bind:value={end}
      bind:inputElement={endInput}
      error={endError}
      hint="Leave it empty for a key that never expires."
    />
  </Advanced>
  <p class="field-error" role="alert">{error}</p>
  <div class="actions">
    <Button type="submit" variant="primary" pending={saving}>
      Generate API key
    </Button>
    <Button onclick={oncancel} disabled={saving}>Cancel</Button>
  </div>
</form>
