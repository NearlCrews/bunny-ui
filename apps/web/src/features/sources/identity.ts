/** Meshtastic names a radio by eight digits. Zero and the broadcast address are no radios. */
export function nativeIdentityError(value: string): string {
  const id = value.trim();
  return /^![0-9a-f]{8}$/i.test(id) && !/^!(?:0{8}|f{8})$/i.test(id)
    ? ""
    : "Enter ! and eight characters from 0 to 9 and a to f, such as !1234abcd.";
}

/** A short prefix or a name can belong to several MeshCore radios. */
export function publicKeyError(value: string): string {
  const key = value.trim();
  return /^[0-9a-f]{64}$/i.test(key) && !/^0{64}$/.test(key)
    ? ""
    : "Enter the full public key. It has 64 characters from 0 to 9 and a to f.";
}
