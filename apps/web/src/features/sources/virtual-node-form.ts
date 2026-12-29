import { MutationKey } from "../../shared/api";
import type { VirtualNode } from "../../shared/virtual-nodes-api";
import {
  defaultName,
  type VirtualNodeDraft,
  virtualNodeDraft,
} from "./virtual-nodes";

/** What a person entered. It stays while they visit another page of the phone app. */
export interface VirtualNodeForm {
  /**
   * The connection as it was when the form opened. A save names its version, so
   * it cannot undo what someone else changed since then.
   */
  node: VirtualNode | null;
  values: VirtualNodeDraft;
  /** Null until a person enters a name, so that the default follows the radio. */
  name: string | null;
  remote: boolean;
  target: string;
  /** The answers before a person changed one. */
  untouched: string;
  /** A save without an answer is repeated with the same key. */
  keys: MutationKey;
  saving: boolean;
  error: string;
  /** Someone else changed the connection, so this form cannot be saved. */
  outdated: boolean;
}

type Answers = Pick<VirtualNodeForm, "values" | "name" | "remote" | "target">;

const answers = ({ values, name, remote, target }: Answers): string =>
  JSON.stringify([{ ...values, enabled: null }, name, remote, target]);

export function virtualNodeForm(
  node: VirtualNode | null,
  sourceId?: string,
  port?: number,
): VirtualNodeForm {
  const values = virtualNodeDraft(node, sourceId, port);
  const start = {
    values,
    name: node ? values.name : null,
    remote: values.target_node_id !== null,
    target: values.target_node_id ?? "",
  };
  return {
    node,
    ...start,
    untouched: answers(start),
    keys: new MutationKey(),
    saving: false,
    error: "",
    outdated: false,
  };
}

/** Whether starting the form again would lose something. */
export const isEdited = (form: VirtualNodeForm): boolean =>
  form.saving || Boolean(form.error) || answers(form) !== form.untouched;

/** What the form asks the service to store. */
export const formBody = (
  form: VirtualNodeForm,
  radio: string,
): VirtualNodeDraft => ({
  ...form.values,
  name: form.name?.trim() || defaultName(radio),
  target_node_id: form.remote ? form.target.trim().toLowerCase() : null,
});

/** A change that the same person made beside the open form is no conflict. */
export function follow(
  form: VirtualNodeForm,
  before: VirtualNode,
  after: VirtualNode,
): void {
  if (form.outdated || form.node?.revision !== before.revision) return;
  form.node = after;
  form.values.enabled = after.settings.enabled === true;
  form.keys.reset();
}
