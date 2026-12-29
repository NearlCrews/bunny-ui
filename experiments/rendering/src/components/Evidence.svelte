<script lang="ts">
  import { linksFor, nodeById } from "../fixtures";
  import "../styles/evidence.css";

  let { selectedId }: { selectedId: string } = $props();
  const node = $derived(nodeById.get(selectedId));
  const evidence = $derived(linksFor(selectedId));
</script>

<aside
  class="inspector"
  aria-labelledby="inspector-heading"
  data-testid="node-inspector"
>
  <span class="eyebrow">Selected node</span>
  <h2 id="inspector-heading">{node?.name ?? "No selection"}</h2>
  <p>{node?.protocol} · {node?.watched ? "Watched node" : "Observed node"}</p>
  <code>{selectedId}</code>
  <dl class="node-facts">
    <div>
      <dt>Evidence</dt>
      <dd>{evidence.length} directional links</dd>
    </div>
    <div>
      <dt>Control path</dt>
      <dd>Unavailable in this fixture</dd>
    </div>
    <div>
      <dt>Position</dt>
      <dd>Synthetic, never a surveyed location</dd>
    </div>
  </dl>
  <p class="supporting">
    Link SNR belongs to the named receiving or reporting node. Reverse links
    require their own evidence.
  </p>
</aside>

<section class="evidence-drawer" aria-labelledby="evidence-heading">
  <div class="section-heading">
    <h2 id="evidence-heading">Directional evidence</h2>
    <span>{evidence.length} links for the selection</span>
  </div>
  <!-- svelte-ignore a11y_no_noninteractive_tabindex (The scrolling evidence region requires keyboard access.) -->
  <div
    class="evidence-table"
    tabindex="0"
    role="region"
    aria-label="Directional link evidence table"
  >
    <table>
      <caption>
        Transmitter to receiver, at 2026-12-22 23:58 UTC. All measurements are
        synthetic.
      </caption>
      <thead>
        <tr>
          <th scope="col">Transmitter → receiver</th><th scope="col">
            Evidence
          </th><th scope="col">Receiver SNR</th><th scope="col">
            Source and reporter
          </th>
        </tr>
      </thead>
      <tbody>
        {#each evidence as link (link.id)}
          <tr>
            <td>
              {nodeById.get(link.transmitter)?.name} → {nodeById.get(
                link.receiver,
              )?.name}
            </td>
            <td>{link.evidence}</td>
            <td class="numeric">
              {link.snr >= 0 ? "+" : ""}{link.snr.toFixed(1)} dB
            </td>
            <td>
              {link.source}<span class="supporting">
                {link.evidence === "Reported neighbor"
                  ? "Reporting node"
                  : "Receiving node"}: {nodeById.get(link.receiver)?.name}
              </span>
            </td>
          </tr>
        {/each}
      </tbody>
    </table>
  </div>
</section>
