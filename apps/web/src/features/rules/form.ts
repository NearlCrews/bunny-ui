import { getContext, setContext } from "svelte";
import type { ChannelNames } from "../../shared/channel-names";
import type { RuleCatalog } from "../../shared/rules-api";
import type { MeshNode, MeshSource } from "../../shared/types";

/** What every field of the open rule shares. Getters keep each read reactive. */
export interface RuleForm {
  readonly disabled: boolean;
  readonly catalog: RuleCatalog;
  readonly nodes: readonly MeshNode[];
  readonly sources: readonly MeshSource[];
  /** The names of the channels in the mesh of the rule. */
  readonly channels: ChannelNames;
  problem: (path: string) => string;
}

const key = Symbol("rule form");

export const shareRuleForm = (form: RuleForm): RuleForm =>
  setContext(key, form);
export const ruleForm = (): RuleForm => getContext<RuleForm>(key);
