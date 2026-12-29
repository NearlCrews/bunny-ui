import type { MeshState } from "../mesh-state.svelte";
import type { Radios } from "./movements";
import type { PacketView } from "./packet-view.svelte";

/** Names and places come from the map, and names of other radios from the packets. */
export function radiosOf(mesh: MeshState, view: PacketView): Radios {
  const nodes = new Map(mesh.data?.nodes.map((node) => [node.id, node]));
  return {
    name: (id) =>
      nodes.get(id)?.name ?? view.names.get(id) ?? "A radio without a name",
    own: (id) => Boolean(nodes.get(id)?.own_source_id),
    place: (id) => {
      const node = nodes.get(id);
      return !node ? "hidden" : node.position ? "placed" : "none";
    },
  };
}
