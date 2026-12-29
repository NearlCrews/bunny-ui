/** Date and time fields show the clock of the person. The server gets UTC. */

const MOMENT = /^\d{4}-\d\d-\d\dT\d\d:\d\d(:\d\d(\.\d{1,3})?)?(Z|\+00:00)$/;

/** A moment from an address. It must say UTC, and the day must exist. */
export function parseMoment(value: string): Date | null {
  const text = value.trim();
  const parsed = new Date(MOMENT.test(text) ? text : Number.NaN);
  return !Number.isNaN(parsed.valueOf()) &&
    parsed.toISOString().startsWith(text.slice(0, 16))
    ? parsed
    : null;
}

const two = (value: number): string => String(value).padStart(2, "0");

/** The value of a field for this moment. */
export function toLocalInput(value: string): string {
  const at = new Date(value);
  return Number.isNaN(at.valueOf())
    ? ""
    : `${at.getFullYear()}-${two(at.getMonth() + 1)}-${two(at.getDate())}T${two(at.getHours())}:${two(at.getMinutes())}`;
}

/** The moment that a person entered, or null for an incomplete value. */
export function fromLocalInput(value: string): string | null {
  const at = new Date(value.trim() || Number.NaN);
  return Number.isNaN(at.valueOf()) ? null : at.toISOString();
}

export type ExpiryResult =
  { ok: true; iso: string | null } | { ok: false; error: string };

export function parseExpiry(
  value: string,
  now: Date = new Date(),
): ExpiryResult {
  if (!value.trim()) return { ok: true, iso: null };
  const iso = fromLocalInput(value);
  if (!iso)
    return {
      ok: false,
      error: "Enter the full date and time, or leave it empty.",
    };
  return new Date(iso) > now
    ? { ok: true, iso }
    : { ok: false, error: "Choose an end date in the future." };
}
