/** Serialize JSON-LD for a script element without introducing HTML delimiters. */
export function serializeJsonLd(value: Record<string, unknown>): string {
  return JSON.stringify(value).replaceAll("<", "\\u003c");
}
