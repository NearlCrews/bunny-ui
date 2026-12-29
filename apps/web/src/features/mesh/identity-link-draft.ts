import type { IdentityLinkCandidate } from "../../shared/identity-api";
import type { ReviewedWrite } from "./review-actions";

export type IdentityLinkDecision = (
  | { kind: "link"; members: string[]; labels: string[]; key: string }
  | { kind: "unlink"; groupId: string; revision: number; key: string }
) &
  ReviewedWrite;

export interface IdentityLinkDraft {
  nodeId: string;
  search: string;
  selected: IdentityLinkCandidate[];
  review: IdentityLinkDecision | null;
  reviewOpen: boolean;
}

export function emptyIdentityLinks(nodeId: string): IdentityLinkDraft {
  return {
    nodeId,
    search: "",
    selected: [],
    review: null,
    reviewOpen: false,
  };
}
