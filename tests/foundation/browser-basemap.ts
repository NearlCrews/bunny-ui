export const POSITRON_STYLE = "https://tiles.openfreemap.org/styles/positron";

export function withoutBasemap(baseURL: string) {
  return {
    cookies: [],
    origins: [
      {
        origin: new URL(baseURL).origin,
        localStorage: [{ name: "bunnyui.basemap", value: "none" }],
      },
    ],
  };
}

export const offlineBasemapLaunch = {
  args: [
    "--no-proxy-server",
    "--host-resolver-rules=MAP tiles.openfreemap.org 127.0.0.1:1",
  ],
};
