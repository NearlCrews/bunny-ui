import type { MeshView } from "./features/mesh/query";
import { FLEET_PATH } from "./shared/navigation";
import type { RuleRoute } from "./shared/rule-route";

export type Place = "map" | "messages" | "analysis" | "settings";

export type Route =
  | MeshView
  | Place
  | "packets"
  | "facts"
  | "sources"
  | "connect"
  | "source-settings"
  | "source"
  | "new-radio"
  | "new-meshcore"
  | "new-server"
  | "channels"
  | "alerts"
  | "new-alert"
  | "phone"
  | "new-phone"
  | "phone-token"
  | "phone-connection"
  | "phone-settings"
  | "phone-name"
  | "new-phone-name"
  | "saved-messages"
  | "appearance"
  | "account"
  | "password"
  | "browsers"
  | "devices"
  | "updates"
  | RuleRoute
  | "fleet"
  | "storage"
  | "analysis-settings"
  | "new-place"
  | "access"
  | "new-key"
  | "plugins"
  | "catalog"
  | "not-found";

interface Page {
  path: string;
  title: string;
  /** The page that Back returns to. A main place has none. */
  parent?: Route;
  wide?: boolean;
  /** A narrow window opens it at its full height, as it does a wide page. */
  tall?: boolean;
}

export const PAGES: Record<Route, Page> = {
  map: { path: "/map", title: "Map" },
  messages: { path: "/messages", title: "Messages", wide: true, tall: true },
  analysis: { path: "/analysis", title: "Ask", tall: true },
  settings: { path: "/settings", title: "Settings" },
  nodes: { path: "/nodes", title: "All radios", parent: "map" },
  packets: { path: "/packets", title: "Latest packets", parent: "map" },
  facts: {
    path: "/analysis/facts",
    title: "Calculated facts",
    parent: "analysis",
    wide: true,
  },
  sources: {
    path: "/sources",
    title: "Connections",
    parent: "settings",
    tall: true,
  },
  connect: {
    path: "/sources/add",
    title: "Add a connection",
    parent: "sources",
    tall: true,
  },
  "source-settings": {
    path: "/sources/settings",
    title: "Set up by hand",
    parent: "sources",
    tall: true,
  },
  // Back leads to the list of connections.
  source: { path: "", title: "Connection", parent: "sources", tall: true },
  "new-radio": {
    path: "/sources/settings/new-radio",
    title: "New Meshtastic radio",
    parent: "source-settings",
    tall: true,
  },
  "new-meshcore": {
    path: "/sources/settings/new-meshcore",
    title: "New MeshCore radio",
    parent: "source-settings",
    tall: true,
  },
  "new-server": {
    path: "/sources/settings/new-server",
    title: "Custom MQTT server",
    parent: "source-settings",
    tall: true,
  },
  channels: {
    path: "/sources/settings/channels",
    title: "Channel passwords",
    parent: "source-settings",
    tall: true,
  },
  alerts: {
    path: "/settings/alerts",
    title: "Alerts",
    parent: "settings",
    tall: true,
  },
  "new-alert": {
    path: "/settings/alerts/new",
    title: "Tell me when",
    parent: "alerts",
    tall: true,
  },
  phone: {
    path: "/settings/phone",
    title: "Phone app",
    parent: "settings",
    tall: true,
  },
  "new-phone": {
    path: "/settings/phone/new",
    title: "New phone connection",
    parent: "phone",
    tall: true,
  },
  "phone-token": {
    path: "/settings/phone/token",
    title: "Tailscale token",
    parent: "phone",
    tall: true,
  },
  // Below one connection, so none of these has a fixed address.
  "phone-connection": {
    path: "",
    title: "Phone connection",
    parent: "phone",
    tall: true,
  },
  "phone-settings": {
    path: "",
    title: "Change settings",
    parent: "phone-connection",
    tall: true,
  },
  "phone-name": {
    path: "",
    title: "Tailscale name",
    parent: "phone-connection",
    tall: true,
  },
  "new-phone-name": {
    path: "",
    title: "New Tailscale name",
    parent: "phone-name",
    tall: true,
  },
  "saved-messages": {
    path: "/settings/messages",
    title: "Saved messages",
    parent: "settings",
    tall: true,
  },
  // It stays at half height, so the map shows each choice.
  appearance: {
    path: "/settings/appearance",
    title: "Appearance",
    parent: "settings",
  },
  account: {
    path: "/settings/account",
    title: "Account",
    parent: "settings",
    tall: true,
  },
  password: {
    path: "/settings/account/password",
    title: "Password",
    parent: "account",
    tall: true,
  },
  browsers: {
    path: "/settings/account/browsers",
    title: "Signed-in browsers",
    parent: "account",
    tall: true,
  },
  devices: {
    path: "/settings/devices",
    title: "Other devices",
    parent: "settings",
    tall: true,
  },
  updates: {
    path: "/settings/updates",
    title: "Updates",
    parent: "settings",
    tall: true,
  },
  traffic: {
    path: "/traffic",
    title: "Traffic",
    parent: "settings",
    wide: true,
  },
  links: { path: "/links", title: "Links", parent: "settings", wide: true },
  topology: { path: "/topology", title: "Topology", parent: "settings" },
  rules: { path: "/rules", title: "Rules", parent: "settings", wide: true },
  rule: { path: "", title: "Rule", parent: "rules", wide: true },
  "rule-new": {
    path: "/rules/new",
    title: "Choose a starting point",
    parent: "rules",
    wide: true,
  },
  "rule-new-edit": {
    path: "/rules/new/edit",
    title: "New rule",
    parent: "rule-new",
    wide: true,
  },
  "rule-new-json": {
    path: "/rules/new/edit/json",
    title: "Rule as JSON",
    parent: "rule-new-edit",
    wide: true,
  },
  "rule-activity": { path: "", title: "Activity", parent: "rule", wide: true },
  "rule-edit": { path: "", title: "Edit rule", parent: "rule", wide: true },
  "rule-json": {
    path: "",
    title: "Rule as JSON",
    parent: "rule-edit",
    wide: true,
  },
  "rule-preview": { path: "", title: "Preview", parent: "rule", wide: true },
  fleet: {
    path: FLEET_PATH,
    title: "Radio management",
    parent: "settings",
    wide: true,
  },
  storage: {
    path: "/settings/storage",
    title: "Storage",
    parent: "settings",
    wide: true,
  },
  "analysis-settings": {
    path: "/settings/analysis",
    title: "AI and weather",
    parent: "settings",
    wide: true,
  },
  "new-place": {
    path: "/settings/analysis/new-place",
    title: "Add a place",
    parent: "analysis-settings",
    tall: true,
  },
  access: {
    path: "/settings/access",
    title: "Sharing and access",
    parent: "settings",
    wide: true,
  },
  "new-key": {
    path: "/settings/access/new",
    title: "New key",
    parent: "access",
    tall: true,
  },
  plugins: {
    path: "/settings/plugins",
    title: "Plugins",
    parent: "settings",
    wide: true,
  },
  catalog: { path: "/catalog", title: "Component catalog" },
  "not-found": { path: "", title: "Page not found", parent: "map" },
};

export const PLACES = ["map", "messages", "analysis", "settings"] as const;

const byPath = new Map(
  Object.entries(PAGES).map(([route, page]) => [page.path, route as Route]),
);

/** The pages of one connection for the phone app, by what follows its ID. */
const PHONE_PAGES: Record<string, Route> = {
  "": "phone-connection",
  "/settings": "phone-settings",
  "/name": "phone-name",
  "/name/new": "new-phone-name",
};

const RULE_PAGES: Record<string, Route> = {
  "": "rule",
  "/activity": "rule-activity",
  "/edit": "rule-edit",
  "/edit/json": "rule-json",
  "/preview": "rule-preview",
};

export function routeFor(path: string): Route {
  if (path === "/") return "map";
  const known = byPath.get(path);
  if (known && path) return known;
  // Each step has its own address, so a reload and Back keep the place.
  if (/^\/sources\/add\/[^/]+$/.test(path)) return "connect";
  if (/^\/sources\/settings\/[^/]+$/.test(path)) return "source";
  const fleet =
    /^\/settings\/radios\/([^/]+)(?:\/access(?:\/(?:display|remote|preset|restart))?|\/settings\/(?:name|display|remote|preset|restart)|\/activity\/(?:pending\/)?[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})?$/.exec(
      path,
    );
  if (fleet?.[1]) {
    try {
      decodeURIComponent(fleet[1]);
      return "fleet";
    } catch {
      return "not-found";
    }
  }
  const phone = /^\/settings\/phone\/[^/]+(.*)$/.exec(path)?.[1];
  if (phone !== undefined) return PHONE_PAGES[phone] ?? "not-found";
  const rule = /^\/rules\/([^/]+)(.*)$/.exec(path);
  if (rule)
    return rule[1] === "new"
      ? "not-found"
      : (RULE_PAGES[rule[2] ?? ""] ?? "not-found");
  // One conversation or question thread has its own address.
  const item = /^\/(messages|analysis)\/[^/]+$/.exec(path)?.[1];
  return (item as Route | undefined) ?? "not-found";
}

/** A narrow window opens a table, a form, or a conversation at its full height. */
export function opensTall(path: string): boolean {
  const route = routeFor(path);
  const { wide, parent, tall } = PAGES[route];
  return Boolean(tall || (wide && parent));
}

export function childId(path: string, parent: Route): string | null {
  const prefix = `${PAGES[parent].path}/`;
  return path.startsWith(prefix) ? path.slice(prefix.length) || null : null;
}

/** The main place that a page belongs to. */
export function placeOf(route: Route): Place {
  const { parent } = PAGES[route];
  return parent ? placeOf(parent) : (route as Place);
}

/** Where Back leads. An open item leads to its list. */
export function backFrom(path: string): Route | undefined {
  const route = routeFor(path);
  const page = PAGES[route];
  return page.path && path !== "/" && path !== page.path ? route : page.parent;
}
