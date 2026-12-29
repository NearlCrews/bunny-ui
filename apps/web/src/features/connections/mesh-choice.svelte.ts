import { type Network, sourcesApi } from "../../shared/sources-api";

/** The mesh of a new connection. A person chooses only when there are several. */
export class MeshChoice {
  /** Null until the list is known. */
  networks = $state.raw<Network[] | null>(null);
  id = $state("");

  readonly several = $derived((this.networks?.length ?? 0) > 1);

  async load(preferred?: string | null): Promise<void> {
    const networks = (await sourcesApi.networks()).filter(
      ({ protocol = "meshtastic" }) => protocol === "meshtastic",
    );
    this.id =
      (networks.find(({ id }) => id === preferred) ?? networks[0])?.id ?? "";
    this.networks = networks;
  }

  /** The server uses the only mesh, or creates the first one. */
  get chosen(): { network_id?: string } {
    return this.several ? { network_id: this.id } : {};
  }
}
