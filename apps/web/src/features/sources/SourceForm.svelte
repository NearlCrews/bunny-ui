<script lang="ts" generics="Draft extends CommonDraft">
  import { onDestroy, type Snippet, tick } from "svelte";
  import { MutationKey } from "../../shared/api";
  import { focusInvalidControl } from "../../shared/form-validation";
  import { keepFocus, pageHeading } from "../../shared/focus";
  import { MESH_GROUP_HINT } from "../../shared/record-labels";
  import { type Network, sourcesApi } from "../../shared/sources-api";
  import Advanced from "../../ui/Advanced.svelte";
  import Button from "../../ui/Button.svelte";
  import Field from "../../ui/Field.svelte";
  import { type CommonDraft, commonProblems } from "./common-form";
  import FreeRadioDialog from "./FreeRadioDialog.svelte";
  import { type RadioBody, type RadioSource, takesRadio } from "./radio-form";
  import { SaveTracker } from "./save";
  import { fieldProblem, type Problems, sourceError } from "./source-errors";
  import {
    networksFor,
    type SourceBody,
    type SourceItem,
    writeSource,
  } from "./source-item";

  let {
    title,
    kind,
    source,
    networks,
    draft = $bindable(),
    more,
    check,
    body,
    onsent,
    onrefused,
    blocked = "",
    oncreatednetwork,
    onsaved,
    onclose,
    children,
    advanced,
  }: {
    title: string;
    kind: SourceItem["kind"];
    /** Null for a new connection. */
    source: SourceItem["source"] | null;
    networks: Network[];
    draft: Draft;
    /** Names what is in the advanced section. */
    more: string;
    check: () => Problems;
    body: () => SourceBody;
    /** The answers are on their way, so a password must leave the page. */
    onsent?: () => void;
    /** Nothing was stored, so what left the page is needed again. */
    onrefused?: () => void;
    /** Why this account cannot save the connection. */
    blocked?: string;
    oncreatednetwork: (network: Network) => void;
    onsaved: (id: string, revision: number, body: SourceBody) => void;
    onclose: () => void;
    children: Snippet<[Problems]>;
    advanced: Snippet<[Problems]>;
  } = $props();

  let problems = $state.raw<Problems>({});
  let error = $state("");
  let saving = $state(false);
  /** The answers stay as they are until the server settles the last request. */
  let locked = $state<"" | "uncertain" | "conflict">("");
  let asking = $state(false);
  let form = $state<HTMLFormElement>();
  const own = $derived(networksFor(kind, networks));
  const tracker = new SaveTracker<SourceBody>();
  const networkKeys = new MutationKey();
  const controller = new AbortController();
  onDestroy(() => {
    controller.abort();
    tracker.reset();
  });

  async function show(found: Problems): Promise<boolean> {
    problems = found;
    if (!Object.keys(found).length) return false;
    await tick();
    // A field that is not on the page cannot show what is wrong.
    if (!focusInvalidControl(form)) error = Object.values(found).join(" ");
    return true;
  }

  async function chooseNetwork(): Promise<void> {
    if (draft.networkId) return;
    const wanted = {
      name: draft.newNetwork.trim(),
      protocol:
        kind === "meshcore" ? ("meshcore" as const) : ("meshtastic" as const),
    };
    const network = await sourcesApi.createNetwork(
      wanted,
      networkKeys.forBody(wanted),
      controller.signal,
    );
    oncreatednetwork(network);
    draft.networkId = network.id;
  }

  async function save(free = false): Promise<void> {
    if (saving || locked === "conflict" || blocked) return;
    error = "";
    if (!tracker.pending) {
      if (await show({ ...commonProblems(draft), ...check() })) return;
      if (
        !free &&
        kind !== "server" &&
        takesRadio(body() as RadioBody, source as RadioSource | null)
      ) {
        asking = true;
        return;
      }
    }
    asking = false;
    await keepFocus(send, [pageHeading]);
  }

  async function send(): Promise<void> {
    saving = true;
    let refused: Problems = {};
    try {
      if (!tracker.pending) await chooseNetwork();
      const attempt = tracker.prepare(source?.id ?? null, body());
      onsent?.();
      try {
        const saved = await writeSource(kind, attempt, controller.signal);
        if (controller.signal.aborted) return;
        tracker.reset();
        onsaved(saved.id, saved.revision, attempt.body);
        return;
      } catch (failure) {
        if (controller.signal.aborted) return;
        const outcome = tracker.fail(attempt, failure);
        locked = outcome === "rejected" ? "" : outcome;
        if (outcome === "uncertain")
          error =
            "BunnyUI could not confirm that this was saved. Save again to be sure.";
        else {
          if (outcome === "rejected") {
            refused = fieldProblem(failure);
            onrefused?.();
          }
          if (!Object.keys(refused).length) error = sourceError(failure);
        }
      }
    } catch (failure) {
      if (!controller.signal.aborted) error = sourceError(failure);
    } finally {
      if (!controller.signal.aborted) saving = false;
    }
    await show(refused);
  }
</script>

<h1 id="page-heading" tabindex="-1">{title}</h1>
<form
  class="page-column"
  novalidate
  bind:this={form}
  onsubmit={(event) => {
    event.preventDefault();
    void save();
  }}
>
  <fieldset
    class="source-fieldset"
    disabled={saving || Boolean(locked) || Boolean(blocked)}
  >
    <Field
      id="source-name"
      label="Name"
      bind:value={draft.name}
      required
      maxlength={120}
      error={problems.name}
    />
    {@render children(problems)}
  </fieldset>
  <Advanced label={more}>
    <fieldset
      class="source-fieldset"
      disabled={saving || Boolean(locked) || Boolean(blocked)}
    >
      {@render advanced(problems)}
      {#if own.length}
        <div class="ui-field">
          <label for="source-network">Mesh group</label><select
            id="source-network"
            bind:value={draft.networkId}
            aria-invalid={draft.networkId && problems.network
              ? "true"
              : undefined}
            aria-describedby={draft.networkId && problems.network
              ? "source-network-note source-network-error"
              : "source-network-note"}
          >
            {#each own as { id, name } (id)}<option value={id}>
                {name}
              </option>{/each}
            <option value="">A new group</option>
          </select>
          <p class="field-hint" id="source-network-note">
            {source && draft.networkId !== source.settings.network_id
              ? "What BunnyUI already heard stays in the old group."
              : MESH_GROUP_HINT}
          </p>
          {#if draft.networkId && problems.network}
            <p class="field-error" id="source-network-error" role="alert">
              {problems.network}
            </p>
          {/if}
        </div>
      {/if}
      {#if !draft.networkId}
        <Field
          id="source-new-network"
          label="Name of the new mesh group"
          hint="You cannot rename or delete it later."
          bind:value={draft.newNetwork}
          maxlength={120}
          error={problems.network}
        />
      {/if}
    </fieldset>
  </Advanced>
  {#if blocked}<p class="field-hint">{blocked}</p>{/if}
  {#if !source}<p class="field-hint">
      It is saved turned off. You turn it on from its page.
    </p>{/if}
  <p class="field-error" role="alert">{error}</p>
  <div class="actions">
    {#if locked === "conflict"}
      <Button variant="primary" onclick={onclose}>
        Show the current settings
      </Button>
    {:else}
      <Button
        type="submit"
        variant="primary"
        pending={saving}
        disabled={Boolean(blocked)}
      >
        {locked ? "Save again" : "Save"}
      </Button>
      <Button onclick={onclose} disabled={saving}>Cancel</Button>
    {/if}
  </div>
</form>
{#if kind !== "server"}
  <FreeRadioDialog
    open={asking}
    transport={"transport" in draft ? String(draft.transport) : ""}
    action="Save and connect"
    onconfirm={() => void save(true)}
    oncancel={() => {
      asking = false;
    }}
  />
{/if}
