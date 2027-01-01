<script lang="ts">
  import { onMount, tick } from "svelte";
  import { ApiError, api, errorMessage } from "../../shared/api";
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
  /** The link of the installer brought the token, so nobody has to paste it. */
  let linked = $state(false);

  /** The part after # never reaches a server. It also leaves the address bar. */
  function readLink(): void {
    const value = /^#setup=([\w-]+)$/.exec(location.hash)?.[1];
    if (!value) return;
    history.replaceState(null, "", location.pathname + location.search);
    linked = mode === "setup";
    if (linked) token = value;
  }
  onMount(() => {
    readLink();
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
      if (linked) history.replaceState(null, "", "/sources/add");
      onauthenticated(identity);
    } catch (failure) {
      error = errorMessage(failure);
      if (
        linked &&
        failure instanceof ApiError &&
        failure.code === "invalid_setup_token"
      ) {
        linked = false;
        token = "";
      }
      await tick();
      errorSummary.focus();
    } finally {
      pending = false;
    }
  }
</script>

<svelte:window onhashchange={readLink} />

<section class="auth-panel" aria-labelledby="auth-heading">
  <h1 id="auth-heading">
    {mode === "setup"
      ? "Set up BunnyUI"
      : expired
        ? "Sign in to continue"
        : "Sign in to BunnyUI"}
  </h1>
  {#if mode === "setup"}<p class="lede">
      {#if linked}Create your account.{:else}To see the setup token, run
        <code>./deploy/compose.sh setup-token</code> in the
        <code>bunny-ui</code> folder.{/if}
    </p>{:else if expired}<p class="lede">
      Your session ended. Sign in again to return to the same page.
    </p>{/if}
  <form
    onsubmit={(event) => {
      event.preventDefault();
      void submit();
    }}
  >
    {#if mode === "setup" && !linked}<Field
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
