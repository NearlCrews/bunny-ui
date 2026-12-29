import {
  createLayout,
  type LayoutRequest,
  type LayoutResponse,
} from "./layout";
import { GRAPH_TOO_LARGE } from "./messages";

const layout = createLayout();
const scope = globalThis as unknown as {
  onmessage: ((event: MessageEvent<LayoutRequest>) => void) | null;
  postMessage(message: LayoutResponse): void;
};
scope.onmessage = ({ data }) => {
  try {
    scope.postMessage({
      revision: data.revision,
      positions: [...layout(data)],
    });
  } catch {
    scope.postMessage({
      revision: data.revision,
      error: GRAPH_TOO_LARGE,
    });
  }
};
