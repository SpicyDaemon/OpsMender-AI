const TRUE_TEXT = new Set(["true", "1", "yes", "on"]);
const FALSE_TEXT = new Set(["false", "0", "no", "off"]);

/**
 * A connector's yes-or-no setting, read the way the server reads it
 * (`config_flag` in backend/integrations/registry.py): the text "false" is
 * false. A row saved before settings were checked can hold the text.
 */
export function configFlag(value: unknown, fallback = false): boolean {
  if (typeof value === "boolean") return value;
  const text =
    value === null || value === undefined ? "" : String(value).trim().toLowerCase();
  if (TRUE_TEXT.has(text)) return true;
  if (FALSE_TEXT.has(text)) return false;
  return fallback;
}
