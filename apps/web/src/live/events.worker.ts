import { StreamHub, streamIO } from "./hub";
import { WorkerPorts } from "./worker-ports";

const ports = new WorkerPorts(new StreamHub(streamIO));

const scope = globalThis as unknown as {
  onconnect: ((event: MessageEvent) => void) | null;
};
scope.onconnect = (event) => {
  const port = event.ports[0];
  if (!port) return;
  const client = ports.connect(port);
  port.onmessage = (message: MessageEvent<unknown>) =>
    client.receive(message.data);
  port.onmessageerror = () => client.close();
  port.start();
};
