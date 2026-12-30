<script lang="ts">
  import { onMount } from "svelte";
  import { errorMessage } from "../../shared/api";
  import Advanced from "../../ui/Advanced.svelte";
  import Button from "../../ui/Button.svelte";
  import Field from "../../ui/Field.svelte";

  let {
    enter,
    cancel,
  }: {
    enter: (code: string) => Promise<void>;
    cancel: () => Promise<void>;
  } = $props();

  let code = $state("");
  let error = $state("");
  let pending = $state(false);
  let input = $state<HTMLInputElement>();

  // The radio waits only about 30 seconds, so typing can start at once.
  onMount(() => input?.focus());

  async function submit(event: SubmitEvent): Promise<void> {
    event.preventDefault();
    if (pending) return;
    if (!/^\d{6}$/.test(code.replace(/\s/g, ""))) {
      error = "Enter the 6 digits that the radio shows.";
      input?.focus();
      return;
    }
    pending = true;
    error = "";
    try {
      await enter(code);
    } catch (failure: unknown) {
      error = errorMessage(failure);
    } finally {
      pending = false;
    }
  }
</script>

<form class="step-form" onsubmit={submit} novalidate>
  <Field
    id="pairing-code"
    label="Bluetooth pairing code"
    hint="Your radio shows this 6-digit code on its screen now. It waits about 30 seconds."
    bind:value={code}
    bind:inputElement={input}
    {error}
    autocomplete="one-time-code"
    inputmode="numeric"
    maxlength={16}
    required
  />
  <div class="actions">
    <Button type="submit" variant="primary" {pending}>
      Pair with this radio
    </Button>
    <Button onclick={() => void cancel()}>Cancel</Button>
  </div>
</form>
<Advanced label="My radio has no screen">
  <p>
    Use the Bluetooth PIN set on the radio. If you never changed it, try 123456.
  </p>
</Advanced>
