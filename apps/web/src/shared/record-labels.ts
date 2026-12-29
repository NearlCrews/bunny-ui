import { sentenceCase } from "./format";

/** A mesh is a word for people. This grouping exists only here. */
export const MESH_GROUP_HINT =
  "Connections in the same group share one map. A group exists only in BunnyUI. It is not a channel or a radio setting.";

const DECODE_STATE_LABELS: Record<string, string> = {
  decrypted_by_hoptrellis: "Decrypted by BunnyUI",
  encrypted_no_matching_key: "Encrypted, no matching key",
  encrypted_to_other_node: "Encrypted for another radio",
};

const AUTHENTICITY_LABELS: Record<string, string> = {
  unverified: "Not proved",
  public_key_verified: "Proved with its key",
};

const INGEST_CLASS_LABELS: Record<string, string> = {
  cache: "Device cache",
  local_report: "Local radio report",
  import: "Imported",
};

const POSITION_ORIGIN_LABELS: Record<string, string> = {
  local_report: "Local radio report",
};

const COVERAGE_STATE_LABELS: Record<string, string> = {
  gap: "Did not listen",
  limited: "Listened in part",
  unknown: "Unknown",
};

const SOURCE_STATE_LABELS: Record<string, string> = {
  upstream_unavailable: "Disconnected",
  simulated: "Demonstration",
  unknown: "Unavailable",
  handshake: "Being checked",
  failed: "Needs attention",
  capacity_wait: "Waiting for its turn",
};

const IDENTITY_STATE_LABELS: Record<string, string> = {
  public_key_verified: "Proved with its key",
  unverified: "Not proved",
  conflicted: "Two different keys",
  unverified_claim: "Not proved",
  direct_handshake: "Proved with its key",
  signature_verified: "Proved with its key",
  operator_pinned: "Chosen by an administrator",
};

const IDENTITY_NOTE_LABELS: Record<string, string> = {
  identity_claim_unverified: "Nothing proves its identity yet",
  advert_signature_verified: "The signature of its announcement is valid",
  public_key_claim_conflict: "It showed two different keys",
  name_from_fallback_metadata:
    "The name came from the memory of a radio, so it may be old",
  fallback_metadata_unverified:
    "Some details came from the memory of a radio, so they may be old",
};

export function decodeStateLabel(value: string): string {
  return DECODE_STATE_LABELS[value] ?? sentenceCase(value);
}

export function authenticityLabel(value: string): string {
  return AUTHENTICITY_LABELS[value] ?? sentenceCase(value);
}

export function ingestClassLabel(value: string): string {
  return INGEST_CLASS_LABELS[value] ?? sentenceCase(value);
}

export function positionOriginLabel(value: string): string {
  return POSITION_ORIGIN_LABELS[value] ?? sentenceCase(value);
}

export function coverageStateLabel(value: string): string {
  return COVERAGE_STATE_LABELS[value] ?? sentenceCase(value);
}

export function sourceStateLabel(value: string): string {
  return SOURCE_STATE_LABELS[value] ?? sentenceCase(value);
}

export function identityStateLabel(value: string): string {
  return IDENTITY_STATE_LABELS[value] ?? sentenceCase(value);
}

export function identityNoteLabel(value: string): string {
  return IDENTITY_NOTE_LABELS[value] ?? sentenceCase(value);
}
