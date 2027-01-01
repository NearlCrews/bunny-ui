import { describe, expect, it } from "vitest";
import {
  backFrom,
  opensTall,
  PAGES,
  PLACES,
  placeOf,
  type Route,
  routeFor,
} from "./routes";

import { fleetHref } from "./shared/navigation";

const routes = Object.keys(PAGES) as Route[];

describe("routes", () => {
  it("finds every page by its own address", () => {
    for (const route of routes.filter((item) => PAGES[item].path))
      expect(routeFor(PAGES[route].path)).toBe(route);
  });

  it("opens the map at the root, and one item inside its list", () => {
    expect(routeFor("/")).toBe("map");
    expect(routeFor("/rules/rule-1")).toBe("rule");
    expect(routeFor("/messages/conversation-1")).toBe("messages");
    expect(routeFor("/analysis/thread-1")).toBe("analysis");
    expect(routeFor("/analysis/facts")).toBe("facts");
    expect(routeFor("/sources/add/usb")).toBe("connect");
    expect(routeFor("/sources/settings/source-1")).toBe("source");
    expect(routeFor("/sources/settings/new-radio")).toBe("new-radio");
    expect(routeFor("/sources/settings/channels")).toBe("channels");
    expect(routeFor("/settings/phone/new")).toBe("new-phone");
    expect(routeFor("/settings/phone/token")).toBe("phone-token");
    expect(routeFor("/settings/phone/one")).toBe("phone-connection");
    expect(routeFor("/settings/phone/one/settings")).toBe("phone-settings");
    expect(routeFor("/settings/phone/one/name")).toBe("phone-name");
    expect(routeFor("/settings/phone/one/name/new")).toBe("new-phone-name");
  });

  it.each([
    ["/rules/new", "rule-new", "rules"],
    ["/rules/new/edit", "rule-new-edit", "rule-new"],
    ["/rules/new/edit/json", "rule-new-json", "rule-new-edit"],
    ["/rules/a", "rule", "rules"],
    ["/rules/a/activity", "rule-activity", "rule"],
    ["/rules/a/edit", "rule-edit", "rule"],
    ["/rules/a/edit/json", "rule-json", "rule-edit"],
    ["/rules/a/preview", "rule-preview", "rule"],
  ])("opens %s at full height with its parent", (path, route, parent) => {
    expect(routeFor(path)).toBe(route);
    expect(backFrom(path)).toBe(parent);
    expect(opensTall(path)).toBe(true);
  });

  it("keeps the fleet and an opaque radio ID inside Settings", () => {
    const target = fleetHref("fictional:ridge?7");
    expect(target).toBe("/settings/radios/fictional%3Aridge%3F7");
    expect(routeFor(target)).toBe("fleet");
    expect(backFrom(target)).toBe("fleet");
    expect(backFrom("/settings/radios")).toBe("settings");
    expect(opensTall(target)).toBe(true);
    expect(routeFor(`${target}/access`)).toBe("fleet");
    expect(routeFor(`${target}/access/display`)).toBe("fleet");
    for (const setting of ["remote", "preset", "restart"]) {
      expect(routeFor(`${target}/access/${setting}`)).toBe("fleet");
      expect(routeFor(`${target}/settings/${setting}`)).toBe("fleet");
    }
    expect(routeFor(`${target}/access/raw`)).toBe("not-found");
    expect(routeFor(`${target}/settings/name`)).toBe("fleet");
    expect(routeFor(`${target}/settings/display`)).toBe("fleet");
    const receipt = "695e9d52-bfd4-4bfe-96c5-7da3a7634c01";
    expect(routeFor(`${target}/activity/${receipt}`)).toBe("fleet");
    expect(routeFor(`${target}/activity/pending/${receipt}`)).toBe("fleet");
    expect(routeFor(`${target}/settings/raw`)).toBe("not-found");
  });

  it("does not guess an unknown address", () => {
    for (const path of [
      "",
      "/unknown",
      "/rules/",
      "/rules/a/b",
      "/rules/new/activity",
      "/rules/a/edit/json/more",
      "/sources/a",
      "/settings/radios/",
      "/settings/radios/one/settings",
      "/settings/radios/%E2",
      `/settings/radios/one/activity/${"-".repeat(36)}`,
      "/settings/phone/",
      "/settings/phone/one/",
      "/settings/phone/one/other",
      "/settings/phone/one/name/new/more",
    ])
      expect(routeFor(path)).toBe("not-found");
  });

  it("puts every page in the shell into one of the four places", () => {
    for (const route of routes.filter((item) => item !== "catalog"))
      expect(PLACES).toContain(placeOf(route));
    expect(placeOf("facts")).toBe("analysis");
    expect(placeOf("nodes")).toBe("map");
    expect(placeOf("storage")).toBe("settings");
  });

  it("opens a table, a form, and a conversation at the full height", () => {
    for (const path of [
      "/traffic",
      "/sources/add/usb",
      "/sources/settings/new-server",
      "/sources/settings/source-1",
      "/messages",
      "/messages/one",
      "/analysis",
      "/settings/phone/one/settings",
    ])
      expect(opensTall(path)).toBe(true);
    for (const path of ["/map", "/settings"])
      expect(opensTall(path)).toBe(false);
  });

  it("opens /messages tall on narrow screens and wide on desktop", () => {
    expect(PAGES.messages.wide).toBe(true);
    expect(PAGES.messages.tall).toBe(true);
    expect(opensTall("/messages")).toBe(true);
    expect(opensTall("/messages/one")).toBe(true);
  });

  it("goes back from an item to its list, and from a page to its place", () => {
    expect(backFrom("/rules/rule-1")).toBe("rules");
    expect(backFrom("/rules")).toBe("settings");
    expect(backFrom("/analysis/facts")).toBe("analysis");
    expect(backFrom("/unknown")).toBe("map");
    expect(backFrom("/sources/add/usb")).toBe("connect");
    expect(backFrom("/sources/add")).toBe("sources");
    expect(backFrom("/sources/settings/source-1")).toBe("sources");
    expect(backFrom("/sources/settings/new-radio")).toBe("source-settings");
    expect(backFrom("/sources/settings/channels")).toBe("source-settings");
    expect(backFrom("/settings/account/password")).toBe("account");
    expect(backFrom("/settings/account/browsers")).toBe("account");
    expect(backFrom("/settings/access/new")).toBe("access");
    expect(backFrom("/settings/analysis/new-place")).toBe("analysis-settings");
    expect(backFrom("/settings/phone")).toBe("settings");
    expect(backFrom("/settings/phone/token")).toBe("phone");
    expect(backFrom("/settings/phone/one")).toBe("phone");
    expect(backFrom("/settings/phone/one/settings")).toBe("phone-connection");
    expect(backFrom("/settings/phone/one/name/new")).toBe("phone-name");
    for (const place of PLACES)
      expect(backFrom(PAGES[place].path)).toBeUndefined();
    expect(backFrom("/")).toBeUndefined();
  });
});
