import type {
  OwnerEditInput,
  OwnerEnrollment,
  OwnerEnrollmentInput,
  OwnerManagement,
  OwnerOperation,
  OwnerPreview,
} from "../../../../../contracts/foundation-client/types.gen";
import { request, write } from "../../shared/api";
import { byteLength } from "../../shared/text-limit";

export type { OwnerEnrollment, OwnerManagement, OwnerOperation, OwnerPreview };
export const ownerRoot = (target: string) =>
  `/nodes/${encodeURIComponent(target)}/management`;
export const ownerOperations = "/management/operations";

export type Rename = OwnerEditInput;

export function nameError(value: string): string {
  if (!value.trim()) return "Enter a radio name.";
  if (/[\p{Cc}\p{Cs}]/u.test(value))
    return "Use a name without control characters.";
  return byteLength(value) > 24 ? "Use at most 24 UTF-8 bytes." : "";
}

export const ownerApi = {
  enrollment: (target: string, signal: AbortSignal) =>
    request<OwnerEnrollment>(`${ownerRoot(target)}/enrollment`, { signal }),
  setEnrollment: (
    target: string,
    body: OwnerEnrollmentInput,
    signal: AbortSignal,
  ) =>
    request<OwnerEnrollment>(
      `${ownerRoot(target)}/enrollment`,
      write("PUT", body, crypto.randomUUID(), signal),
    ),
  management: (target: string, signal: AbortSignal) =>
    request<OwnerManagement>(ownerRoot(target), { signal }),
  preview: (target: string, body: Rename, signal: AbortSignal) =>
    request<OwnerPreview>(
      `${ownerRoot(target)}/previews`,
      write("POST", body, undefined, signal),
    ),
  submit: (
    target: string,
    action: "reads" | "changes",
    body: Rename | { source_id: string },
    key: string,
    signal: AbortSignal,
  ) =>
    request<OwnerOperation>(
      `${ownerRoot(target)}/${action}`,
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
  return ["queued", "reading", "writing", "checking"].includes(state);
}

export const states: Record<OwnerOperation["state"], string> = {
  queued: "Waiting for the radio",
  reading: "Reading the name from the radio",
  writing: "Sending the name to the radio",
  checking: "Checking the name on the radio",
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
      "The owner settings changed before this request. Read the name and review your edit again.",
    radio_refused: "The radio refused this request.",
    owner_profile_unqualified:
      "This firmware and connection have no verified name editor.",
    owner_enrollment_required:
      "Name reads and changes need your approval on this connection.",
    owner_enrollment_revoked: "Name access was removed for this connection.",
    owner_enrollment_mismatch:
      "The live connection differs from the one allowed for this radio. Review the connection before allowing access again.",
    owner_enrollment_conflict:
      "The connection or its name access changed. Review the updated access before trying again.",
    owner_read_required: "Read the name from the radio before editing.",
    owner_revision_conflict:
      "The saved name or connection changed. Read the name again.",
    owner_operation_pending:
      "A previous radio settings request is still in progress.",
    owner_source_ambiguous: "More than one connection identifies this radio.",
    owner_name_read_only:
      "You can read this name. The radio’s firmware would also change its stored ID during a rename.",
    owner_identity_mismatch:
      "The reply did not match the connected radio’s identity.",
    owner_readback_mismatch:
      "The radio returned different owner settings than expected.",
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
