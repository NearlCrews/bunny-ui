<script lang="ts">
  import { onMount } from "svelte";
  import type { Session } from "../../shared/types";
  import Button from "../../ui/Button.svelte";
  import LinkRow from "../../ui/LinkRow.svelte";
  import Notice from "../../ui/Notice.svelte";
  import Browsers from "./Browsers.svelte";
  import { browsersLine, signedInBrowsers } from "./browsers";
  import Password from "./Password.svelte";

  let {
    page,
    username,
    isAdmin,
    signingOut,
    onsignout,
    onnavigate,
    onrecheck,
  }: {
    page: "account" | "password" | "browsers";
    username: string;
    /** Only an administrator can read and end sessions. */
    isAdmin: boolean;
    signingOut: boolean;
    onsignout: () => void;
    onnavigate: (event: MouseEvent, href: string) => void;
    onrecheck: () => void;
  } = $props();
  const isHttp = location.protocol === "http:";
  let browsers = $state.raw<Session[] | null>(null);
  let failed = $state<unknown>(null);
  let reading: AbortController | undefined;

  async function read(): Promise<void> {
    if (!isAdmin) return;
    reading?.abort();
    const { signal } = (reading = new AbortController());
    try {
      const found = await signedInBrowsers(signal);
      if (signal.aborted || !isAdmin) return;
      browsers = found;
      failed = null;
    } catch (failure) {
      if (!signal.aborted && isAdmin) failed = failure;
    }
  }

  $effect(() => {
    if (isAdmin) void read();
    else {
      reading?.abort();
      browsers = null;
      failed = null;
    }
  });
  onMount(() => () => reading?.abort());
</script>

<div class="page-column">
  {#if page === "password"}
    <Password {username} onchanged={() => isAdmin && void read()} />
  {:else if page === "browsers"}
    <Browsers {browsers} {isAdmin} {failed} onread={read} {onrecheck} />
  {:else}
    <h1 id="page-heading" tabindex="-1">Account</h1>
    <p>Signed in as <strong><bdi>{username}</bdi></strong>.</p>
    {#if isHttp}
      <Notice title="This connection is not encrypted">
        Others on this network could read your password. Open BunnyUI with an
        address that starts with https.
      </Notice>
    {/if}
    <ul class="link-rows" aria-label="Account">
      <LinkRow
        title="Password"
        detail="Change it"
        href="/settings/account/password"
        {onnavigate}
      />
      {#if isAdmin}<LinkRow
          title="Signed-in browsers"
          detail={browsers
            ? browsersLine(
                browsers.length,
                browsers.some((item) => item.current),
              )
            : "See and sign them out"}
          href="/settings/account/browsers"
          {onnavigate}
        />{/if}
    </ul>
    <div>
      <Button onclick={onsignout} pending={signingOut}>
        {signingOut ? "Signing out…" : "Sign out"}
      </Button>
    </div>
  {/if}
</div>
