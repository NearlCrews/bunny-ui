import type {
  SiteInput,
  TownMatches,
  WeatherState,
  Workspace,
} from "../../../../contracts/foundation-client/types.gen";
import { request, write } from "./api";

export type {
  SiteStatus,
  Town,
  WeatherState,
} from "../../../../contracts/foundation-client/types.gen";

const sitePath = (id: string): string =>
  `/weather/sites/${encodeURIComponent(id)}`;

/** Each change returns the complete new state. */
export const weatherApi = {
  state: (signal?: AbortSignal) =>
    request<WeatherState>("/weather", { signal }),
  /** Every radio with its place. What the map shows can be filtered. */
  radios: (signal?: AbortSignal) =>
    request<Workspace>("/workspace", { signal }),
  /** The words go to Open-Meteo, so this runs only when the person asks for it. */
  towns: (words: string, signal?: AbortSignal) =>
    request<TownMatches>(
      "/weather/town-searches",
      write("POST", { words }, undefined, signal),
    ),
  save: (enabled: boolean, revision: number, key: string) =>
    request<WeatherState>(
      "/weather/settings",
      write("PUT", { enabled, revision }, key),
    ),
  add: (site: SiteInput, key: string) =>
    request<WeatherState>("/weather/sites", write("POST", site, key)),
  rename: (id: string, name: string, revision: number, key: string) =>
    request<WeatherState>(sitePath(id), write("PUT", { name, revision }, key)),
  remove: (id: string, key: string) =>
    request<WeatherState>(sitePath(id), write("DELETE", undefined, key)),
};
