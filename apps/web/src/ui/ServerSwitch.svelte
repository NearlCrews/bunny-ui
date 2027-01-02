<script lang="ts">
  let {
    checked,
    busy = false,
    describedby,
    onchange,
  }: {
    checked: boolean;
    busy?: boolean;
    describedby?: string;
    onchange: (on: boolean) => void;
  } = $props();
</script>

<input
  type="checkbox"
  role="switch"
  {checked}
  aria-busy={busy || undefined}
  aria-describedby={describedby}
  onchange={({ currentTarget }) => {
    const on = currentTarget.checked;
    // The switch shows what the server says, so it waits for the answer.
    currentTarget.checked = checked;
    onchange(on);
  }}
/>
