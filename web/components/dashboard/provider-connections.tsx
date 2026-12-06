"use client";

import { useEffect, useState, type FormEvent } from "react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { providerNames, type ProviderConnection, type ProviderId, type ProviderRoute } from "@/lib/providers";

const setup: Record<ProviderId, string> = {
  openai: "https://platform.openai.com/api-keys",
  groq: "https://console.groq.com/keys",
  openrouter: "https://openrouter.ai/keys",
};
const labels = {
  connected: "Verified", invalid: "Invalid or revoked key",
  rate_limited: "Rate limited", unavailable: "Provider unavailable",
};

async function readProviders(signal?: AbortSignal) {
  const [catalog, owned] = await Promise.all([
    fetch("/api/providers/catalog", { signal }),
    fetch("/api/providers/connections", { signal }),
  ]);
  return {
    routes: catalog.ok ? (await catalog.json()).routes as ProviderRoute[] : null,
    connections: owned.ok ? (await owned.json()).connections as ProviderConnection[] : null,
  };
}

export function ProviderConnections() {
  const [routes, setRoutes] = useState<ProviderRoute[]>([]);
  const [connections, setConnections] = useState<ProviderConnection[]>([]);
  const [notice, setNotice] = useState("");
  const [loading, setLoading] = useState(true);
  const [pending, setPending] = useState(false);

  function apply(result: Awaited<ReturnType<typeof readProviders>>) {
    if (result.routes) setRoutes(result.routes);
    if (result.connections) setConnections(result.connections);
    if (!result.routes || !result.connections) {
      setNotice("Some provider settings are unavailable.");
    }
  }

  useEffect(() => {
    const controller = new AbortController();
    void readProviders(controller.signal).then((data) => {
      if (!controller.signal.aborted) apply(data);
    }).catch(() => {
      if (!controller.signal.aborted) setNotice("Provider settings are unavailable.");
    }).finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, []);

  async function change(path: string, options: RequestInit, success: string) {
    setPending(true);
    try {
      const reply = await fetch(path, options);
      if (reply.status === 409 && (await reply.json().catch(() => null))?.code === "connection_busy") {
        setNotice("A request is being sent with this connection. Try the change again shortly.");
        return;
      }
      if (!reply.ok) throw new Error(reply.status === 429 ? "Too many requests. Try again later." : "Provider operation failed.");
      const result = await reply.json();
      setNotice(result.status && Object.hasOwn(labels, result.status) ? labels[result.status as keyof typeof labels] : success);
      apply(await readProviders());
    } catch (error) {
      setNotice(error instanceof Error && error.message === "Too many requests. Try again later."
        ? error.message : "Provider operation failed. Check the connection and try again.");
    } finally {
      setPending(false);
    }
  }

  function save(event: FormEvent<HTMLFormElement>, provider: ProviderId) {
    event.preventDefault();
    const form = event.currentTarget;
    const data = new FormData(form);
    const key = data.get("key");
    const acknowledged = data.get("acknowledgement") === "on";
    form.reset();
    if (!acknowledged || typeof key !== "string") return;
    void change("/api/providers/connections", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ provider, api_key: key }),
    }, "Connection saved.");
  }

  const hosted = routes.filter((route) => route.funding_mode === "hosted_free");
  const byok = routes.filter((route) => route.funding_mode === "byok");
  return (
    <div className="space-y-6">
      <p role="status">{loading ? "Loading provider settings…" : notice}</p>
      <section className="rounded-panel border border-line bg-surface p-5">
        <h2 className="font-semibold">Legible Free models</h2>
        <ul className="mt-2 space-y-2 text-sm text-muted">
          {hosted.length ? hosted.map((route) => <li key={`${route.provider_id}:${route.model_id}`}>
            {providerNames[route.provider_id]} · {route.model_id}
          </li>) : <li>No Legible-funded model is enabled.</li>}
        </ul>
      </section>
      <section className="space-y-4">
        <h2 className="font-semibold">Connect your own provider</h2>
        <p className="text-sm text-muted">Your provider account pays for model calls. Legible applies a separate fair-use limit.</p>
        {!byok.length && !connections.length && <p className="text-sm text-muted">No BYOK providers are currently enabled.</p>}
        {(Object.keys(providerNames) as ProviderId[]).map((provider) => {
          const models = byok.filter((model) => model.provider_id === provider);
          const connection = connections.find((item) => item.provider_id === provider);
          if (!models.length && !connection) return null;
          const name = providerNames[provider];
          const path = `/api/providers/connections/${connection?.id}`;
          return (
            <article key={provider} className="space-y-3 rounded-panel border border-line bg-surface p-5">
              <h3 className="font-semibold">{name}{provider === "openrouter" ? " gateway" : ""}</h3>
              <p className="text-sm text-muted">{connection ? connection.check_status
                ? labels[connection.check_status] : "Saved, untested" : "Not connected"}</p>
              {connection && <p className="text-xs text-muted">Updated {connection.rotated_at.slice(0, 10)}
                {connection.checked_at && ` · Checked ${connection.checked_at.slice(0, 10)}`}</p>}
              {models.map((model) => <p key={model.model_id} className="text-sm text-muted">
                {model.model_id}{model.upstream ? ` via ${model.upstream}` : ""} — {model.disclosure}
              </p>)}
              {models.length > 0 && (
                <form onSubmit={(event) => save(event, provider)} className="space-y-3">
                  <a href={setup[provider]} target="_blank" rel="noreferrer" className="text-sm underline">
                    Create a {name} API key
                  </a>
                  <label className="block text-sm">{name} API key
                    <Input type="password" name="key" required maxLength={1024} minLength={8} autoComplete="off" />
                  </label>
                  <label className="flex items-start gap-2 text-sm">
                    <input name="acknowledgement" type="checkbox" required />
                    Model inputs and tool results are sent to this provider when I choose this connection.
                  </label>
                  <Button disabled={pending} type="submit">{connection ? `Replace ${name} key` : `Connect ${name}`}</Button>
                </form>
              )}
              {connection && <div className="flex flex-wrap gap-2">
                <Button variant="secondary" disabled={pending || !models.length}
                  onClick={() => void change(`${path}/test`, { method: "POST" }, "Connection checked.")}>Test {name}</Button>
                <Button variant="secondary" disabled={pending}
                  onClick={() => void change(path, { method: "DELETE" }, "Disconnected. Revoke the key at your provider if needed.")}>
                  Disconnect {name}
                </Button>
              </div>}
            </article>
          );
        })}
      </section>
    </div>
  );
}
