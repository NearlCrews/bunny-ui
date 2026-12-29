/** The names of channels by their index, as a radio reports them. */
export type ChannelNames = Readonly<Record<string, string>>;

/** The name of a channel, or its number if no radio gave it a name. */
export function channelLabel(index: number, names: ChannelNames = {}): string {
  const name = names[index];
  if (!name) return `Channel ${index}`;
  const same = Object.values(names).filter((other) => other === name);
  return same.length > 1 ? `${name} (channel ${index})` : name;
}

/** The same inside a sentence. */
export const channelPhrase = (
  index: number,
  names: ChannelNames = {},
): string => `channel ${names[index] ? channelLabel(index, names) : index}`;
