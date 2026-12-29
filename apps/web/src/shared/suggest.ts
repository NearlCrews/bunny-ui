/** What a field takes, the name that a person knows it by, and what tells two names apart. */
export type Option = readonly [value: string, name: string, note?: string];

/** The options that contain the text. Those that start with it come first. */
export function matching(options: readonly Option[], text: string): Option[] {
  const typed = text.trim().toLowerCase();
  const rank = (option: Option): number => {
    const places = option.map((item) =>
      (item ?? "").toLowerCase().indexOf(typed),
    );
    return places.includes(0) ? 0 : places.some((place) => place > 0) ? 1 : 2;
  };
  const ranked = options.map((option) => [rank(option), option] as const);
  return [0, 1].flatMap((wanted) =>
    ranked.flatMap(([found, option]) => (found === wanted ? [option] : [])),
  );
}
