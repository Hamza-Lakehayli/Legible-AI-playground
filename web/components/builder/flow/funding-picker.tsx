"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { ButtonLink } from "@/components/ui/button";
import type { InferencePreference } from "@/lib/builder/schema";
import { providerNames, type FundingMode, type InferenceSelection, type ProviderAllowances,
  type ProviderConnection, type ProviderRoute } from "@/lib/providers";

const control = "w-full rounded-control border border-line bg-surface px-2 py-1 text-xs";
const keyFor = (route: ProviderRoute) => `${route.provider_id}:${route.model_id}`;

type FundingData = { workflow: string; routes: ProviderRoute[]; connections: ProviderConnection[];
  allowances: ProviderAllowances | null; unavailable: boolean };

async function readFunding(workflow: string, signal: AbortSignal): Promise<FundingData> {
  async function read<T>(path: string) {
    const response = await fetch(path, { cache: "no-store", signal }).catch(() => null);
    const value: T | null = response?.ok ? await response.json().catch(() => null) : null;
    return { value, unavailable: !value && response?.status !== 401 };
  }
  const [catalogue, owned, counters] = await Promise.all([
    read<{ routes: ProviderRoute[] }>("/api/providers/catalog"),
    read<{ connections: ProviderConnection[] }>("/api/providers/connections"),
    read<ProviderAllowances>("/api/playground/allowances"),
  ]);
  return { workflow, routes: catalogue.value?.routes ?? [], connections: owned.value?.connections ?? [],
    allowances: counters.value, unavailable: catalogue.unavailable || owned.unavailable || counters.unavailable };
}

export function useFundingSelection(
  workflow: string, preference: InferencePreference | undefined, tools: boolean, nodeModels: string[],
) {
  const [data, setData] = useState<FundingData>();
  const [confirmed, setConfirmed] = useState<string | null>(null);
  const request = useRef<AbortController | null>(null);
  const refresh = useCallback(() => {
    request.current?.abort();
    const controller = new AbortController();
    request.current = controller;
    return readFunding(workflow, controller.signal).then((result) => {
      if (!controller.signal.aborted) setData(result);
    });
  }, [workflow]);
  useEffect(() => {
    void refresh();
    window.addEventListener("focus", refresh);
    return () => {
      window.removeEventListener("focus", refresh);
      request.current?.abort();
    };
  }, [refresh]);

  const current = data?.workflow === workflow ? data : undefined;
  const mode = preference?.funding_mode ?? "hosted_free";
  const model = preference?.provider_id ? `${preference.provider_id}:${preference.model_id}` : "";
  const options = (current?.routes ?? []).filter((route) => route.funding_mode === mode && (!tools || route.tools));
  const chosen = options.find((route) => keyFor(route) === model);
  const connection = mode === "byok" && chosen ? current?.connections.find(
    (item) => item.provider_id === chosen.provider_id && item.check_status !== "invalid",
  ) : undefined;
  const keys = mode === "byok" && chosen ? [...new Set([model, ...nodeModels])].sort() : [];
  const disclosures = keys.flatMap((key) => {
    const route = options.find((candidate) => keyFor(candidate) === key && candidate.provider_id === chosen?.provider_id);
    const revision = route?.consent_revision;
    return route && revision ? [{ ...route, consent_revision: revision }] : [];
  });
  const receipts = disclosures.length > 0 && disclosures.length === keys.length
    ? Object.fromEntries(disclosures.map((route) => [keyFor(route), route.consent_revision]))
    : null;
  const consentKey = connection && receipts
    ? JSON.stringify([workflow, mode, model, connection.id, connection.generation, receipts])
    : null;
  if (confirmed !== null && confirmed !== consentKey) setConfirmed(null);
  const consent = consentKey !== null && consentKey === confirmed;
  const allowances = current?.allowances;
  const eligible = !allowances || (allowances.accepting && allowances[mode].remaining > 0
    && (mode !== "hosted_free" || !current?.routes.some((route) => route.funding_mode === "hosted_free")
      || allowances.hosted_available));
  const modernHosted = mode === "hosted_free" && (Boolean(model) || options.length > 0 || Boolean(preference));

  let selection: InferenceSelection | null | undefined;
  if (!eligible || (model && !chosen) || (mode === "byok" && !consent)) {
    selection = null;
  } else if (mode === "byok" || modernHosted) {
    selection = {
      funding_mode: mode,
      ...(chosen ? { model_selection: {
        provider_id: chosen.provider_id, model_id: chosen.model_id,
        ...(connection && receipts ? { connection_id: connection.id, connection_generation: connection.generation,
          consent_revisions: receipts } : {}),
      } } : {}),
    };
  }
  return { mode, model, options, chosen, connection, allowances, consent, selection, refresh,
    disclosures, canConfirm: consentKey !== null,
    loading: !current, unavailable: current?.unavailable,
    setConsent: (value: boolean) => setConfirmed(value ? consentKey : null),
    overrides: chosen ? options.filter((route) => route.provider_id === chosen.provider_id) : [] };
}

export interface FundingPickerProps {
  disabled: boolean;
  funding: ReturnType<typeof useFundingSelection>;
  onPreference: (preference: InferencePreference) => void;
}

export function FundingPicker({ disabled, funding, onPreference }: FundingPickerProps) {
  const { mode, model, options, chosen, connection, allowances, consent, setConsent, refresh, loading, unavailable,
    disclosures, canConfirm } = funding;
  function choose(preference: InferencePreference) {
    setConsent(false);
    onPreference(preference);
  }

  const selectedAllowance = allowances?.[mode];
  return (
    <details className="border-b border-line px-4 py-1 text-xs" onToggle={(event) => {
      if (event.currentTarget.open) void refresh();
    }}>
      <summary className="cursor-pointer py-1 font-medium">
        Model and funding · {mode === "byok" ? "My API key" : "Legible Free"}
      </summary>
      <fieldset disabled={disabled} className="grid gap-2 pb-2 sm:grid-cols-2">
        <label className="space-y-1">
          <span>Run with</span>
          <select value={mode} className={control}
            onChange={(event) => choose({ funding_mode: event.target.value as FundingMode })}>
            <option value="hosted_free">Legible Free</option>
            <option value="byok">My API key</option>
          </select>
        </label>
        <label className="space-y-1">
          <span>Workflow model</span>
          <select value={model} className={control} onChange={(event) => {
            const route = options.find((option) => keyFor(option) === event.target.value);
            choose(route ? { funding_mode: mode, provider_id: route.provider_id, model_id: route.model_id }
              : { funding_mode: mode });
          }}>
            <option value="">{mode === "byok" ? "Choose a model" : "Auto · approved Legible models"}</option>
            {model && !chosen && <option value={model}>Unavailable: {model}</option>}
            {options.map((route) => <option key={keyFor(route)} value={keyFor(route)}>
              {providerNames[route.provider_id]} · {route.model_id}
            </option>)}
          </select>
        </label>
        <p className="text-muted sm:col-span-2" role="status">
          {selectedAllowance ? `${selectedAllowance.remaining} of ${selectedAllowance.limit} runs remaining this ${selectedAllowance.period}. Reset: ${
            new Date(selectedAllowance.resets_at).toLocaleString("en", { timeZone: "UTC", timeZoneName: "short" })}.`
            : loading ? "Checking model availability…" : unavailable
              ? "Provider settings or allowances are temporarily unavailable." : "Sign in to see your server-calculated allowance."}
          {allowances && !allowances.accepting && " New runs are paused. You can still edit workflows."}
          {selectedAllowance?.remaining === 0 && " Switch funding or wait for the reset."}
          {allowances && mode === "hosted_free" && !allowances.hosted_available && " Shared hosted capacity is unavailable."}
        </p>
        {mode === "byok" && (
          <div className="space-y-1 sm:col-span-2">
            <ButtonLink href="/dashboard/providers" variant="secondary" size="sm">Manage AI provider connections</ButtonLink>
            <p className="text-muted">{connection ? "Active connection selected." : "Choose a model from a connected provider."}</p>
            {disclosures.length > 0 && (
              <ul id="byok-disclosures" className="max-h-28 space-y-1 overflow-y-auto text-muted" tabIndex={0}
                aria-label="Provider disclosures">
                {disclosures.map((route) => (
                  <li key={keyFor(route)}>
                    <strong>{providerNames[route.provider_id]} · {route.model_id}{route.upstream ? ` via ${route.upstream}` : ""}</strong>
                    {" — "}{route.disclosure}
                  </li>
                ))}
              </ul>
            )}
            {connection && !canConfirm && (
              <p role="status" className="text-muted">Review unavailable model disclosures or reselect unresolved node models.</p>
            )}
            <label className="flex items-start gap-2">
              <input type="checkbox" checked={consent} disabled={!canConfirm}
                aria-describedby={disclosures.length ? "byok-disclosures" : undefined}
                onChange={(event) => setConsent(event.target.checked)} />
              {chosen ? `Use my ${providerNames[chosen.provider_id]} account for this run.` : "Use my provider account for this run."}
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
