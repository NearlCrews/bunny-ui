<script lang="ts">
  import type {
    Command,
    NodeCommandCapabilities,
  } from "../../../shared/command-api";
  import {
    channelLabel,
    type ChannelNames,
  } from "../../../shared/channel-names";
  import { dateTime, sentenceCase } from "../../../shared/format";
  import { authenticityLabel } from "../../../shared/record-labels";
  import FactGrid from "../../../ui/FactGrid.svelte";
  import {
    hopId,
    reasonWords,
    requestTitle,
    signalList,
  } from "./request-words";

  type Fact = readonly [string, string];

  let {
    senders,
    commands,
  }: {
    senders: NodeCommandCapabilities["sources"];
    commands: readonly Command[];
  } = $props();

  const hops = (path: readonly number[] = []): string =>
    path.map((id) => hopId(id) ?? "Unknown").join(", ") || "None reported";

  const namesOf = (sourceId: string): ChannelNames | undefined =>
    senders.find((sender) => sender.id === sourceId)?.channel_names;

  const facts = ({ request, ...command }: Command): Fact[] => [
    ["State", sentenceCase(command.state)],
    ["Requested", dateTime(request.created_at)],
    ["Last change", dateTime(command.changed_at)],
    ...(command.earliest_send_at
      ? [["Not before", dateTime(command.earliest_send_at)] as const]
      : []),
    [
      "Channel",
      channelLabel(
        request.channel_index ?? 0,
        namesOf(request.radio.source_id),
      ),
    ],
    ["Sender", request.radio.physical_id],
    ["Target", request.target.native_id],
    ["Connection ID", request.radio.source_id],
    ["Request ID", request.id],
    ...(command.reason ? [["Reason code", command.reason] as const] : []),
    ...(command.evidence ?? []).flatMap((item): Fact[] => [
      [
        sentenceCase(item.kind),
        `${dateTime(item.observed_at)}, ${authenticityLabel(item.authenticity ?? "unverified")}${item.error_code ? `, ${item.error_code}` : ""}`,
      ],
      ...(item.traceroute
        ? ([
            ["Hops there", hops(item.traceroute.forward)],
            [
              "SNR there",
              signalList(
                item.traceroute.forward_snr_db,
                item.traceroute.forward_mqtt,
              ),
            ],
            [
              "Hops back",
              item.traceroute.reverse?.length ||
              item.traceroute.reverse_snr_db?.length
                ? hops(item.traceroute.reverse)
                : "Not received",
            ],
            [
              "SNR back",
              signalList(
                item.traceroute.reverse_snr_db,
                item.traceroute.reverse_mqtt,
              ),
            ],
          ] satisfies Fact[])
        : []),
    ]),
  ];
</script>

{#each senders as sender (sender.id)}
  <section>
    <h2><bdi>{sender.name}</bdi></h2>
    <FactGrid
      facts={[
        ["Can send", sender.ready ? "Yes" : reasonWords(sender.reason)],
        ["ID", sender.physical_id],
        ["Hop limit", `${sender.hop_limit ?? "Unknown"}`],
        [
          "Channels",
          sender.channel_indices
            .map((index) => channelLabel(index, sender.channel_names))
            .join(", ") || "Unknown",
        ],
        ...(sender.reason ? [["Reason code", sender.reason] as const] : []),
      ]}
    />
  </section>
{/each}
{#if commands.some((item) => item.evidence?.length)}<p class="metadata">
    BunnyUI matches an answer to a request by its number. That alone does not
    prove who sent the answer.
  </p>{/if}
{#each commands as command (command.request.id)}
  <section>
    <h2>{requestTitle(command.request.operation)}</h2>
    <FactGrid facts={facts(command)} />
  </section>
{/each}
