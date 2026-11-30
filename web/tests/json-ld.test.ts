import { expect, it } from "vitest";
import { serializeJsonLd } from "@/lib/json-ld";

it("keeps offering text within the JSON-LD script and round-trips it unchanged", () => {
  const value = {
    "@type": "Service",
    name: "Support <preview>",
    description: 'Quoted "text" & 2 < 3 > 1',
    provider: { name: "<Example>" },
  };
  const serialized = serializeJsonLd(value);
  expect(serialized).not.toContain("<");
  expect(JSON.parse(serialized)).toEqual(value);
  expect(`<script type="application/ld+json">${serialized}</script>`.match(/<[^>]*>/g))
    .toEqual(['<script type="application/ld+json">', "</script>"]);
});
