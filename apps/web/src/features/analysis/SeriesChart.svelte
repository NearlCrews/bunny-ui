<script lang="ts">
  import type { ChangeEvent, Series } from "../../shared/analysis-api";
  import { dateTime, timeZoneName } from "../../shared/format";
  import type { Units } from "../../shared/units";
  import TableRegion from "../../ui/TableRegion.svelte";
  import {
    amount,
    eventText,
    metricLabel,
    type Names,
    productLabel,
    subjectLabel,
    unitLabel,
  } from "./labels";
  import {
    domainOf,
    grouped,
    HEIGHT,
    hourOfCycle,
    isCycle,
    knownRange,
    plot,
    positionOf,
    startsOf,
    valueAt,
    WIDTH,
  } from "./series";

  let {
    series,
    events = [],
    names,
    units,
  }: {
    series: Series[];
    /** Changes that can explain a value better than the weather does. */
    events?: readonly ChangeEvent[];
    names: Names;
    /** Metric, as in an answer, unless the page has no answer. */
    units?: Units;
  } = $props();

  const domain = $derived(domainOf(series));
  const groups = $derived(grouped(series));
  const cycle = $derived(series.find(isCycle));
  const label = (at: string): string =>
    cycle ? hourOfCycle(cycle, new Date(at).valueOf()) : dateTime(at);
  const marks = $derived(
    (cycle ? [] : events).filter((event) => {
      const at = new Date(event.at).valueOf();
      return at >= domain.since && at < domain.until;
    }),
  );
  /** The moment under the pointer, as a share of the shared time axis. */
  let pointer = $state<number | null>(null);
  const moment = $derived(
    pointer === null
      ? null
      : domain.since + pointer * (domain.until - domain.since),
  );
  const ticks = $derived(
    [0, 0.5, 1].map((share) =>
      new Date(
        domain.since + share * (domain.until - domain.since),
      ).toISOString(),
    ),
  );

  const name = (item: Series): string =>
    `${metricLabel(item.metric)}, ${subjectLabel(item.subject, names)}`;
  const basis = (item: Series): string =>
    item.basis === "observed" ? "Observed" : productLabel(item.basis);

  function valuesOf(item: Series): string {
    const known = knownRange(item);
    if (!known) return "No known values.";
    const [low, high] = known.map((value) =>
      amount(value, item.unit, { units }),
    );
    return `Known values from ${low} to ${high}. The table below has each value.`;
  }

  function reading(item: Series): string {
    if (moment === null) return "";
    const value = valueAt(item, moment)?.value;
    return value == null ? "No value" : amount(value, item.unit, { units });
  }

  function follow(event: PointerEvent & { currentTarget: HTMLElement }): void {
    const box = event.currentTarget.getBoundingClientRect();
    pointer = Math.min(
      Math.max((event.clientX - box.left) / (box.width || 1), 0),
      0.9999,
    );
  }
</script>

<div class="series-chart" data-testid="series-chart">
  <p class="metadata" aria-hidden="true">
    {moment === null
      ? "Point at a chart to read its values. All rows share one time axis."
      : label(new Date(moment).toISOString())}
  </p>
  {#each groups as group (group.title)}
    <div class="series-group">
      <h3>{group.title}</h3>
      {#each group.series as item (item.id)}
        {const shape = $derived(plot(item, domain))}
        <figure class="series-row">
          <figcaption>
            <span>
              {metricLabel(item.metric)}
              <span class="metadata">
                <bdi>{subjectLabel(item.subject, names)}</bdi> · {basis(item)}
              </span>
            </span>
            <span class="series-reading" aria-hidden="true">
              {reading(item)}
            </span>
          </figcaption>
          <div class="series-axis" aria-hidden="true">
            <span>{amount(shape.high, item.unit, { units })}</span>
            <span>{amount(shape.low, item.unit, { units })}</span>
          </div>
          <div
            class={[
              "series-plot",
              { "series-weather": item.basis !== "observed" },
            ]}
            role="img"
            aria-label={`${name(item)}. ${valuesOf(item)}`}
            onpointermove={follow}
            onpointerdown={follow}
            onpointerleave={() => {
              pointer = null;
            }}
          >
            <svg
              viewBox={`0 0 ${WIDTH} ${HEIGHT}`}
              preserveAspectRatio="none"
              aria-hidden="true"
            >
              {#each shape.bars as bar (bar.x)}<rect
                  x={bar.x}
                  y={HEIGHT - bar.height}
                  width={bar.width}
                  height={bar.height}
                />{/each}
              {#if shape.lines}<path d={shape.lines} />{/if}
            </svg>
            {#each shape.unknown as gap (gap.x)}<span
                class="series-unknown"
                style:inset-inline-start={`${(gap.x / WIDTH) * 100}%`}
                style:inline-size={`${(gap.width / WIDTH) * 100}%`}
              ></span>{/each}
            {#if !knownRange(item)}<span class="series-empty">
                No known values
              </span>{/if}
            {#each marks as mark (mark.id)}<span
                class="series-mark"
                style:inset-inline-start={`${positionOf(mark.at, domain) * 100}%`}
                title={eventText(mark, names, units)}
              ></span>{/each}
            {#if pointer !== null}<span
                class="series-pointer"
                style:inset-inline-start={`${pointer * 100}%`}
              ></span>{/if}
          </div>
        </figure>
      {/each}
    </div>
  {/each}
  <div class="series-ticks" aria-hidden="true">
    {#each ticks as tick (tick)}<span>
        {#if cycle}{label(tick)}{:else}{dateTime(tick).slice(0, 10)}
          <span>{dateTime(tick).slice(11, 16)} {timeZoneName(tick)}</span>{/if}
      </span>{/each}
  </div>
  {#if cycle}<p class="metadata">{cycle.derivation}</p>{/if}
  <p class="metadata">
    A break in a line, or a hatched period beside bars, means that no complete
    value is known. {#if marks.length}A dashed line marks a recorded change.{/if}
  </p>
  <details>
    <summary>Show the values as a table</summary>
    <TableRegion label={`Values over time from ${label(ticks[0] ?? "")}`}>
      <table>
        <caption>
          {cycle
            ? "Each row is one hour of the typical day or week."
            : "Each row starts at the time in the first column."}
        </caption>
        <thead>
          <tr>
            <th scope="col">{cycle ? "Local hour" : "Time"}</th>
            {#each series as item (item.id)}<th scope="col" class="numeric">
                {name(item)}
                <span class="metadata">
                  {basis(item)}{unitLabel(item.unit, units)
                    ? `, ${unitLabel(item.unit, units)}`
                    : ""}
                </span>
              </th>{/each}
          </tr>
        </thead>
        <tbody>
          {#each startsOf(series) as start (start)}
            <tr>
              <th scope="row">{label(start)}</th>
              {#each series as item (item.id)}
                {const point = $derived(
                  item.points.find((entry) => entry.since === start),
                )}
                <td class="numeric">
                  {point
                    ? point.value === null
                      ? "Unknown"
                      : amount(point.value, item.unit, { units })
                    : ""}
                </td>
              {/each}
            </tr>
          {/each}
        </tbody>
      </table>
    </TableRegion>
  </details>
</div>
