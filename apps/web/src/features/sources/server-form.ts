import { usualPort } from "../../shared/mqtt-port";
import type {
  MqttSource,
  MqttSourceInputWritable,
  Network,
} from "../../shared/sources-api";
import { type CommonDraft, commonDraft, rangeProblem } from "./common-form";
import type { Problems } from "./source-errors";

export interface ServerDraft extends CommonDraft {
  hostname: string;
  topics: string;
  port: string;
  encrypted: boolean;
  /** Both empty means no change of what is stored. */
  username: string;
  password: string;
}

export function serverDraft(
  source: MqttSource | null,
  networks: readonly Network[],
): ServerDraft {
  const settings = source?.settings;
  const encrypted = settings?.tls ?? true;
  return {
    ...commonDraft("server", source, networks),
    hostname: settings?.hostname ?? "",
    topics: settings?.topics.join("\n") ?? "msh/US/2/e/#",
    port: String(settings?.port ?? usualPort(encrypted)),
    encrypted,
    username: "",
    password: "",
  };
}

const topicList = (topics: string): string[] =>
  topics
    .split(/\r?\n/)
    .map((topic) => topic.trim())
    .filter(Boolean);

export function serverProblems(draft: ServerDraft): Problems {
  const topics = topicList(draft.topics);
  return {
    ...(draft.hostname.trim()
      ? {}
      : { hostname: "Enter the name or the IP address of the server." }),
    ...(topics.length < 1 || topics.length > 16
      ? { topics: "Enter 1 to 16 topics, one per line." }
      : new Set(topics).size !== topics.length
        ? { topics: "Enter each topic only once." }
        : {}),
    ...rangeProblem("port", draft.port),
  };
}

export function serverBody(
  draft: ServerDraft,
  source: MqttSource | null,
): MqttSourceInputWritable {
  const { username, password, encrypted } = draft;
  return {
    name: draft.name.trim(),
    network_id: draft.networkId,
    hostname: draft.hostname.trim(),
    port: Number(draft.port),
    topics: topicList(draft.topics),
    tls: encrypted,
    // The form says what it means before a person turns the encryption off.
    allow_insecure: !encrypted,
    enabled: source?.settings.enabled ?? false,
    ingress_per_second: Number(draft.perSecond),
    ...(username || password ? { credentials: { username, password } } : {}),
    ...(source ? { revision: source.revision } : {}),
  };
}
