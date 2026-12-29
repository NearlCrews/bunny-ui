<script lang="ts">
  import type { PreviewView } from "../../shared/analysis-api";
  import { dateTime, pluralize } from "../../shared/format";
  import PayloadText from "./PayloadText.svelte";
  import { money, SCRIPTED } from "./labels";

  let { preview, scripted }: { preview: PreviewView; scripted: boolean } =
    $props();
</script>

<section class="preview-data" aria-label="Data to send">
  <h3 id="analysis-preview" tabindex="-1">Data to send</h3>
  <p>
    {#if scripted}
      {SCRIPTED} This is the exact text that a model would receive.
    {:else}
      Nothing has been sent. This exact text goes to {preview.model_name} through
      {preview.provider} when you send the question. The model can then ask for more
      calculated facts of the same kind.
    {/if}
  </p>
  <dl class="analysis-facts">
    <div>
      <dt>Highest cost</dt>
      <dd>
        {money(preview.request_ceiling)} for this request, {money(
          preview.run_limit,
        )} for the whole question
      </dd>
    </div>
    {#if preview.removed}<div>
        <dt>Removed from your question</dt>
        <dd>
          {pluralize(preview.removed, "value")} that the model must not see. It receives:
          <q>{preview.asked}</q>
        </dd>
      </div>{/if}
    <div>
      <dt>Valid until</dt>
      <dd>{dateTime(preview.expires_at)}</dd>
    </div>
  </dl>
  {#if preview.aliases.length}
    <details>
      <summary>
        Names that stay here ({preview.aliases.length.toLocaleString("en-US")})
      </summary>
      <ul class="alias-list">
        {#each preview.aliases as item (item.alias)}<li>
            <code>{item.alias}</code>
            stands for <bdi>{item.name ?? "a name that no longer exists"}</bdi>
          </li>{/each}
      </ul>
    </details>
  {/if}
  <PayloadText payload={preview.payload} label="First request" />
</section>
