import { describe, expect, it } from "vitest";
import type { AttentionItem } from "../../shared/rules-api";
import {
  batteryWords,
  byRecency,
  connectionWords,
  findLooks,
  foundRadios,
  heardBefore,
  isSmall,
  lineSentence,
  longAgo,
  matchesRadio,
  newestReception,
  pairLinks,
  radiosHeading,
  radiosSummary,
  shortAgo,
} from "./radio-words";
import type { Workspace, WorkspaceLink, WorkspaceNode } from "./types";

const NOW = "2026-12-26T12:00:00Z";
const ago = (minutes: number): string =>
  new Date(Date.parse(NOW) - minutes * 60_000).toISOString();

const radio = (id: string, extra: Partial<WorkspaceNode> = {}) =>
  ({
    id,
    name: id,
    protocol: "meshtastic",
    context_only: false,
    watched: false,
    last_heard: ago(5),
    heard_via: "direct",
    heard_snr_db: 5,
    ...extra,
  }) as WorkspaceNode;

/** The server sends the level as a fraction. */
const battery = (percent: number | null, minutes = 10, external = false) => ({
  level: percent === null ? null : percent / 100,
  external_power: external,
  observed_at: ago(minutes),
});

const lastDay = { since: ago(24 * 60), until: NOW };
const mesh = (nodes: WorkspaceNode[], extra: Partial<Workspace> = {}) =>
  ({
    range: lastDay,
    default_range: lastDay,
    filters: {},
    nodes,
    links: [],
    sources: [],
    reference_time: NOW,
    statistics: { nodes: nodes.filter((node) => !node.context_only).length },
    bounds: { nodes_truncated: false },
    ...extra,
  }) as unknown as Workspace;

const crowd = (count: number) =>
  Array.from({ length: count }, (_, index) => radio(`crowd-${index}`));

describe("times in plain words", () => {
  it.each([
    [0, "just now", "Just now"],
    [1, "1 min ago", "1 minute ago"],
    [59, "59 min ago", "59 minutes ago"],
    [60, "1 h ago", "1 hour ago"],
    [47 * 60, "47 h ago", "47 hours ago"],
    [48 * 60, "2 days ago", "2 days ago"],
  ])("says that %d minutes passed", (minutes, short, long) => {
    expect(shortAgo(ago(minutes), NOW)).toBe(short);
    expect(longAgo(ago(minutes), NOW)).toBe(long);
  });

  it("does not count back from a time in the future", () => {
    expect(shortAgo(ago(-30), NOW)).toBe("just now");
  });
});

describe("how a radio is connected", () => {
  it.each([
    [{ own_source_id: "source" }, "Your radio"],
    [{ heard_snr_db: 0 }, "Heard directly, strong"],
    [{ heard_snr_db: -0.25 }, "Heard directly"],
    [{ heard_snr_db: -15 }, "Heard directly"],
    [{ heard_snr_db: -15.25 }, "Heard directly, weak"],
    [{ heard_snr_db: null }, "Heard directly"],
    [{ heard_via: "indirect" }, "Not heard directly"],
    [{ heard_via: "internet" }, "Over MQTT"],
    [{ heard_via: null }, "Not heard lately"],
  ] as [Partial<WorkspaceNode>, string][])("%j", (extra, words) => {
    expect(connectionWords(radio("a", extra))).toBe(words);
  });

  it("does not claim a battery level that nobody reported", () => {
    const words = (value?: ReturnType<typeof battery>) =>
      batteryWords(radio("a", { battery: value ?? null }), NOW);
    expect(words()).toBe("Not reported");
    expect(words(battery(0))).toBe("0%");
    expect(words({ ...battery(0), level: 0.886 })).toBe("89%");
    expect(words({ ...battery(0), level: 1 })).toBe("100%");
    expect(words(battery(null, 10, true))).toBe("Plugged in");
    expect(words(battery(88, 24 * 60))).toBe("88%");
    expect(words(battery(88, 72 * 60))).toBe("88%, 3 days ago");
    expect(
      batteryWords(radio("a", { battery: battery(88, 72 * 60) }), NOW, true),
    ).toMatch(/^88%, Dec 23, \d+:\d\d [AP]M$/);
  });
});

describe("the radios that need a look", () => {
  const looks = (nodes: WorkspaceNode[], extra: Partial<Workspace> = {}) =>
    Object.fromEntries(
      [...findLooks(mesh(nodes, extra))].map(([id, look]) => [
        id,
        [look.text, look.value].filter(Boolean).join(" "),
      ]),
    );

  it("names a low battery only while its report is recent and it has no other power", () => {
    expect(
      looks([
        radio("low", { battery: battery(19) }),
        radio("enough", { battery: battery(20) }),
        radio("powered", { battery: battery(5, 10, true) }),
        radio("old-report", { battery: battery(5, 25 * 60) }),
      ]),
    ).toEqual({ low: "Battery is low 19%" });
  });

  it("keeps to own and watched radios in a large mesh", () => {
    const low = { battery: battery(10) };
    expect(
      looks([
        ...crowd(30),
        radio("other", low),
        radio("own", { ...low, own_source_id: "source" }),
        radio("watched", { ...low, watched: true }),
      ]),
    ).toEqual({ own: "Battery is low 10%", watched: "Battery is low 10%" });
  });

  it("keeps a watched radio that nobody heard, but judges only the usual, whole view", () => {
    const watched = (minutes: number | null) =>
      radio("watched", {
        watched: true,
        last_heard: minutes === null ? null : ago(minutes),
      });
    expect(looks([watched(23 * 60)])).toEqual({
      watched: "Quiet for 23 hours",
    });
    expect(looks([watched(null)])).toEqual({
      watched: "Not heard in the last 24 hours",
    });
    for (const node of [watched(null), watched(23 * 60)])
      for (const extra of [
        { range: { since: ago(72 * 60), until: ago(48 * 60) } },
        { filters: { source: "attic" } },
        { filters: { connection: "mqtt" } },
        { filters: { evidence: "traceroute" } },
      ] as unknown as Partial<Workspace>[])
        expect(looks([node], extra)).toEqual({});
    // The filters did not ask for the end of a link, so its times are unknown.
    expect(looks([{ ...watched(null), context_only: true }])).toEqual({});
    expect(
      looks([watched(null)], {
        filters: { watched: true },
      } as unknown as Partial<Workspace>),
    ).toEqual({ watched: "Not heard in the last 24 hours" });
  });

  it("puts a lost connection before anything else", () => {
    const own = radio("own", {
      own_source_id: "source",
      battery: battery(3),
    });
    const sources = (state: string) =>
      ({ sources: [{ id: "source", state }] }) as unknown as Partial<Workspace>;
    expect(looks([own], sources("retrying"))).toEqual({ own: "Disconnected" });
    expect(looks([own], sources("connecting"))).toEqual({
      own: "Battery is low 3%",
    });
  });

  it("notices a watched radio that went quiet, and an alert", () => {
    const quiet = { last_heard: ago(7 * 60) };
    expect(
      looks([radio("watched", { ...quiet, watched: true }), radio("b", quiet)]),
    ).toEqual({ watched: "Quiet for 7 hours" });
    const alert = { node_id: "b", title: "Battery rule" } as AttentionItem;
    expect(findLooks(mesh([radio("b")]), [alert]).get("b")?.text).toBe(
      "Battery rule",
    );
  });
});

describe("the heading of the list", () => {
  const own = radio("own", { own_source_id: "source" });
  const summary = (data: Workspace) => radiosSummary(data, findLooks(data));

  it("counts the radios without the person's own", () => {
    expect(radiosHeading(mesh([own, radio("a")]))).toBe("1 radio nearby");
    expect(radiosHeading(mesh([own, ...crowd(25)]))).toBe("25 radios nearby");
    expect(radiosHeading(mesh([own, ...crowd(26)]))).toBe("26 radios");
    expect(isSmall(mesh([own, ...crowd(25)]))).toBe(true);
  });

  it("counts what the filters found, with the person's own radios", () => {
    const data = mesh([own, radio("end", { context_only: true })]);
    expect(radiosHeading(data, true)).toBe("1 radio found");
    expect(foundRadios(data)).toEqual([own]);
    expect(radiosSummary(data, new Map(), foundRadios(data))).toBe(
      "Heard in the last hour.",
    );
    expect(radiosSummary(mesh([]), new Map())).toBe("");
  });

  it("does not call a radio nearby that came over MQTT", () => {
    expect(radiosHeading(mesh([radio("a", { heard_via: "internet" })]))).toBe(
      "1 radio",
    );
  });

  it("does not count the end of a link that no filter matched", () => {
    const end = radio("end", { context_only: true });
    expect(radiosHeading(mesh([own, radio("a"), end]))).toBe("1 radio nearby");
  });

  it("says how many are recent, and how many batteries are low", () => {
    expect(summary(mesh([own, ...crowd(3)]))).toBe(
      "All heard in the last hour.",
    );
    expect(
      summary(mesh([...crowd(2), radio("old", { last_heard: ago(60) })])),
    ).toBe("2 heard in the last hour.");
    expect(summary(mesh([radio("old", { last_heard: null })]))).toBe(
      "None heard in the last hour.",
    );
    expect(summary(mesh([radio("a", { battery: battery(5) })]))).toBe(
      "Heard in the last hour. One battery is low.",
    );
  });

  it("says when the list is only the first part", () => {
    const data = mesh(crowd(30), {
      statistics: { nodes: 9000 },
      bounds: { nodes_truncated: true },
    } as unknown as Partial<Workspace>);
    expect(radiosHeading(data)).toBe("9,000 radios");
    expect(summary(data)).toBe("The list has the first 30.");
  });
});

describe("finding and ordering radios", () => {
  it("matches the name, the native id, and the id, in any case", () => {
    const node = radio("meshtastic:0a", {
      name: "Cedar Ridge",
      native_id: "!0000000a",
    });
    for (const text of ["ridge", " CEDAR ", "!0000000A", "tic:0a", ""])
      expect(matchesRadio(node, text)).toBe(true);
    expect(matchesRadio(node, "harbor")).toBe(false);
  });

  it("puts the most recent first and never heard last, with one order for equal times", () => {
    const nodes = [
      radio("never", { last_heard: null }),
      radio("b"),
      radio("newest", { last_heard: ago(1) }),
      radio("a"),
    ];
    expect(nodes.toSorted(byRecency).map(({ id }) => id)).toEqual([
      "newest",
      "a",
      "b",
      "never",
    ]);
    expect(newestReception(mesh(nodes))).toBe(ago(1));
    expect(newestReception(mesh([]))).toBeNull();
  });
});

describe("who hears whom", () => {
  const link = (snr_db: number | null, evidence = "local_reception") =>
    ({
      transmitter: "Attic",
      receiver: "Barn",
      evidence,
      snr_db,
    }) as WorkspaceLink;
  const back = (snr_db: number | null) =>
    ({
      ...link(snr_db),
      transmitter: "Barn",
      receiver: "Attic",
    }) as WorkspaceLink;
  const say = (one: WorkspaceLink, other: WorkspaceLink | null = null) =>
    lineSentence(one, other, (id) => id);

  it("claims only the directions that were heard", () => {
    expect(say(link(3))).toBe("Barn hears Attic well.");
    expect(say(link(-18))).toBe("Barn hears Attic only faintly.");
    expect(say(link(3), back(1))).toBe("Attic and Barn hear each other well.");
    expect(say(link(3), back(-18))).toBe(
      "Barn hears Attic well. Attic hears Barn only faintly.",
    );
  });

  it("says when no signal is known, and in which direction", () => {
    expect(say(link(-4))).toBe("Barn hears Attic.");
    expect(say(link(-4), back(-6))).toBe("Attic and Barn hear each other.");
    expect(say(link(null))).toBe("Barn hears Attic. The signal is unknown.");
    expect(say(link(null), back(null))).toBe(
      "Attic and Barn hear each other. The signal is unknown.",
    );
    expect(say(link(null), back(-6))).toBe(
      "Attic and Barn hear each other. The signal from Attic to Barn is unknown.",
    );
    expect(say(link(3), back(null))).toBe(
      "Barn hears Attic well. Attic hears Barn. The signal from Barn to Attic is unknown.",
    );
  });

  it("takes the newest report of each direction, whichever one was opened", () => {
    const at = (item: WorkspaceLink, id: string, minutes: number) => ({
      ...item,
      id,
      observed_at: ago(minutes),
    });
    const old = at(link(-18, "reported_neighbor"), "old", 20 * 60);
    const fresh = at(link(5), "fresh", 2);
    const reply = at(back(3), "reply", 60);
    const guess = at(link(null, "inferred"), "guess", 1);
    const all = [old, guess, reply, fresh];
    for (const opened of [old, fresh, guess])
      expect(pairLinks(all, opened)).toEqual({
        link: fresh,
        reverse: reply,
        latest: ago(2),
      });
    expect(pairLinks(all, reply)).toEqual({
      link: reply,
      reverse: fresh,
      latest: ago(2),
    });
    expect(pairLinks([guess, reply], guess)).toEqual({
      link: reply,
      reverse: null,
      latest: ago(60),
    });
    // A retained link can be missing from the newest result.
    expect(pairLinks([reply], old)).toEqual({
      link: old,
      reverse: reply,
      latest: ago(60),
    });
    expect(pairLinks([], old)).toEqual({
      link: old,
      reverse: null,
      latest: ago(20 * 60),
    });
  });

  it("claims no signal for a hop over MQTT, and prefers what a radio heard", () => {
    const hop = (item: WorkspaceLink, id: string, minutes: number) => ({
      ...item,
      id,
      evidence: "traceroute_mqtt",
      observed_at: ago(minutes),
    });
    const there = hop(link(null), "there", 1);
    const again = hop(back(null), "again", 2);
    expect(say(there)).toBe(
      "A route went from Attic to Barn over MQTT, not by radio.",
    );
    expect(say(there, again)).toBe(
      "A route went between Attic and Barn over MQTT, not by radio.",
    );
    expect(pairLinks([there, again], again)).toEqual({
      link: again,
      reverse: there,
      latest: ago(1),
    });
    const heard = { ...back(3), id: "heard", observed_at: ago(600) };
    expect(pairLinks([there, again, heard], there)).toEqual({
      link: heard,
      reverse: null,
      latest: ago(600),
    });
    // An older hop without a signal proves nothing, so the route over MQTT stays.
    const unmeasured = { ...link(null, "traceroute"), observed_at: ago(300) };
    expect(pairLinks([unmeasured, there, again], unmeasured)).toEqual({
      link: there,
      reverse: again,
      latest: ago(1),
    });
  });

  it("marks a guess as a guess", () => {
    expect(say(link(null, "inferred"))).toBe(
      "Barn probably hears Attic. Nobody reported it.",
    );
  });
});

it("says who heard a radio that sent nothing since the connection", () => {
  const own = radio("own", { own_source_id: "src-1", name: "Harbor Light" });
  const quiet = radio("quiet", { heard_via: null, last_heard: null });
  const line = (minutes: number, extra: Partial<WorkspaceLink> = {}) =>
    ({
      id: `l${minutes}`,
      transmitter: "quiet",
      receiver: "own",
      evidence: "local_reception",
      observed_at: ago(minutes),
      ...extra,
    }) as WorkspaceLink;
  const data = mesh([own, quiet], { links: [line(180), line(40)] });
  expect(heardBefore(data, quiet)).toBe(
    "Harbor Light heard it directly, 40 minutes ago",
  );
  expect(heardBefore(data, { ...quiet, heard_via: "internet" })).toBeNull();
  // No radio heard a hop over MQTT.
  const hop = line(5, { evidence: "traceroute_mqtt" });
  expect(heardBefore(mesh([own, quiet], { links: [hop] }), quiet)).toBeNull();
  // What the quiet radio heard itself says nothing about who hears it.
  const reverse = line(5, { transmitter: "own", receiver: "quiet" });
  expect(
    heardBefore(mesh([own, quiet], { links: [reverse] }), quiet),
  ).toBeNull();
});
