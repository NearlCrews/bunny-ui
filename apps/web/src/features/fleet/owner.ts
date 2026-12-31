import type {
  DisplayManagement,
  DisplayPreview,
  OwnerEnrollment,
  OwnerEnrollmentInput,
  OwnerManagement,
  OwnerOperation,
  OwnerPreview,
} from "../../../../../contracts/foundation-client/types.gen";
import { request, write } from "../../shared/api";
import { formatDuration } from "../../shared/format";
import { byteLength } from "../../shared/text-limit";

export type { OwnerEnrollment, OwnerOperation };
export const ownerRoot = (target: string) =>
  `/nodes/${encodeURIComponent(target)}/management`;
export const ownerOperations = "/management/operations";

export type Setting = "name" | "display";
export type SettingValue = string | number;
/** One saved reading, in the same shape for every setting. */
export interface Reading {
  value: SettingValue;
  revision: string;
  read_at: string;
  blocked?: string | null;
}
export type SettingInfo = Omit<OwnerManagement, "snapshot"> & {
  snapshot: Reading | null;
  /** How long this build keeps the display on when the saved timeout is zero. */
  default_seconds?: number | null;
};
export type Preview = OwnerPreview | DisplayPreview;

const ALWAYS_ON = 0xffffffff;
/** The firmware shortens anything longer to this many seconds. */
const LONGEST = 2_147_483;
export const TIMEOUTS = [0, 15, 30, 60, 300, 600, 900, 1800, 3600, ALWAYS_ON];

export function timeoutText(seconds: number, usual?: number | null): string {
  if (!seconds)
    return usual
      ? `Firmware default (${formatDuration(usual)})`
      : "Firmware default";
  return seconds < LONGEST
    ? formatDuration(seconds)
    : "As long as possible (about 24 days)";
}

export function valueText(value: SettingValue, usual?: number | null): string {
  return typeof value === "string" ? value : timeoutText(value, usual);
}

/** What the screens say about each setting. */
export const SETTINGS = {
  name: {
    page: "/settings/name",
    access: "/access",
    api: "",
    title: "Radio name",
    accessTitle: "Radio name access",
    saved: "Saved long name",
    none: "No saved name",
    read: "Read name from radio",
    again:
      "Read the name again before editing. A change needs a reading from the last five minutes.",
    review: "Change the radio name?",
    effect:
      "The radio may announce its new name to the mesh. BunnyUI reads the name back to check the change.",
    apply: "Apply name change",
    current: "Current name",
    next: "New name",
    reading: "Read radio name",
    changing: "Change radio name",
    back: "Back to radio name",
    allow: "Allow name reads and changes",
    remove: "Remove name access",
  },
  display: {
    page: "/settings/display",
    access: "/access/display",
    api: "/display",
    title: "Display timeout",
    accessTitle: "Display timeout access",
    saved: "Saved display timeout",
    none: "No saved timeout",
    read: "Read timeout from radio",
    again:
      "Read the timeout again before editing. A change needs a reading from the last five minutes.",
    review: "Change the display timeout?",
    effect:
      "The radio restarts to apply the change. It hears and sends nothing until it is back. BunnyUI then reads the timeout again to check it.",
    apply: "Change timeout and restart radio",
    current: "Current timeout",
    next: "New timeout",
    reading: "Read display timeout",
    changing: "Change display timeout",
    back: "Back to display timeout",
    allow: "Allow timeout reads and changes",
    remove: "Remove timeout access",
  },
};

export const settingOf = (action: OwnerOperation["action"]): Setting =>
  action.startsWith("display") ? "display" : "name";
export const changes = (action: OwnerOperation["action"]): boolean =>
  !action.endsWith("read");

/** The value that the radio reported for this request. */
export const reported = ({
  snapshot,
  display,
}: OwnerOperation): Reading | null =>
  snapshot
    ? {
        ...snapshot,
        value: snapshot.long_name,
        blocked: snapshot.rename_blocked_reason,
      }
    : display
      ? { ...display, value: display.seconds }
      : null;

export function nameError(value: string): string {
  if (!value.trim()) return "Enter a radio name.";
  if (/[\p{Cc}\p{Cs}]/u.test(value))
    return "Use a name without control characters.";
  return byteLength(value) > 24 ? "Use at most 24 UTF-8 bytes." : "";
}

const settingRoot = (target: string, setting: Setting) =>
  ownerRoot(target) + SETTINGS[setting].api;

/** An edit of one saved reading, as the preview and the change both send it. */
export const editBody = (
  source_id: string,
  revision: string,
  value: SettingValue,
) => ({
  source_id,
  revision,
  [typeof value === "string" ? "long_name" : "seconds"]: value,
});

export const ownerApi = {
  enrollment: (target: string, setting: Setting, signal: AbortSignal) =>
    request<OwnerEnrollment>(`${settingRoot(target, setting)}/enrollment`, {
      signal,
    }),
  setEnrollment: (
    target: string,
    setting: Setting,
    body: OwnerEnrollmentInput,
    signal: AbortSignal,
  ) =>
    request<OwnerEnrollment>(
      `${settingRoot(target, setting)}/enrollment`,
      write("PUT", body, crypto.randomUUID(), signal),
    ),
  management: async (
    target: string,
    setting: Setting,
    signal: AbortSignal,
  ): Promise<SettingInfo> => {
    const { snapshot, ...info } = await request<
      OwnerManagement | DisplayManagement
    >(settingRoot(target, setting), { signal });
    return {
      ...info,
      snapshot: reported(
        (setting === "name"
          ? { snapshot }
          : { display: snapshot }) as OwnerOperation,
      ),
    };
  },
  preview: (
    target: string,
    setting: Setting,
    body: object,
    signal: AbortSignal,
  ) =>
    request<Preview>(
      `${settingRoot(target, setting)}/previews`,
      write("POST", body, undefined, signal),
    ),
  submit: (
    target: string,
    setting: Setting,
    action: "reads" | "changes",
    body: object,
    key: string,
    signal: AbortSignal,
  ) =>
    request<OwnerOperation>(
      `${settingRoot(target, setting)}/${action}`,
      write("POST", body, key, signal),
    ),
  operation: (
    target: string,
    ref: string,
    byKey: boolean,
    signal: AbortSignal,
  ) =>
    request<OwnerOperation>(
      byKey
        ? `${ownerRoot(target)}/operations/by-key/${ref}`
        : `${ownerOperations}/${ref}`,
      { signal },
    ),
  cancel: (id: string, key: string, signal: AbortSignal) =>
    request<OwnerOperation>(
      `${ownerOperations}/${encodeURIComponent(id)}/cancel`,
      write("POST", undefined, key, signal),
    ),
};

export function pendingOperation(state: OwnerOperation["state"]): boolean {
  return !["verified", "rejected", "unknown", "canceled"].includes(state);
}

export const states: Record<OwnerOperation["state"], string> = {
  queued: "Waiting for the radio",
  reading: "Reading the radio",
  writing: "Sending the change to the radio",
  checking: "Checking the change on the radio",
  restarting: "Saved. Waiting for the radio to restart",
  verified: "Verified by reading the radio",
  rejected: "Request rejected",
  unknown: "Outcome unknown",
  canceled: "Canceled before sending",
};

export interface Submitted {
  key: string;
  source: string;
  operationId?: string;
  action: OwnerOperation["action"];
  result: Promise<{ operation: OwnerOperation } | { error: unknown }> | null;
}

export function reasonText(reason: string | null): string {
  const reasons: Record<string, string> = {
    transmissions_paused: "Sending is paused for this installation.",
    owner_connection_unavailable:
      "The verified local connection is unavailable.",
    owner_connection_in_use:
      "A phone endpoint or MQTT integration is using this connection.",
    owner_changed:
      "The radio’s settings changed before this request. Read them and review your edit again.",
    radio_refused: "The radio refused this request.",
    owner_profile_unqualified:
      "BunnyUI has not tested this setting with this firmware and connection.",
    owner_enrollment_required:
      "Reads and changes need your approval on this connection.",
    owner_enrollment_revoked: "Access was removed for this connection.",
    owner_enrollment_mismatch:
      "The live connection differs from the one allowed for this radio. Review the connection before allowing access again.",
    owner_enrollment_conflict:
      "The connection or its access changed. Review the updated access before trying again.",
    owner_read_required: "Read this setting from the radio before editing.",
    owner_revision_conflict:
      "The saved setting or connection changed. Read it again.",
    owner_operation_pending:
      "A previous radio settings request is still in progress.",
    owner_source_ambiguous: "More than one connection identifies this radio.",
    owner_name_read_only:
      "You can read this name. The radio’s firmware would also change its stored ID during a rename.",
    owner_identity_mismatch:
      "The reply did not match the connected radio’s identity.",
    owner_readback_mismatch:
      "The radio returned different settings than expected.",
    fixture_source_active: "This installation is showing demonstration data.",
    owner_exchange_interrupted: "The local connection was interrupted.",
    owner_operation_expired: "The request expired.",
    owner_outcome_unknown: "BunnyUI could not verify the result.",
    installation_restored:
      "This request was made before BunnyUI restored a backup.",
    permission_denied: "This account no longer has access.",
    invalid_owner_name: "The radio name did not meet the firmware limits.",
  };
  return (reason && reasons[reason]) || "No further information is available.";
}
