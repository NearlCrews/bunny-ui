/** Reveal and focus a failing control, excluding invalid containing fieldsets. */
export function focusInvalidControl(
  form: HTMLElement | undefined,
  includeCustomErrors = true,
): boolean {
  const native = "input:invalid, select:invalid, textarea:invalid";
  const custom =
    'input[aria-invalid="true"], select[aria-invalid="true"], textarea[aria-invalid="true"]';
  const invalid = form?.querySelector<
    HTMLInputElement | HTMLSelectElement | HTMLTextAreaElement
  >(includeCustomErrors ? `${native}, ${custom}` : native);
  if (!invalid) return false;
  let disclosure = invalid.closest("details");
  while (disclosure) {
    disclosure.open = true;
    disclosure = disclosure.parentElement?.closest("details") ?? null;
  }
  invalid.focus();
  if (!invalid.validity.valid) invalid.reportValidity();
  return true;
}
