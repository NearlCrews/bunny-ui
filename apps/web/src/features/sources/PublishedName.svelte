<script lang="ts">
  import { shortTime } from "../../shared/format";
  import type { AccessKey, Publication } from "../../shared/publications-api";
  import Button from "../../ui/Button.svelte";
  import CopyButton from "../../ui/CopyButton.svelte";
  import LinkButton from "../../ui/LinkButton.svelte";
  import {
    canRetry,
    nameProblem,
    nameStateLabel,
    needsToken,
    tokenAction,
  } from "./publications";

  export type NameAction =
    "on" | "off" | "retry" | "review" | "delete" | "undo" | "add";

  let {
    name,
    role = "only",
    virtualNodeOn,
    canChange,
    canEnable,
    permissionHintId,
    showNames,
    disabled = false,
    token = null,
    changeHref,
    tokenHref,
    onaction,
    onnavigate,
  }: {
    name: Publication;
    /** During a name change, one virtual node has an old and a new name. */
    role?: "only" | "old" | "new";
    virtualNodeOn: boolean;
    canChange: boolean;
    canEnable: boolean;
    permissionHintId?: string;
    showNames: boolean;
    disabled?: boolean;
    /** Null without the permission to know about it. */
    token?: AccessKey | null;
    /** The page that adds a new name beside this one. */
    changeHref: string;
    tokenHref: string;
    onaction: (action: NameAction) => void;
    onnavigate: (event: MouseEvent, href: string) => void;
  } = $props();
  const uid = $props.id();
  const status = $derived(name.status ?? {});
  const fullName = $derived(showNames ? (status.full_name ?? "") : "");
  const problem = $derived(showNames && nameProblem(name, virtualNodeOn));
  const retiring = $derived(name.state === "retiring");
</script>

<section
  class="published-name"
  aria-labelledby={`${uid}-name`}
  data-publication-state={name.state}
>
  <div class="section-heading">
    <h2 id={`${uid}-name`}>
      {role === "old" ? "Old name" : role === "new" ? "New name" : "Name"}
      {#if showNames}<bdi>{name.label}</bdi>{/if}
    </h2>
    <span class="status-label">{nameStateLabel(name)}</span>
  </div>
  {#if problem}<p class="field-error">{problem}</p>{/if}
  <p>
    {#if fullName}<code class="published-address">{fullName}</code>
    {:else if !showNames}An administrator can see the name.
    {:else}Tailscale has not assigned an address yet.{/if}
  </p>
  <p class="metadata">
    {name.last_app_at
      ? `Last app: ${shortTime(name.last_app_at, new Date(), true)}`
      : "No app has used it yet"}
  </p>
  {#if retiring}<p class="metadata">
      New apps are refused. Connected apps have up to 60 seconds to finish.
    </p>{/if}
  <div class="actions">
    {#if token && needsToken(name)}<LinkButton
        href={tokenHref}
        variant="primary"
        {onnavigate}
      >
        {tokenAction(token)}
      </LinkButton>{/if}
    {#if canChange && !retiring}
      {#if name.state === "binding_changed"}
        <Button
          variant="primary"
          disabled={disabled || !canEnable}
          aria-describedby={permissionHintId}
          onclick={() => onaction("review")}
        >
          Review radio
        </Button>
      {:else if !name.wanted}
        <Button
          variant="primary"
          disabled={disabled || !canEnable}
          aria-describedby={permissionHintId}
          onclick={() => onaction("on")}
        >
          Turn on name
        </Button>
      {:else}
        {#if canRetry(name)}<Button
            variant="primary"
            disabled={disabled || !canEnable}
            aria-describedby={permissionHintId}
            onclick={() => onaction("retry")}
          >
            Try again
          </Button>{/if}
      {/if}
    {/if}
    {#if fullName && !retiring}<CopyButton text={fullName} what="Name">
        Copy name <span class="sr-only">{fullName}</span>
      </CopyButton>{/if}
    {#if canChange && !retiring}
      {#if name.wanted && name.state !== "binding_changed"}
        <Button {disabled} onclick={() => onaction("off")}>
          Turn off name
        </Button>
      {/if}
      {#if role === "only"}<LinkButton
          href={name.web_account ? "/settings/devices" : changeHref}
          disabled={disabled || !canEnable}
          describedby={permissionHintId}
          {onnavigate}
        >
          Change name
        </LinkButton>{/if}
      {#if role === "new"}<Button {disabled} onclick={() => onaction("undo")}>
          Undo name change
        </Button>{/if}
    {/if}
  </div>
  {#if canChange && !retiring && role !== "new"}<div class="actions">
      <Button variant="danger" {disabled} onclick={() => onaction("delete")}>
        {role === "old" ? "Delete old name" : "Delete name"}
      </Button>
    </div>{/if}
</section>
