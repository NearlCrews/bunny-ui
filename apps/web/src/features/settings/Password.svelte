<script lang="ts">
  import { tick } from "svelte";
  import {
    ApiError,
    api,
    errorMessage,
    isUnauthorized,
    mayHaveArrived,
  } from "../../shared/api";
  import { focusInvalidControl } from "../../shared/form-validation";
  import Button from "../../ui/Button.svelte";
  import Field from "../../ui/Field.svelte";

  let { username, onchanged }: { username: string; onchanged: () => void } =
    $props();
  let current = $state("");
  let next = $state("");
  let currentError = $state("");
  let nextError = $state("");
  let error = $state("");
  let status = $state("");
  let saving = $state(false);
  let form: HTMLFormElement | undefined;

  async function save(): Promise<void> {
    if (saving) return;
    error = status = "";
    currentError = current ? "" : "Enter your current password.";
    nextError = next.length < 12 ? "Use at least 12 characters." : "";
    if (!currentError && !nextError) {
      saving = true;
      try {
        await api.changePassword(current, next);
        current = next = "";
        status = "Password changed. Your other browsers are signed out.";
        onchanged();
      } catch (failure) {
        if (isUnauthorized(failure)) return;
        const wrong =
          failure instanceof ApiError &&
          failure.code === "current_password_incorrect";
        if (wrong) currentError = errorMessage(failure);
        else if (mayHaveArrived(failure)) {
          // A second try with the old password would count as a wrong one.
          current = next = "";
          error =
            "BunnyUI did not reply, so your password may already have changed. Try the new one first.";
        } else error = errorMessage(failure);
      } finally {
        saving = false;
      }
    }
    await tick();
    focusInvalidControl(form);
  }
</script>

<h1 id="page-heading" tabindex="-1">Password</h1>
<p>
  A new password signs out your other browsers. API keys and phone apps keep
  working.
</p>
<form
  class="source-form"
  novalidate
  bind:this={form}
  onsubmit={(event) => {
    event.preventDefault();
    void save();
  }}
>
  <!-- A password manager needs the name to update the right entry. -->
  <input
    class="sr-only"
    type="text"
    autocomplete="username"
    value={username}
    readonly
    tabindex="-1"
    aria-hidden="true"
  />
  <Field
    id="current-password"
    label="Current password"
    type="password"
    autocomplete="current-password"
    bind:value={current}
    error={currentError}
  />
  <Field
    id="new-password"
    label="New password"
    type="password"
    autocomplete="new-password"
    bind:value={next}
    hint="Use at least 12 characters."
    error={nextError}
  />
  <p class="field-error" role="alert">{error}</p>
  <div class="actions">
    <Button type="submit" variant="primary" pending={saving}>
      {saving ? "Changing…" : "Change password"}
    </Button>
  </div>
</form>
<p class="action-status" role="status">{status}</p>
