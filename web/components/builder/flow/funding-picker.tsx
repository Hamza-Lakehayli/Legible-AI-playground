"use client";

import { useEffect, useState } from "react";
import { ButtonLink } from "@/components/ui/button";
import { providerNames, type FundingMode, type InferenceSelection, type ProviderAllowances,
  type ProviderConnection, type ProviderRoute } from "@/lib/providers";

const control = "w-full rounded-control border border-line bg-surface px-2 py-1 text-xs";
const keyFor = (route: ProviderRoute) => `${route.provider_id}:${route.model_id}`;

export function FundingPicker({ disabled, tools, refreshKey, onChange, onOptions }: {
  disabled: boolean; tools: boolean; refreshKey: string | null;
  onChange: (selection: InferenceSelection | null | undefined) => void;
  onOptions: (routes: ProviderRoute[]) => void;
}) {
  const [routes, setRoutes] = useState<ProviderRoute[]>([]);
  const [connections, setConnections] = useState<ProviderConnection[]>([]);
  const [allowances, setAllowances] = useState<ProviderAllowances | null>(null);
  const [mode, setMode] = useState<FundingMode>("hosted_free");
  const [model, setModel] = useState("");
  const [consent, setConsent] = useState(false);
  const [open, setOpen] = useState(false);

  useEffect(() => {
    const controller = new AbortController();
    async function read(path: string) {
      const response = await fetch(path, { cache: "no-store", signal: controller.signal });
      return response.ok ? await response.json() : null;
    }
    void Promise.all([
      read("/api/providers/catalog"), read("/api/providers/connections"), read("/api/playground/allowances"),
    ]).then(([catalogue, owned, counters]) => {
      if (!controller.signal.aborted) {
        setRoutes(catalogue?.routes ?? []);
        setConnections(owned?.connections ?? []);
        setAllowances(counters);
      }
    }).catch(() => {});
    return () => controller.abort();
  }, [refreshKey, open]);

  const options = routes.filter((route) => route.funding_mode === mode && (!tools || route.tools));
  const chosen = options.find((route) => keyFor(route) === model);
  const connection = connections.find((item) => item.provider_id === chosen?.provider_id);
  useEffect(() => {
    const visible = routes.filter((route) => route.funding_mode === mode && (!tools || route.tools));
    onOptions(chosen ? visible.filter((route) => route.provider_id === chosen.provider_id) : []);
    if (!routes.length && mode === "hosted_free" && !model) {
      // Old, explicitly enabled local fixtures can still use the legacy token.
      onChange(undefined);
    } else if (mode === "byok" && (!chosen || !connection || !consent)) {
      onChange(null);
    } else if (model && !chosen) {
      onChange(null);
    } else {
      onChange({ funding_mode: mode, ...(chosen ? { model_selection: {
        provider_id: chosen.provider_id, model_id: chosen.model_id,
        ...(mode === "byok" && connection ? { connection_id: connection.id } : {}),
      }} : {}) });
    }
  }, [routes, mode, model, tools, consent, chosen, connection, onChange, onOptions]);

  const selectedAllowance = allowances?.[mode];
  return (
    <details className="border-b border-line px-4 py-1 text-xs" onToggle={(event) => setOpen(event.currentTarget.open)}>
      <summary className="cursor-pointer py-1 font-medium">
        Model and funding · {mode === "byok" ? "My API key" : "Legible Free"}
      </summary>
      <fieldset disabled={disabled} className="grid gap-2 pb-2 sm:grid-cols-2">
        <label className="space-y-1">
          <span>Run with</span>
          <select value={mode} className={control} onChange={(event) => {
            setMode(event.target.value as FundingMode); setModel(""); setConsent(false);
          }}>
            <option value="hosted_free">Legible Free</option>
            <option value="byok">My API key</option>
          </select>
        </label>
        <label className="space-y-1">
          <span>Workflow model</span>
          <select value={model} className={control} onChange={(event) => {
            setModel(event.target.value); setConsent(false);
          }}>
            <option value="">{mode === "byok" ? "Choose a model" : "Auto · approved Legible models"}</option>
            {options.map((route) => <option key={keyFor(route)} value={keyFor(route)}>
              {providerNames[route.provider_id]} · {route.model_id}
            </option>)}
          </select>
        </label>
        <p className="text-muted sm:col-span-2">
          {selectedAllowance ? `${selectedAllowance.remaining} of ${selectedAllowance.limit} runs remaining this ${selectedAllowance.period}. Reset: ${
            new Date(selectedAllowance.resets_at).toLocaleString("en", { timeZone: "UTC", timeZoneName: "short" })}.`
            : "Sign in to see your server-calculated allowance."}
          {allowances && mode === "hosted_free" && !allowances.hosted_available && " Shared hosted capacity is unavailable."}
        </p>
        {mode === "byok" && (
          <div className="space-y-1 sm:col-span-2">
            <ButtonLink href="/dashboard/providers" variant="secondary" size="sm">Manage AI provider connections</ButtonLink>
            <p className="text-muted">{connection ? "Active connection selected." : "Choose a model from a connected provider."}</p>
            <label className="flex items-start gap-2">
              <input type="checkbox" checked={consent} onChange={(event) => setConsent(event.target.checked)} />
              {chosen ? `Use my ${providerNames[chosen.provider_id]} account. ${chosen.disclosure}` : "Use my provider account for this run."}
            </label>
          </div>
        )}
        {mode === "hosted_free" && chosen && <p className="text-muted sm:col-span-2">{chosen.disclosure} Explicit selections do not fall back.</p>}
        {mode === "hosted_free" && !chosen && <p className="text-muted sm:col-span-2">Auto may use another approved Legible-funded route. It never uses your key.</p>}
      </fieldset>
    </details>
  );
}

export function NodeModelPicker({ routes, model, onChange }: {
  routes: ProviderRoute[]; model: string | null | undefined; onChange: (model: string | null) => void;
}) {
  const missing = model && !routes.some((option) => keyFor(option) === model);
  return (
    <label className="block text-xs text-muted">
      Model override
      <select className={`${control} mt-1 text-ink`} value={model ?? ""} onChange={(event) => onChange(event.target.value || null)}>
        <option value="">Use workflow model</option>
        {missing && <option value={model}>Unresolved: {model}</option>}
        {routes.map((route) => <option key={keyFor(route)} value={keyFor(route)}>{route.model_id}</option>)}
      </select>
      <span className="mt-1 block">Choose an explicit workflow model to see overrides for that provider.</span>
    </label>
  );
}
