import type { Option } from "./suggest";

export interface Named {
  id: string;
  name: string;
  /** The ID that people see. */
  native_id?: string | null;
  network_id?: string;
}

/**
 * What a person picks from a list. A name that two radios share also needs the ID, and one radio
 * in two mesh groups also needs the group.
 */
export function radioChoices<T extends Named>(
  nodes: readonly T[],
): [choice: string, node: T][] {
  const names = nodes.map((node) => {
    const long = `${node.name}, ${node.native_id ?? node.id}`;
    return [node.name, long, `${long}, ${node.network_id ?? node.id}`] as const;
  });
  const uses = new Map<string, number>();
  for (const name of names.flat()) uses.set(name, (uses.get(name) ?? 0) + 1);
  return nodes.map((node, index) => [
    names[index]?.find((name) => uses.get(name) === 1) ?? node.id,
    node,
  ]);
}

/** The same choices for a field, by name. */
export const radioOptions = (
  choices: readonly (readonly [string, Named])[],
): Option[] =>
  choices
    .map(
      ([choice, { name, native_id }]): Option => [
        choice,
        name,
        native_id && native_id !== name ? native_id : "",
      ],
    )
    .sort(([, one], [, two]) => one.localeCompare(two));

/** The radio for what a person picked or typed. */
export const chosenRadio = <T extends Named>(
  choices: readonly (readonly [string, T])[],
  text: string,
): T | undefined => {
  const typed = text.trim();
  return (
    typed
      ? (choices.find(([choice]) => choice === typed) ??
        choices.find(([, { id, name, native_id }]) =>
          [id, name, native_id].includes(typed),
        ))
      : undefined
  )?.[1];
};
