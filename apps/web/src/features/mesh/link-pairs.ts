import { isMqttHop } from "../../rendering/scene";
import { pairLinks } from "./radio-words";
import type { WorkspaceLink } from "./types";

export interface LinkPair {
  id: string;
  /** In a fixed order, whichever of them was heard first. */
  radios: readonly [string, string];
  link: WorkspaceLink;
  latest: string;
  /** The weaker known direction, because an answer needs both. */
  snr: number | null;
  mqtt: boolean;
}

/** One entry for each two radios, with the best signal first. */
export function linkPairs(links: readonly WorkspaceLink[]): LinkPair[] {
  const groups = new Map<string, [WorkspaceLink, ...WorkspaceLink[]]>();
  for (const link of links) {
    const id = [link.transmitter, link.receiver].sort().join(" ");
    const group = groups.get(id);
    if (group) group.push(link);
    else groups.set(id, [link]);
  }
  return [...groups]
    .map(([id, group]) => {
      const [{ transmitter, receiver }] = group;
      const radios: LinkPair["radios"] =
        transmitter < receiver
          ? [transmitter, receiver]
          : [receiver, transmitter];
      const { link, reverse, latest } = pairLinks(
        group,
        group.find((item) => item.transmitter === radios[0]) ?? group[0],
      );
      const known = [link.snr_db, reverse?.snr_db].filter((snr) => snr != null);
      return {
        id,
        radios,
        link,
        latest,
        snr: known.length ? Math.min(...known) : null,
        mqtt: isMqttHop(link),
      };
    })
    .sort(
      (a, b) =>
        (b.snr ?? -Infinity) - (a.snr ?? -Infinity) || (a.id < b.id ? -1 : 1),
    );
}
