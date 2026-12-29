import type { IdentityKeyView } from "../../../shared/identity-api";

/** What is known about the key of a radio, and what waits because of it. */
export function keyWords(
  view: Pick<
    IdentityKeyView,
    "conflict" | "public_key" | "trust" | "unverified_claim"
  >,
): string {
  if (view.conflict)
    return "This radio showed two different keys. Direct messages and rules for it wait until an administrator chooses one.";
  if (!view.public_key) return "BunnyUI has not heard a key from this radio.";
  const other = view.unverified_claim
    ? " BunnyUI also heard another key without proof, and ignored it."
    : "";
  switch (view.trust) {
    case "operator_pinned":
      return `An administrator chose this key.${other}`;
    case "signature_verified":
    case "direct_handshake":
      return `The radio proved that this key is its own.${other}`;
    default:
      return `Nobody has checked this key yet.${other}`;
  }
}

/** The key in what a person pasted, which can hold line breaks. */
export function publicKey(text: string): string | null {
  const value = text.replace(/[\r\n]/g, "").trim();
  try {
    const bytes = atob(value);
    return bytes.length === 32 &&
      btoa(bytes) === value &&
      [...bytes].some((char) => char.charCodeAt(0) !== 0)
      ? value
      : null;
  } catch {
    return null;
  }
}
