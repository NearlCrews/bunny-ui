import { type ChannelNames, channelLabel } from "../../shared/channel-names";
import type { RuleCatalog } from "../../shared/rules-api";

const ALL = Array.from({ length: 8 }, (_, index) => index);

/** The names of the channels of one mesh. Two radios can name the same one differently. */
export function channelNames(
  options: NonNullable<RuleCatalog["channels"]>,
  networkId: string,
): ChannelNames {
  const names: Record<string, string> = {};
  for (const { network_id, index, name } of options)
    if (network_id === networkId)
      names[index] = names[index] ? `${names[index]} or ${name}` : name;
  return names;
}

/** The channels to choose from: all that have a name, and those already chosen. */
export function channelChoices(
  names: ChannelNames,
  chosen: readonly number[],
): Array<{ value: number; label: string }> {
  const known = ALL.filter((index) => names[index] || chosen.includes(index));
  return (Object.keys(names).length ? known : ALL).map((value) => ({
    value,
    label: channelLabel(value, names),
  }));
}
