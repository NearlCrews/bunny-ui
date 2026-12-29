<script lang="ts">
  import { api, errorMessage, isUnauthorized } from "../../shared/api";
  import { keepFocus, pageHeading } from "../../shared/focus";
  import { shortTime } from "../../shared/format";
  import type { Session } from "../../shared/types";
  import AccessDenied from "../../ui/AccessDenied.svelte";
  import Button from "../../ui/Button.svelte";

  let {
    browsers,
    isAdmin,
    failed,
    onread,
    onrecheck,
  }: {
    browsers: readonly Session[] | null;
    isAdmin: boolean;
    /** Why the list could not be read. */
    failed: unknown;
    onread: () => Promise<void>;
    onrecheck: () => void;
  } = $props();
  let working = $state("");
  let error = $state("");
  let status = $state("");
  const when = (at: string): string => shortTime(at, new Date(), true);

  async function signOut(id: string): Promise<void> {
    if (working) return;
    working = id;
    error = status = "";
    try {
      await api.revokeSession(id);
      await onread();
      status = "Signed out.";
    } catch (failure) {
      if (!isUnauthorized(failure)) error = errorMessage(failure);
    } finally {
      working = "";
    }
  }
</script>

<h1 id="page-heading" tabindex="-1">Signed-in browsers</h1>
{#if !isAdmin}
  <AccessDenied {onrecheck}>
    Only an administrator can see the signed-in browsers.
  </AccessDenied>
{:else}
  <div>
    <p>
      If you do not recognize a browser, sign it out and change your password.
    </p>
    <p class="action-status" role="status">{status}</p>
    <p class="field-error" role="alert">
      {error || (failed ? errorMessage(failed) : "")}
    </p>
  </div>
  {#if browsers}
    <ul class="link-rows">
      {#each browsers as { id, current, created_at: created, last_seen_at: seen } (id)}
        <li class="link-row link-row-static action-row">
          <span>
            <strong>{current ? "This browser" : "Another browser"}</strong>
            <span class="metadata">
              Signed in {when(created)}, last used {when(seen)}
            </span>
          </span>
          {#if !current}<Button
              pending={working === id}
              disabled={working !== ""}
              onclick={() => void keepFocus(() => signOut(id), [pageHeading])}
            >
              Sign out
              <span class="sr-only">
                the browser that signed in {when(created)}
              </span>
            </Button>{/if}
        </li>
      {/each}
    </ul>
  {:else if failed}
    <div>
      <Button onclick={() => void keepFocus(onread, [pageHeading])}>
        Try again
      </Button>
    </div>
  {:else}<p class="metadata" role="status">Loading…</p>{/if}
{/if}
