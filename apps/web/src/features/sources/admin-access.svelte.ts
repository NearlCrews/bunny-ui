import { untrack } from "svelte";
import { onPermissionDenied } from "../../shared/api";

interface Options {
  permissions: () => readonly string[];
  /** Changes when the server confirmed the permissions again. */
  revision: () => number;
  ondenied: () => void;
}

const isSourceAdminPath = (path: string): boolean =>
  ["/mqtt/", "/direct/", "/meshcore/", "/networks"].some((start) =>
    path.startsWith(start),
  );

/**
 * Creating or updating a direct source can also require radio:command, so its
 * denial does not establish that admin permission was lost. Reading the same
 * path requires only admin.
 */
const isConditionalWrite = (method: string, path: string): boolean =>
  method === "POST"
    ? path === "/direct/sources"
    : method === "PUT" && /^\/direct\/sources\/[^/?]+$/.test(path);

/**
 * A page about connections must not act as an administrator between a denial and
 * the new permissions. Create it while a component starts.
 */
export function createAdminAccess({
  permissions,
  revision,
  ondenied,
}: Options) {
  let denied = $state(false);
  const byServer = $derived(permissions().includes("admin"));
  let hadAdmin = $state(untrack(() => byServer));
  const admin = $derived(byServer && !denied);
  const held = $derived(
    admin
      ? [...permissions()]
      : permissions().filter((item) => item !== "admin"),
  );
  let seenByServer = untrack(() => byServer);
  let seenRevision = untrack(revision);

  function revoke(): void {
    denied = true;
    ondenied();
  }

  $effect(() =>
    onPermissionDenied((_error, path, method) => {
      if (!isSourceAdminPath(path)) return;
      untrack(() => {
        // The refreshed permissions close this view if admin was revoked.
        if (isConditionalWrite(method, path)) ondenied();
        else revoke();
      });
    }),
  );

  $effect(() => {
    const allowed = byServer;
    const next = revision();
    untrack(() => {
      const regained = !seenByServer && allowed;
      const reconfirmed = next !== seenRevision && allowed;
      seenByServer = allowed;
      hadAdmin ||= allowed;
      seenRevision = next;
      if (regained || reconfirmed) denied = false;
    });
  });

  return {
    get admin() {
      return admin;
    },
    /** The page had admin, and no later check restored it. */
    get lost() {
      return hadAdmin && !admin;
    },
    /** The permissions without admin while it is denied. */
    get permissions() {
      return held;
    },
    revoke,
  };
}
