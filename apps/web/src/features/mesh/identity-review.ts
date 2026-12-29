import type { IdentityKeyInput } from "../../shared/identity-api";
import type { ReviewedWrite } from "./review-actions";

export interface IdentityReviewDraft {
  nodeId: string;
  value: string;
  review: ({ body: IdentityKeyInput; key: string } & ReviewedWrite) | null;
  reviewOpen: boolean;
}

export function emptyIdentityReview(nodeId: string): IdentityReviewDraft {
  return { nodeId, value: "", review: null, reviewOpen: false };
}
