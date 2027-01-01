import type {
  FoundRadio,
  RadioAddressInput,
  RadioCheck,
} from "../../shared/radio-setup-api";

export type Transport = FoundRadio["transport"];
export type Way = "usb" | "bluetooth" | "network";

export const ADD = "/sources/add";
export const BY_HAND = "/sources/settings";

interface WayWords {
  transport: Transport;
  title: string;
  detail: string;
  /** The same line after a search without a new radio. */
  none?: string;
  /** Follows "on" or "over" in a sentence. */
  on: string;
  /** Said while BunnyUI looks. */
  looking: string;
  /** What to do when nothing was found. */
  help: string;
  address: string;
  hint?: string;
}

export const WAYS: Record<Way, WayWords> = {
  usb: {
    transport: "serial",
    title: "USB cable",
    detail: "A radio plugged into the BunnyUI computer",
    none: "None found. Try another cable",
    on: "on USB",
    looking: "This takes a moment.",
    help: "Plug the radio into the computer that runs BunnyUI. Some cables only charge, so try another one if it does not appear.",
    address: "USB port",
    hint: "Its path on the BunnyUI computer, such as /dev/serial/by-id/…",
  },
  bluetooth: {
    transport: "ble",
    title: "Bluetooth",
    detail: "A radio near the BunnyUI computer",
    on: "over Bluetooth",
    looking: "This takes about 10 seconds.",
    help: "Turn the radio on and bring it closer. A radio that uses Wi-Fi often has its Bluetooth off.",
    address: "Bluetooth address",
  },
  network: {
    transport: "tcp",
    title: "Wi-Fi",
    detail: "A radio on your home network",
    none: "None found. Enter its address",
    on: "on your network",
    looking: "BunnyUI asks your network which radios are there.",
    help: "Check that the radio is on, and that its Wi-Fi is set up in the Meshtastic app.",
    address: "Address",
  },
};

export const wayOf = (transport: Transport): Way =>
  transport === "serial"
    ? "usb"
    : transport === "ble"
      ? "bluetooth"
      : "network";

export const addressOf = ({
  transport,
  endpoint,
  port,
}: FoundRadio): RadioAddressInput => ({
  transport,
  endpoint,
  ...(transport === "tcp" ? { port } : {}),
});

/** A person knows a radio by the name of its connection, on or off. */
export const radioTitle = (radio: FoundRadio): string =>
  radio.source_name ?? radio.name;

/** What tells one radio from another in the list. */
export function radioDetail(radio: FoundRadio): string {
  if (radio.source_id) return `Already connected, ${radio.name}`;
  if (radio.source_name) return `Connection turned off, ${radio.name}`;
  if (radio.transport === "serial") {
    const { port_name: port, serial_ending: ending } = radio;
    const known = [
      ...(port ? [`port ${port}`] : []),
      ...(ending ? [`serial ends in ${ending}`] : []),
    ];
    return capitalized(known.join(", ")) || "No serial number";
  }
  if (radio.transport === "tcp") return radio.endpoint;
  const signal = radio.signal ?? -100;
  return signal >= -60
    ? "Very close"
    : signal >= -80
      ? "Nearby"
      : "Weak signal";
}

/** Whether a person has to choose between boards that have the same name. */
export function lookAlike(radios: readonly FoundRadio[]): boolean {
  const names = radios
    .filter((radio) => !radio.source_id)
    .map((radio) => radioTitle(radio));
  return new Set(names).size < names.length;
}

export interface Failure {
  title: string;
  text: string;
}

const NO_ANSWER: Failure = {
  title: "The radio does not answer",
  text: "Another app may be using it. A radio on USB can talk to one app at a time. Close the other app, then try again.",
};
const FAILURES: Record<string, Failure> = {
  radio_in_use: NO_ANSWER,
  radio_not_allowed: {
    title: "BunnyUI is not allowed to use this radio",
    text: "This installation has no access to it. The deployment guide shows how to allow it.",
  },
  unsupported_firmware: {
    title: "This radio needs an update",
    text: "BunnyUI works with Meshtastic 2.8 or newer. Update the radio, then try again.",
  },
  bluetooth_code_wrong: {
    title: "That code did not match",
    text: "The radio shows a new code each time. Try again, and enter the new one.",
  },
  bluetooth_code_late: {
    title: "The code came too late",
    text: "The radio waits about 30 seconds. Try again, and it shows a new code.",
  },
  bluetooth_pairing_failed: {
    title: "Pairing did not work",
    text: "Try again. If it fails again, pair the radio in the Bluetooth settings of the computer that runs BunnyUI.",
  },
  radio_already_connected: {
    title: "This radio is already connected",
    text: "BunnyUI already hears your mesh through it.",
  },
};
const UNAVAILABLE: Record<Transport, string> = {
  serial: "Check the cable, then try again.",
  ble: WAYS.bluetooth.help,
  tcp: "Check that the radio is on and uses the same network.",
};

export function failure(check: RadioCheck): Failure {
  const { code } = check;
  const { transport } = check.address;
  if (code === "radio_unavailable")
    return {
      title: "BunnyUI cannot find the radio",
      text: UNAVAILABLE[transport],
    };
  if (code === "radio_no_answer" && transport !== "serial")
    return {
      title: NO_ANSWER.title,
      text: "It may be busy with another app, or it is not a Meshtastic radio. Try again in a moment.",
    };
  if (code === "radio_no_answer")
    return {
      title: NO_ANSWER.title,
      text: "Another app may be using it, or it is not a Meshtastic radio. Close the other app, then try again.",
    };
  if (check.state === "canceled")
    return {
      title: "You stopped this attempt",
      text:
        transport === "ble"
          ? "BunnyUI saved nothing. The computer may stay paired with the radio."
          : "Nothing was saved or changed.",
    };
  return (
    FAILURES[code ?? ""] ?? {
      title: "This attempt ended",
      text: "Nothing was saved. Try again.",
    }
  );
}

/** A connection that lost some reports still works. Its page says what is missing. */
const CONNECTED = new Set(["connected", "limited", "subscribed", "simulated"]);
const ON_THE_WAY = new Set([
  "connecting",
  "handshake",
  "capacity_wait",
  "unknown",
]);

export type Condition = "connected" | "connecting" | "off" | "lost";

export function condition(state: string | undefined): Condition {
  if (!state || ON_THE_WAY.has(state)) return "connecting";
  if (CONNECTED.has(state)) return "connected";
  return state === "disabled" ? "off" : "lost";
}

export const CONDITIONS: Record<Condition, string> = {
  connected: "connected",
  connecting: "connecting",
  off: "turned off",
  lost: "not connected",
};

export const capitalized = (text: string): string =>
  text.charAt(0).toUpperCase() + text.slice(1);

/** What the map holds after a connection, without a promise. */
export function heard(total: number): string {
  if (total <= 1) return "Other radios appear on the map when it hears them.";
  return `BunnyUI knows about ${total.toLocaleString()} radios.`;
}
