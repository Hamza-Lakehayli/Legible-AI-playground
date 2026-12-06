import "server-only";
import { createPrivateKey, randomUUID, sign } from "node:crypto";
import { env } from "@/lib/env";

export function issueRuntimeGrant(claims: { sub: string; ws: string } & Record<string, unknown>, ttl: number) {
  if (!env.RUNTIME_TOKEN_PRIVATE_KEY) throw new Error("Runtime signing is not configured.");
  const key = createPrivateKey(env.RUNTIME_TOKEN_PRIVATE_KEY.replace(/\\n/g, "\n"));
  if (key.asymmetricKeyType !== "ed25519") throw new Error("Expected Ed25519 signing key.");
  const now = Math.floor(Date.now() / 1000);
  const expiresAt = now + ttl;
  const bytes = Buffer.from(JSON.stringify({
    demo: "governed-agent", ...claims, iat: now, exp: expiresAt, jti: randomUUID(),
  }));
  return { token: `${bytes.toString("base64url")}.${sign(null, bytes, key).toString("base64url")}`, expiresAt };
}

export function internalRuntimeUrl(path: string, privateIngress = false) {
  const origin = privateIngress ? env.RUNTIME_INTERNAL_URL : env.NEXT_PUBLIC_RUNTIME_URL;
  if (!origin) throw new Error("Runtime URL is not configured.");
  const base = new URL(origin);
  const loopback = ["127.0.0.1", "localhost", "[::1]"].includes(base.hostname);
  if ((base.protocol !== "https:" && !(base.protocol === "http:" && loopback)) || base.username || base.password) {
    throw new Error("Runtime URL is not suitable for internal grants.");
  }
  return new URL(path, base.origin);
}
