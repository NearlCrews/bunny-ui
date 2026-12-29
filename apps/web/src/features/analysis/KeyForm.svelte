<script lang="ts">
  import { tick } from "svelte";
  import { analysisApi, type SettingsView } from "../../shared/analysis-api";
  import { focusInvalidControl } from "../../shared/form-validation";
  import Button from "../../ui/Button.svelte";
  import Field from "../../ui/Field.svelte";
  import type { SettingsChange } from "./settings-change.svelte";

  let {
    revision,
    change,
    primary = false,
  }: {
    revision: number;
    change: SettingsChange<SettingsView>;
    /** Saving the key is the next thing to do on the page. */
    primary?: boolean;
  } = $props();

  let key = $state("");
  let error = $state("");
  let form = $state<HTMLFormElement>();

  async function save(): Promise<void> {
    const value = key.trim();
    error = value.startsWith("sk-or-v1-")
      ? ""
      : "Enter an OpenRouter key. It starts with sk-or-v1-.";
    if (error) {
      await tick();
      focusInvalidControl(form);
      return;
    }
    await change.run(
      "key",
      [value, revision],
      (request) => analysisApi.storeKey({ key: value, revision }, request),
      "Key saved. BunnyUI is checking it with OpenRouter. Then turn on Answer questions with AI.",
    );
    // The key does not stay on the page, whatever the answer was.
    key = "";
    change.forget();
  }
</script>

<form
  class="page-column"
  novalidate
  bind:this={form}
  onsubmit={(event) => {
    event.preventDefault();
    void save();
  }}
>
  <Field
    id="openrouter-key"
    label={primary ? "OpenRouter key" : "New OpenRouter key"}
    type="password"
    autocomplete="off"
    bind:value={key}
    required
    hint="It lets BunnyUI use your account at openrouter.ai, which costs money. Make one only for BunnyUI. BunnyUI accepts it only with a spending limit."
    {error}
  />
  <div class="actions">
    <Button
      type="submit"
      variant={primary ? "primary" : undefined}
      pending={change.working === "key"}
      disabled={Boolean(change.working)}
    >
      {primary ? "Save key" : "Replace key"}
    </Button>
  </div>
</form>
