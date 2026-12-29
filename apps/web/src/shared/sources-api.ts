import type {
  Channel,
  ChannelInputWritable,
  Enrollment,
  EnrollmentInput,
  MqttSource,
  MqttSourceInputWritable,
  Network,
  NetworkInput,
  SourceCheck,
  SourceMutation,
} from "../../../../contracts/foundation-client/types.gen";
import { request, write } from "./api";

export type {
  Channel,
  ChannelInputWritable,
  MqttSource,
  MqttSourceInputWritable,
  Network,
  SourceCheck,
  SourceHealth,
} from "../../../../contracts/foundation-client/types.gen";

export const sourcesApi = {
  sources: (signal?: AbortSignal) =>
    request<MqttSource[]>("/mqtt/sources", { signal }),
  networks: (signal?: AbortSignal) =>
    request<Network[]>("/networks", { signal }),
  createNetwork: (body: NetworkInput, key: string, signal?: AbortSignal) =>
    request<Network>("/networks", write("POST", body, key, signal)),
  createSource: (
    body: MqttSourceInputWritable,
    key: string,
    signal?: AbortSignal,
  ) =>
    request<SourceMutation>("/mqtt/sources", write("POST", body, key, signal)),
  updateSource: (
    id: string,
    body: MqttSourceInputWritable,
    key: string,
    signal?: AbortSignal,
  ) =>
    request<SourceMutation>(
      `/mqtt/sources/${encodeURIComponent(id)}`,
      write("PUT", body, key, signal),
    ),
  /** Deletes a connection of any kind. */
  deleteSource: (
    id: string,
    revision: number,
    key: string,
    signal?: AbortSignal,
  ) =>
    request<SourceMutation>(
      `/sources/${encodeURIComponent(id)}?revision=${revision}`,
      write("DELETE", undefined, key, signal),
    ),
  channels: (networkId: string, signal?: AbortSignal) =>
    request<Channel[]>(`/networks/${encodeURIComponent(networkId)}/channels`, {
      signal,
    }),
  saveChannel: (
    networkId: string,
    body: ChannelInputWritable,
    key: string,
    signal?: AbortSignal,
  ) =>
    request<Channel>(
      `/networks/${encodeURIComponent(networkId)}/channels`,
      write("PUT", body, key, signal),
    ),
  enroll: (
    sourceId: string,
    body: EnrollmentInput,
    key: string,
    signal?: AbortSignal,
  ) =>
    request<Enrollment>(
      `/mqtt/sources/${encodeURIComponent(sourceId)}/nodes`,
      write("POST", body, key, signal),
    ),
  createCheck: (id: string, key: string, signal?: AbortSignal) =>
    request<SourceCheck>(
      `/mqtt/sources/${encodeURIComponent(id)}/checks`,
      write("POST", undefined, key, signal),
    ),
  check: (id: string, signal?: AbortSignal) =>
    request<SourceCheck>(`/mqtt/checks/${encodeURIComponent(id)}`, { signal }),
};
