import { onMount, untrack } from "svelte";
import {
  errorMessage,
  isPermissionDenied,
  isUnauthorized,
} from "../../shared/api";
import {
  type DirectSource,
  directSourcesApi,
} from "../../shared/direct-sources-api";
import { onRefreshRequested } from "../../shared/pending-refresh";
import {
  type AccessKey,
  type Publication,
  publicationsApi,
} from "../../shared/publications-api";
import {
  type VirtualNode,
  virtualNodesApi,
} from "../../shared/virtual-nodes-api";
import { RefreshScheduler } from "./refresh-scheduler";

/** Connected apps come and go faster than the event stream reports. */
const STATUS_REFRESH_MS = 5_000;

interface Options {
  admin: () => boolean;
  /** A change is on its way, so its result comes before the next read. */
  working: () => boolean;
  ondenied: () => void;
}

/** What the phone app pages show, read again while they are open. Create it while a component starts. */
export function createPhoneData({ admin, working, ondenied }: Options) {
  let nodes = $state.raw<VirtualNode[] | null>(null);
  let radios = $state.raw<DirectSource[]>([]);
  let radiosLoaded = $state(false);
  let names = $state.raw<Publication[] | null>(null);
  let token = $state.raw<AccessKey | null>(null);
  let issues = $state<Record<string, string>>({});
  const error = $derived(Object.values(issues).filter(Boolean).join(" "));

  const scheduler = new RefreshScheduler({
    run: async (signal, mode) => {
      // A slow or unavailable integration must never hide the button to close a port.
      async function read<T>(
        label: string,
        request: Promise<T>,
        apply: (value: T) => void,
      ) {
        try {
          const value = await request;
          if (signal.aborted) return;
          apply(value);
          issues[label] = "";
        } catch (failure) {
          if (signal.aborted || isUnauthorized(failure)) return;
          if (isPermissionDenied(failure)) ondenied();
          issues[label] = `${label} unavailable. ${errorMessage(failure)}`;
        }
      }
      await Promise.all([
        read(
          "Phone app settings",
          virtualNodesApi.list(signal),
          (value) => (nodes = value),
        ),
        admin() &&
          (mode !== "background" || !radiosLoaded || issues.Radios) &&
          read("Radios", directSourcesApi.sources(signal), (value) => {
            radios = value;
            radiosLoaded = true;
          }),
        read(
          "Tailscale names",
          publicationsApi.list(signal),
          (value) => (names = value),
        ),
        admin() &&
          read(
            "Tailscale token",
            publicationsApi.token(signal),
            (value) => (token = value),
          ),
      ]);
    },
  });

  function reload(): void {
    radiosLoaded = false;
    reread();
  }

  /** A read that started before a change must not undo it. */
  function reread(): void {
    scheduler.reset();
    scheduler.request("manual");
  }

  $effect(() => {
    if (!admin()) {
      radios = [];
      token = null;
      names = null;
      issues = {};
    }
    untrack(reload);
  });
  onMount(() => {
    const stop = onRefreshRequested(reload);
    const timer = setInterval(() => {
      if (document.visibilityState !== "hidden" && !working())
        scheduler.request("background");
    }, STATUS_REFRESH_MS);
    return () => {
      stop();
      clearInterval(timer);
      scheduler.dispose();
    };
  });

  return {
    get nodes() {
      return nodes;
    },
    get radios() {
      return radios;
    },
    get radiosLoaded() {
      return radiosLoaded;
    },
    get names() {
      return names;
    },
    get token() {
      return token;
    },
    /** What could not be read. */
    get error() {
      return error;
    },
    refresh: () => scheduler.request("manual"),
    accept(next: VirtualNode): void {
      const list = nodes ?? [];
      nodes = list.some((item) => item.id === next.id)
        ? list.map((item) => (item.id === next.id ? next : item))
        : [...list, next];
      reread();
    },
    forget(id: string): void {
      nodes = (nodes ?? []).filter((item) => item.id !== id);
      reread();
    },
    /** Without a name, the stored names must be read again. */
    acceptName(next?: Publication): void {
      if (next && names)
        names = [...names.filter((item) => item.id !== next.id), next];
      reread();
    },
    /** Without a token, the stored state must be read again. */
    acceptToken(next?: AccessKey): void {
      if (next) token = next;
      reread();
    },
  };
}
