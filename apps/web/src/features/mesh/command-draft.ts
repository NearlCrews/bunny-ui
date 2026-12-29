import type {
  CommandPauseInput,
  CommandSubmitInput,
} from "../../shared/command-api";
import type { RequestChannel } from "./request-channel";
import type { ReviewedWrite } from "./review-actions";

export type CommandIntent = (
  | {
      kind: "submit";
      body: CommandSubmitInput;
      channel: RequestChannel;
      key: string;
      description: string;
    }
  | { kind: "control"; body: CommandPauseInput; key: string }
  | { kind: "cancel"; id: string; key: string }
) &
  ReviewedWrite;

export interface CommandDraft {
  nodeId: string;
  source: string;
  operation: CommandSubmitInput["operation"];
  channel: RequestChannel | null;
  review: CommandIntent | null;
  reviewOpen: boolean;
}

export function emptyCommandDraft(nodeId: string): CommandDraft {
  return {
    nodeId,
    source: "",
    operation: "traceroute",
    channel: null,
    review: null,
    reviewOpen: false,
  };
}
