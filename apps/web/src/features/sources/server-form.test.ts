import { describe, expect, it } from "vitest";
import type { MqttSource, SourceCheck } from "../../shared/sources-api";
import { checkText } from "./check-text";
import { commonProblems } from "./common-form";
import { serverBody, serverDraft, serverProblems } from "./server-form";

const source: MqttSource = {
  id: "m",
  revision: 7,
  client_id: "bunnyui-m",
  credentials_set: true,
  settings: {
    name: "Region",
    network_id: "n",
    hostname: "mqtt.example.invalid",
    topics: ["msh/EU_868/2/e/#"],
    enabled: true,
  },
};

describe("the form of a server", () => {
  it("stores a new server turned off, with encryption and its usual port", () => {
    const draft = serverDraft(null, []);
    expect(
      serverBody({ ...draft, hostname: " mqtt.example.invalid " }, null),
    ).toMatchObject({
      hostname: "mqtt.example.invalid",
      enabled: false,
      tls: true,
      allow_insecure: false,
      port: 8883,
    });
  });

  it("sends a sign-in only when somebody typed one", () => {
    const draft = serverDraft(source, []);
    const kept = serverBody(draft, source);
    expect(kept).toMatchObject({ enabled: true, revision: 7 });
    expect(kept).not.toHaveProperty("credentials");
    expect(serverBody({ ...draft, username: "a" }, source).credentials).toEqual(
      {
        username: "a",
        password: "",
      },
    );
  });

  it("shows its port, and keeps an unusual one", () => {
    const draft = serverDraft(source, []);
    expect(draft.port).toBe("8883");
    expect(
      serverBody({ ...draft, encrypted: false, port: "1883" }, source),
    ).toMatchObject({ tls: false, allow_insecure: true, port: 1883 });
    expect(serverProblems({ ...draft, port: "" }).port).toBeTruthy();
    const unusual = {
      ...source,
      settings: { ...source.settings, port: 9001 },
    };
    expect(serverDraft(unusual, []).port).toBe("9001");
  });

  it("reads one topic from each line, and refuses none, too many, and repeats", () => {
    const draft = serverDraft(source, []);
    const topics = (text: string) => ({ ...draft, topics: text });
    expect(serverBody(topics(" a/# \r\n\n b/# "), null).topics).toEqual([
      "a/#",
      "b/#",
    ]);
    expect(serverProblems(topics("a/#\nb/#"))).toEqual({});
    expect(serverProblems(topics(" \n")).topics).toBeTruthy();
    expect(serverProblems(topics("a/#\na/#")).topics).toContain("only once");
    expect(
      serverProblems(
        topics(Array.from({ length: 17 }, (_, n) => `t/${n}`).join("\n")),
      ).topics,
    ).toContain("1 to 16");
  });

  it("needs a name, a mesh, and a whole number of reports", () => {
    const draft = serverDraft(null, []);
    expect(
      Object.keys(
        commonProblems({ ...draft, newNetwork: " ", perSecond: "1.5" }),
      ),
    ).toEqual(["name", "network", "perSecond"]);
    expect(commonProblems({ ...draft, name: "Region" })).toEqual({});
  });
});

describe("the result of a test", () => {
  const check = (values: Partial<SourceCheck>): SourceCheck => ({
    id: "k",
    source_id: "m",
    revision: 7,
    state: "succeeded",
    ...values,
  });

  it("never lets an old test speak for the present settings", () => {
    expect(checkText(check({ revision: 6 }), 7)).toContain("other settings");
  });

  it("claims no radio, and says what to do after a failure", () => {
    expect(checkText(check({}), 7)).toContain("nothing about a radio");
    expect(
      checkText(check({ state: "failed", code: "not_authorized" }), 7),
    ).toBe(
      "The test failed. Check the server, the sign-in, the topics, and the encryption. Reason: Not authorized.",
    );
    const states = ["queued", "expired", "superseded", "a_future_state"];
    expect(
      new Set(states.map((state) => checkText(check({ state }), 7))).size,
    ).toBe(4);
  });
});
