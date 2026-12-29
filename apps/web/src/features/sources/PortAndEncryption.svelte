<script lang="ts">
  import { untrack } from "svelte";
  import { isOwnPort, usualPort } from "../../shared/mqtt-port";
  import Field from "../../ui/Field.svelte";

  let {
    id,
    port = $bindable(),
    encrypted = $bindable(),
    label,
    error,
  }: {
    id: string;
    port: string;
    encrypted: boolean;
    /** What a checked box means. */
    label: string;
    error: string | undefined;
  } = $props();

  /** A port that somebody chose does not follow the encryption. */
  let own = untrack(() => isOwnPort(port, encrypted));
</script>

<Field
  {id}
  label="Port"
  hint={`Usually ${usualPort(encrypted)}.`}
  bind:value={
    () => port,
    (value) => {
      port = value;
      own = isOwnPort(value, encrypted);
    }
  }
  maxlength={5}
  {error}
/>
<label class="ui-check">
  <input
    type="checkbox"
    bind:checked={
      () => encrypted,
      (on) => {
        encrypted = on;
        if (!own) port = String(usualPort(on));
      }
    }
  />
  {label}
</label>
{#if !encrypted}<p class="field-hint">
    Anyone along the way can read the password and every report.
  </p>{/if}
