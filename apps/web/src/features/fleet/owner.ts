import type {
  OwnerEnrollment,
  OwnerEnrollmentInput,
  OwnerManagement,
  OwnerOperation,
  SettingEditInput,
  SettingManagement,
  SettingPreview,
} from "../../../../../contracts/foundation-client/types.gen";
import { request, write } from "../../shared/api";

export type {
  OwnerEnrollment,
  OwnerManagement,
  OwnerOperation,
  SettingEditInput,
  SettingManagement,
  SettingPreview,
};
export type Setting = OwnerOperation["setting"];

/** The heading of each setting's pages. The server supplies every other word and choice. */
export const TITLES: Record<Setting, string> = {
  name: "Radio name",
  display: "Display timeout",
  remote: "Remote name",
  preset: "Modem preset",
  restart: "Restart",
};
/** Put a title inside a sentence. */
export const inline = (title: string): string =>
  title.charAt(0).toLowerCase() + title.slice(1);

export const ownerRoot = (target: string) =>
  `/nodes/${encodeURIComponent(target)}/management`;
export const ownerOperations = "/management/operations";
const settingRoot = (target: string, setting: Setting) =>
  `${ownerRoot(target)}/settings/${setting}`;

export const ownerApi = {
  overview: (target: string, signal: AbortSignal) =>
    request<OwnerManagement>(ownerRoot(target), { signal }),
  management: (target: string, setting: Setting, signal: AbortSignal) =>
    request<SettingManagement>(settingRoot(target, setting), { signal }),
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
  preview: (
    target: string,
    setting: Setting,
    body: SettingEditInput,
    signal: AbortSignal,
  ) =>
    request<SettingPreview>(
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
  setting: Setting;
  changes: boolean;
  result: Promise<{ operation: OwnerOperation } | { error: unknown }> | null;
}
