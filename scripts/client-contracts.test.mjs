import assert from "node:assert/strict";
import test from "node:test";
import { createSseClient } from "../contracts/foundation-client/core/serverSentEvents.gen.ts";

const options = { url: "https://fixture.invalid/api/v1/events" };
const encoder = new TextEncoder();

test("an event keeps its name, cursor, and payload across split CRLF pairs", async () => {
  const body = new ReadableStream({
    start(controller) {
      const frame = 'id: epoch:2\r\nevent: update\r\ndata: {"value":1}\r\n\r\n';
      for (const character of frame)
        controller.enqueue(encoder.encode(character));
      controller.close();
    },
  });
  const events = [];
  const { stream } = createSseClient({
    ...options,
    fetch: async () => new Response(body),
    onSseEvent: (event) => events.push(event),
  });
  assert.deepEqual(await Array.fromAsync(stream), [{ value: 1 }]);
  assert.equal(events.length, 1);
  assert.equal(events[0].event, "update");
  assert.equal(events[0].id, "epoch:2");
});

test("ending an event subscription cancels its open response", async () => {
  let canceled = false;
  const body = new ReadableStream({
    start(controller) {
      controller.enqueue(encoder.encode('data: "first"\n\n'));
    },
    cancel() {
      canceled = true;
    },
  });
  const { stream } = createSseClient({
    ...options,
    fetch: async () => new Response(body),
  });
  assert.deepEqual(await stream.next(), { done: false, value: "first" });
  await stream.return();
  assert.equal(canceled, true);
});
