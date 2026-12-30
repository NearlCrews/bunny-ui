<script lang="ts">
  import { onMount, tick } from "svelte";
  import { api, errorMessage } from "../../shared/api";
  import type { Identity } from "../../shared/types";
  import Button from "../../ui/Button.svelte";
  import Field from "../../ui/Field.svelte";

  let {
    mode,
    expired = false,
    initialUsername = "",
    onauthenticated,
  }: {
    mode: "setup" | "signin";
    expired?: boolean;
    initialUsername?: string;
    onauthenticated: (identity: Identity) => void;
  } = $props();
  let username = $state("");
  let password = $state("");
  let token = $state("");
  let pending = $state(false);
  let error = $state("");
  let errorSummary: HTMLParagraphElement;
  let passwordField = $state<HTMLInputElement>();
  onMount(() => {
    username = initialUsername;
    if (expired) passwordField?.focus();
  });

  async function submit(): Promise<void> {
    if (pending) return;
    pending = true;
    error = "";
    try {
      const identity =
        mode === "setup"
          ? await api.setup(token, username, password)
          : await api.login(username, password);
      password = "";
      token = "";
      onauthenticated(identity);
    } catch (failure) {
      error = errorMessage(failure);
      await tick();
      errorSummary.focus();
    } finally {
      pending = false;
    }
  }
</script>

<section class="auth-panel" aria-labelledby="auth-heading">
  <h1 id="auth-heading">
    {mode === "setup"
      ? "Set up BunnyUI"
      : expired
        ? "Sign in to continue"
        : "Sign in to BunnyUI"}
  </h1>
  {#if mode === "setup"}<p class="lede">
      Create your account. The installation wrote the setup token to the file
      <code>secrets/setup_token</code>.
    </p>{:else if expired}<p class="lede">
      Your session ended. Sign in again to return to the same page.
    </p>{/if}
  <form
    onsubmit={(event) => {
      event.preventDefault();
      void submit();
    }}
  >
    {#if mode === "setup"}<Field
        id="setup-token"
        label="Setup token"
        bind:value={token}
        type="password"
        autocomplete="off"
        required
        hint="It works only once."
      />{/if}
    <Field
      id="username"
      label="Username"
      bind:value={username}
      autocomplete="username"
      required
      maxlength={64}
      hint={mode === "setup"
        ? "Letters, numbers, periods, underscores, or hyphens."
        : ""}
    />
    <Field
      id="password"
      bind:inputElement={passwordField}
      label="Password"
      bind:value={password}
      type="password"
      autocomplete={mode === "setup" ? "new-password" : "current-password"}
      required
      minlength={mode === "setup" ? 12 : undefined}
      maxlength={256}
      hint={mode === "setup" ? "At least 12 characters." : ""}
    />
    <p class="field-error" role="status" tabindex="-1" bind:this={errorSummary}>
      {error}
    </p>
    <Button type="submit" variant="primary" {pending}>
      {pending
        ? "Please wait…"
        : mode === "setup"
          ? "Create owner account"
          : "Sign in"}
    </Button>
  </form>
</section>
