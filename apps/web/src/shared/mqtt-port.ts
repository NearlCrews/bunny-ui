/** The port that a server normally uses, with and without encryption. */
export const usualPort = (encrypted: boolean): number =>
  encrypted ? 8883 : 1883;

/** Somebody chose this port. Otherwise it follows the encryption. */
export const isOwnPort = (port: string, encrypted: boolean): boolean =>
  port.trim() !== String(usualPort(encrypted));
