import {
  type APIRequestContext,
  expect,
  type Page,
  test,
} from "@playwright/test";
import { mockCommands, mockKey } from "./commands-mock";
import { fixtureMetadata, signInFixture } from "./fixture-auth";
import { CHANNEL, MessageService } from "./messages-mock";
import { expectReflow, expectTidy, settled } from "./page-checks";
import { at, node, PublicationMock, published } from "./publications-mock";
import { backLink, legendButton, openDetails } from "./workspace-controls";

let session: Awaited<ReturnType<APIRequestContext["storageState"]>>;

test.beforeAll(async ({ request }) => {
  session = await signInFixture(request);
});

test.beforeEach(async ({ context, page }) => {
  await context.addCookies(session.cookies);
  await page.route("**/*", async (route) => {
    const url = new URL(route.request().url());
    if (url.origin === fixtureMetadata.origin || url.protocol === "blob:")
      await route.continue();
    else await route.abort();
  });
});

test.afterEach(async ({ page }) => {
  await page.unrouteAll({ behavior: "wait" });
});

const mesh = "?network=fixture-meshtastic";
const phone = `/settings/phone/${node.id}`;
const ridge = `/map${mesh}&selected_kind=node&selected=fixture-ridge`;

/** An address, and the parts of it that hold a function of the first interface. */
const places: Record<string, [what: string, ...names: (string | RegExp)[]][]> =
  {
    [`/map${mesh}`]: [
      ["the list of radios", "Radios", /^Show all \d/],
      ["zoom", "Zoom in map", "Zoom out map"],
      ["pause", "Pause live updates"],
      ["filters", "Radio", "How the link is known", "Watched", "Clear filters"],
      ["the time range", "From (EST)", "Until (EST)"],
      ["show all links", "All known connections"],
      ["refresh", "Refresh now"],
    ],
    [`/nodes${mesh}`]: [
      ["search", "Find a radio"],
      ["your own radio", "Your radios"],
    ],
    [ridge]: [
      ["watch a radio", /^(Watch|Stop watching)$/],
      ["traceroute", "Send traceroute over radio"],
      ["ask about it", "Ask AI about this"],
      ["position", /^Place on the map/],
      ["commands", /^Remote requests/],
      ["trust", /^Public key/],
      ["linked identities", /^Previous IDs/],
      ["telemetry and evidence", /^Details/],
    ],
    [`${ridge}&selected_page=place`]: [
      ["a position by hand", "Latitude", "Longitude"],
    ],
    [`${ridge}&selected_page=requests`]: [
      ["a request", "Ask this radio for", "Ask", "Earlier requests"],
      ["the pause for all sending", "Pause all sending"],
    ],
    [`${ridge}&selected_page=key`]: [
      ["two keys", "Keep this key", "Trust the other key"],
      ["a key by hand", "Trust the key that I entered"],
    ],
    [`${ridge}&selected_page=ids`]: [["link an identity", "Find the other ID"]],
    [`${ridge}&selected_page=details`]: [
      ["telemetry", "Newest readings"],
      ["evidence of links", "Who hears whom"],
    ],
    [`/topology${mesh}`]: [
      ["the graph", "Show as a table", "All known connections"],
    ],
    [`/traffic${mesh}`]: [
      ["statistics", "Who sent the most", "Packets over time"],
      ["the packet list", "Single packets"],
      ["coverage", "When BunnyUI was listening"],
    ],
    [`/links${mesh}`]: [
      ["directional links", "Every report about a link"],
      ["one radio", "Show links of"],
      ["coverage", "When BunnyUI was listening"],
    ],
    "/messages": [
      ["direct messages", "Write to one radio"],
      ["storage of direct messages", /^Save direct messages/],
      ["deletion", "Delete all messages"],
      ["decoding", "Decode packets"],
    ],
    [`/messages/${CHANNEL}`]: [
      ["the history", "Message history", "Earlier messages"],
      ["sending", "Send"],
      [
        "storage of a channel",
        "Stop saving messages",
        "Delete all messages here",
      ],
    ],
    "/analysis": [
      ["a question", "Ask"],
      ["scope and period", "Period"],
      ["what is sent", "Show what would be sent"],
      ["calculated facts", /^Calculated facts/],
    ],
    "/rules": [
      ["the rules", "Your rules", "New rule"],
      ["pause", "Pause every rule"],
      [
        "airtime",
        "Each radio may send for (seconds an hour)",
        "All radios of one mesh group together (seconds an hour)",
      ],
    ],
    "/settings/alerts": [
      ["alerts", "Make your own", "Change or delete an alert"],
    ],
    "/sources": [
      ["the sources", "Connections"],
      ["add a source", "Add a connection", /^Set up by hand/],
    ],
    "/sources/settings": [
      ["direct radios", /^Meshtastic radio/],
      ["MeshCore", /^MeshCore radio/],
      ["MQTT", /^Custom MQTT server/],
      ["channels", /^Channel passwords/],
    ],
    "/settings/phone": [["virtual nodes", "Phone app"]],
    [phone]: [
      ["connected apps", "Connected apps"],
      ["settings", "Change settings"],
      ["names", /^Tailscale name/],
      ["turning it off, which allows deletion", "Turn off"],
    ],
    [`${phone}/settings`]: [
      ["the radio", "Name", "Radio"],
      ["limits", "Port", "Apps at the same time"],
    ],
    [`${phone}/name`]: [
      ["one name", /^Name ht-ridge/, "Turn off name", "Delete name"],
    ],
    [`${phone}/name/new`]: [
      ["a new name", "New Tailscale device name", "Add name"],
    ],
    "/settings/phone/token": [["the token", "New API access token"]],
    "/settings/messages": [["how long text is kept", "Keep message text for"]],
    "/settings/appearance": [
      ["colors", "Match this device", "Light", "Dark"],
      ["units", "Miles and Fahrenheit", "Kilometers and Celsius"],
      ["the map background", "Streets and place names"],
    ],
    "/settings/account": [
      ["the password", /^Password/],
      ["sessions", /^Signed-in browsers/],
      ["sign out", "Sign out"],
    ],
    "/settings/access": [
      ["credentials", "New API key"],
      ["audit", "The last 24 hours"],
    ],
    "/settings/storage": [
      ["the limit", "Storage limit in GB"],
      ["the reserve", "Always keep free on the disk, in GB"],
      ["history", "How complete each time is"],
      ["export", "Choose a download"],
    ],
    "/settings/analysis": [
      ["the provider", "OpenRouter key"],
      ["the model and its budgets", "Model", "For one day, in USD"],
      ["weather", "Add a place"],
    ],
    "/settings/plugins": [
      ["plugins", "Plugins"],
      ["the catalog", /^Component catalog/],
    ],
  };

/** A control or a named part, however it is built. */
const named = (page: Page, name: string | RegExp) => {
  const options = { name, exact: typeof name === "string" };
  return [
    "link",
    "button",
    "list",
    "region",
    "textbox",
    "searchbox",
    "spinbutton",
    "combobox",
    "checkbox",
    "switch",
    "radio",
    "heading",
    "group",
  ]
    .map((role) => page.getByRole(role as "link", options))
    .concat(
      page
        .getByLabel(name, options)
        .and(page.locator('input[type="password"]')),
    )
    .concat(page.locator("summary").filter({ hasText: name }))
    .reduce((all, next) => all.or(next))
    .first();
};

test("keeps a place for every function of the first interface", async ({
  page,
}) => {
  test.setTimeout(120_000);
  await new MessageService().install(page);
  const phones = new PublicationMock([published()]);
  phones.nodes = [
    {
      ...node,
      status: {
        ...node.status,
        sessions: [
          { id: "one", address: "192.0.2.21", connected_at: at, ready: true },
        ],
      },
    },
  ];
  await phones.install(page);
  await mockCommands(page);
  await mockKey(page);
  for (const [path, functions] of Object.entries(places))
    await test.step(path, async () => {
      await page.goto(path);
      await expect(
        page.locator("#main").getByRole("heading", { level: 1 }),
      ).toBeVisible();
      await settled(page);
      const advanced = page
        .locator("#main details.advanced:visible")
        .or(page.locator("details").filter({ has: legendButton(page) }));
      for (const [what, ...names] of functions)
        for (const name of names)
          await expect(async () => {
            for (const section of await advanced.all())
              await openDetails(section);
            await expect(named(page, name), `${what}: ${name}`).toBeVisible({
              timeout: 500,
            });
          }).toPass({ timeout: 15_000 });
      await expectTidy(page);
      await expectReflow(page);
    });
});

for (const [list, address, way, own] of [
  [
    "Sharing and access",
    "/settings/access",
    "New API key",
    "/settings/access/new",
  ],
  [
    "AI and weather",
    "/settings/analysis",
    "Add a place",
    "/settings/analysis/new-place",
  ],
] as const)
  test(`gives ${way} its own address, with a way back`, async ({ page }) => {
    await page.goto(address);
    await page.getByRole("link", { name: way, exact: true }).click();
    await expect(page).toHaveURL(new RegExp(`${own}$`));
    const heading = page.locator("#page-heading");
    await expect(heading).toHaveText(way);
    await page.reload();
    await expect(heading).toHaveText(way);
    await expect(backLink(page)).toHaveText(list);
    await backLink(page).click();
    await expect(heading).toHaveText(list);
    await expect(heading).toBeFocused();
    await page.goBack();
    await expect(heading).toHaveText(way);
  });
