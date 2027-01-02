<script lang="ts">
  import {
    ApiError,
    errorMessage,
    isUnauthorized,
    MutationKey,
  } from "../../shared/api";
  import { pageHeading, restoreFocusToHeading } from "../../shared/focus";
  import {
    type AccessKey,
    type Publication,
    publicationsApi,
  } from "../../shared/publications-api";
  import type { VirtualNode } from "../../shared/virtual-nodes-api";
  import type { WebName } from "../../shared/web-name-api";
  import Advanced from "../../ui/Advanced.svelte";
  import Button from "../../ui/Button.svelte";
  import ConfirmDialog from "../../ui/ConfirmDialog.svelte";
  import FactGrid from "../../ui/FactGrid.svelte";
  import LinkButton from "../../ui/LinkButton.svelte";
  import PublishedName, { type NameAction } from "./PublishedName.svelte";
  import {
    nameChange,
    nameFacts,
    nameReach,
    tokenUsable,
  } from "./publications";
  import { PHONE_HOME } from "./virtual-nodes";

  const TOKEN = `${PHONE_HOME}/token`;

  let {
    node,
    webName,
    names,
    token,
    radio,
    canChange,
    canEnable,
    permissionHintId,
    showNames,
    keys = new MutationKey(),
    onchanged,
    onnavigate,
  }: {
    node: VirtualNode;
    webName: WebName | null;
    names: readonly Publication[];
    /** Null without the permission to know about it. */
    token: AccessKey | null;
    radio: string;
    canChange: boolean;
    canEnable: boolean;
    permissionHintId?: string;
    showNames: boolean;
    keys?: MutationKey;
    /** Read the names again. A given name replaces what an older read returned. */
    onchanged: (next?: Publication) => void;
    onnavigate: (event: MouseEvent, href: string) => void;
  } = $props();
  const sends = $derived(node.settings.can_send !== false);
  const change = $derived(nameChange(names, node.id));
  const shownNames = $derived([
    ...(change.next ? [{ name: change.next, role: "new" as const }] : []),
    ...(change.current
      ? [
          {
            name: change.current,
            role: change.next ? ("old" as const) : ("only" as const),
          },
        ]
      : []),
    ...change.leaving.map((name) => ({ name, role: "only" as const })),
  ]);
  const on = $derived(node.settings.enabled === true);
  const addHref = $derived(`${PHONE_HOME}/${node.id}/name/new`);

  let error = $state("");
  let status = $state("");
  let working = $state(false);
  /** A name, or the one of the web page that no connection uses yet. */
  type Named = Pick<Publication, "web_account"> & Partial<Publication>;
  let asked = $state.raw<{ action: NameAction; name: Named } | null>(null);

  /** Run one change, and say what became of it. */
  async function run(
    body: unknown,
    work: (key: string) => Promise<Publication | void>,
    done: string,
  ): Promise<boolean> {
    if (working) return false;
    working = true;
    error = status = "";
    try {
      onchanged((await work(keys.forBody(body))) ?? undefined);
      status = done;
      return true;
    } catch (failure) {
      if (isUnauthorized(failure)) return false;
      error = errorMessage(failure);
      // The next choice starts from what is stored now.
      if (failure instanceof ApiError) onchanged();
      return false;
    } finally {
      working = false;
    }
  }

  function choose(name: Named, action: NameAction): void {
    error = status = "";
    asked = { action, name };
    if (!dialog) void act();
  }

  async function act(): Promise<void> {
    if (!asked) return;
    const { action, name } = asked;
    const { id, revision, label: text, web_account } = name as Publication;
    const removing = action === "delete" || action === "undo";
    const wanted = action !== "off";
    const accepted = await run(
      [action, id, revision, web_account],
      (key) =>
        removing
          ? publicationsApi.remove(id, revision, unproven, key)
          : action === "add"
            ? publicationsApi.create(
                { virtual_node_id: node.id, web_account },
                key,
              )
            : publicationsApi.save(
                id,
                { revision, wanted, accept_binding: action === "review" },
                key,
              ),
      removing
        ? `BunnyUI is deleting ${text}.`
        : wanted
          ? `BunnyUI is connecting ${text} to Tailscale.`
          : `${text} is off. Its apps were disconnected.`,
    );
    if (!accepted && dialog && error) return;
    asked = null;
    void restoreFocusToHeading();
  }

  /** The new name has no proof yet, so deleting the old one could cut off every phone. */
  const unproven = $derived(
    asked?.action === "delete" &&
      change.next !== null &&
      !change.next.last_app_at,
  );
  const dialog = $derived.by(() => {
    if (!asked) return null;
    const { action, name } = asked;
    const account = name.web_account;
    const device = account
      ? ""
      : tokenUsable(token)
        ? "BunnyUI also deletes its device in Tailscale."
        : "BunnyUI has no working Tailscale token, so the device stays in Tailscale. Delete it there too.";
    if (action === "delete")
      return {
        title: `Delete ${name.label}?`,
        description: `${
          unproven
            ? `No app has connected through ${change.next?.label} yet, so apps could lose their connection. `
            : ""
        }Apps that use ${name.label} can no longer connect. Connected apps have up to 60 seconds to finish. ${device}`,
        action: "Delete name",
        variant: "danger" as const,
      };
    if (action === "undo")
      return {
        title: "Undo the name change?",
        description: `${change.current?.label} stays as it is. Apps that use ${name.label} can no longer connect. ${device}`,
        action: "Undo name change",
        variant: "danger" as const,
      };
    if (action === "review" || action === "add")
      return {
        title: `Use ${name.label} for ${radio}?`,
        description: `${account ? `Devices of ${account}` : "Apps that use this name"} ${nameReach(
          node.settings.target_node_id
            ? `${node.settings.target_node_id} through ${radio}`
            : radio,
          sends,
        )}`,
        action: "Use name",
        variant: "primary" as const,
      };
    return null;
  });
</script>

<p class="action-status" role="status">{status}</p>
<p class="field-error" role="alert">{asked ? "" : error}</p>
{#if change.next}<p>
    {change.next.state === "published"
      ? "Both names work now. Enter the new name in each app, then delete the old name."
      : "The old name keeps working. Wait until the new name is published before you enter it in an app."}
  </p>{/if}
{#each shownNames as { name, role } (name.id)}
  <PublishedName
    {name}
    {role}
    virtualNodeOn={on}
    {canChange}
    {canEnable}
    {permissionHintId}
    {showNames}
    disabled={working}
    changeHref={addHref}
    tokenHref={TOKEN}
    {token}
    onaction={(action) => choose(name, action)}
    {onnavigate}
  />
{/each}
{#if !change.current}
  <p>
    {#if !canChange}This connection has no Tailscale name. An administrator can
      add one.
    {:else if on}Give this connection a name, so that apps can reach it from any
      network through Tailscale.
    {:else}Turn it on to give it a name in Tailscale.{/if}
  </p>
  {#if canChange && on}<div class="actions">
      <LinkButton
        href={addHref}
        variant="primary"
        disabled={!canEnable}
        describedby={permissionHintId}
        {onnavigate}
      >
        Add Tailscale name
      </LinkButton>
      {#if webName?.web_account && !names.some((name) => name.web_account)}
        <Button disabled={!canEnable} onclick={() => choose(webName, "add")}>
          Use {webName.label}
        </Button>
      {/if}
    </div>{/if}
{/if}
{#if shownNames.length}
  <Advanced label="Advanced: port and last report">
    {#each shownNames as { name } (name.id)}
      <section class="page-column">
        {#if showNames && shownNames.length > 1}<h2>
            <bdi>{name.label}</bdi>
          </h2>{/if}
        <FactGrid facts={nameFacts(name)} />
      </section>
    {/each}
  </Advanced>
{/if}

<ConfirmDialog
  open={dialog !== null}
  title={dialog?.title ?? ""}
  description={dialog?.description ?? ""}
  action={dialog?.action}
  variant={dialog?.variant}
  pending={working}
  {error}
  focusFallback={pageHeading}
  onconfirm={() => void act()}
  oncancel={() => {
    error = "";
    asked = null;
  }}
/>
