export type BudgetName = "run" | "day" | "month";

const MILLION = 1_000_000;
const MAXIMUM = 1000;

/** The text of an amount field. The service counts millionths of a US dollar. */
export const dollars = (amount: number): string =>
  (amount / MILLION).toFixed(2);

export function micros(text: string): number | null {
  const value = text.trim();
  return /^\d{1,4}(\.\d{1,2})?$/.test(value)
    ? Math.round(Number(value) * MILLION)
    : null;
}

export function budgetProblems(
  limits: Record<BudgetName, string>,
): Partial<Record<BudgetName, string>> {
  const problems: Partial<Record<BudgetName, string>> = {};
  const amounts = { run: 0, day: 0, month: 0 };
  for (const name of ["run", "day", "month"] as const) {
    const value = micros(limits[name]);
    if (value === null || value <= 0 || value > MAXIMUM * MILLION)
      problems[name] = "Enter an amount from 0.01 to 1000, such as 5.00.";
    else amounts[name] = value;
  }
  if (Object.keys(problems).length) return problems;
  if (amounts.run > amounts.day)
    problems.run = "Enter no more than the limit for one day.";
  if (amounts.day > amounts.month)
    problems.day = "Enter no more than the limit for one month.";
  return problems;
}
