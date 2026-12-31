import type { FleetRadio } from "../../contracts/foundation-client/types.gen";

/** The fictional radio whose settings the management tests read and change. */
export const radio: FleetRadio = {
  id: "meadow",
  name: "Meadow",
  protocol: "meshtastic",
  network_id: "field",
  native_id: "!00000102",
  last_heard_at: null,
  firmware_reports: [],
  sources: [
    {
      source_id: "cabin",
      source_name: "Cabin USB",
      transport: "serial",
      state: "connected",
      kind: "connection",
      reported_at: null,
    },
  ],
};
export const home = "/settings/radios/meadow";
export const source = "cabin";
export const service = "/api/v1/nodes/meadow/management";
