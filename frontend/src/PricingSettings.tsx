import type { UsageSource } from "./types";
import { useEffect, useRef, useState } from "react";
import { getPricingProfile, resetPricingProfile, savePricingProfile } from "./api";
import type { ModelRate, PricingMetadata, PricingProfile } from "./types";

type DraftRate = { id: number; model: string; input: string; cached_input: string; cache_write: string; output: string; };
export const MAX_MODEL_RATES = 128;
export const MAX_RATE_PER_MILLION_TOKENS = 1_000_000_000_000;
export const MAX_PRICING_IMPORT_BYTES = 1_048_576;
const rateFields: Array<[keyof ModelRate, string]> = [["input", "Input / 1M"], ["cached_input", "Cached input / 1M"], ["cache_write", "Cache write / 1M"], ["output", "Output / 1M"]];
const profileKeys = ["schema_version", "profile_version", "currency", "effective_from", "model_rates"] as const;
const rateKeys = ["input", "cached_input", "cache_write", "output"] as const;

function rowsFromProfile(profile: PricingProfile): DraftRate[] {
  return Object.entries(profile.model_rates).map(([model, rate], index) => ({ id: index + 1, model, input: String(rate.input), cached_input: String(rate.cached_input), cache_write: String(rate.cache_write), output: String(rate.output) }));
}
function isPlainObject(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value) && Object.getPrototypeOf(value) === Object.prototype;
}
function hasExactlyKeys(value: Record<string, unknown>, keys: readonly string[]) {
  const actual = Object.keys(value); return actual.length === keys.length && actual.every((key) => keys.includes(key));
}
export function isValidIsoDate(value: string) {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(value)) return false;
  const parsed = new Date(`${value}T00:00:00Z`);
  return !Number.isNaN(parsed.valueOf()) && parsed.toISOString().slice(0, 10) === value;
}
export function validateImportedPricingProfile(value: unknown): asserts value is PricingProfile {
  if (!isPlainObject(value) || !hasExactlyKeys(value, profileKeys)) throw new Error("The import must contain exactly the pricing profile fields.");
  if (value.schema_version !== 1) throw new Error("The import must use schema version 1.");
  if (typeof value.profile_version !== "string" || !value.profile_version.trim() || value.profile_version.length > 128 || Array.from(value.profile_version).some((character) => /\p{C}/u.test(character))) throw new Error("Profile version must be printable and at most 128 characters.");
  if (typeof value.currency !== "string" || !/^[A-Z]{3}$/.test(value.currency)) throw new Error("Currency must be a three-letter uppercase code.");
  if (typeof value.effective_from !== "string") throw new Error("Effective date must be a string.");
  if (!isPlainObject(value.model_rates)) throw new Error("Model rates must be an object.");
  const entries = Object.entries(value.model_rates);
  if (!entries.length || entries.length > MAX_MODEL_RATES) throw new Error(`Model rates must contain between 1 and ${MAX_MODEL_RATES} models.`);
  for (const [, rate] of entries) if (!isPlainObject(rate) || !hasExactlyKeys(rate, rateKeys)) throw new Error("Each model rate must contain exactly input, cached input, cache write, and output.");
}
function profileFromDraft(profile: Omit<PricingProfile, "model_rates">, rows: DraftRate[]): PricingProfile {
  if (!profile.profile_version.trim()) throw new Error("Profile version is required.");
  if (!/^[A-Z]{3}$/.test(profile.currency)) throw new Error("Currency must be a three-letter uppercase code.");
  if (!isValidIsoDate(profile.effective_from)) throw new Error("Effective date must be a valid date using YYYY-MM-DD.");
  const model_rates: Record<string, ModelRate> = {};
  for (const row of rows) {
    if (!/^[A-Za-z0-9._:-]{1,128}$/.test(row.model)) throw new Error("Each model ID may contain letters, numbers, dots, underscores, colons, or hyphens.");
    if (model_rates[row.model]) throw new Error("Each model ID must be unique.");
    const parsed: ModelRate = { input: Number(row.input), cached_input: Number(row.cached_input), cache_write: Number(row.cache_write), output: Number(row.output) };
    if (Object.values(parsed).some((value) => !Number.isFinite(value) || value < 0 || value > MAX_RATE_PER_MILLION_TOKENS)) throw new Error(`Rates for ${row.model} must be finite, non-negative numbers no greater than ${MAX_RATE_PER_MILLION_TOKENS}.`);
    model_rates[row.model] = parsed;
  }
  if (!rows.length) throw new Error("Add at least one model rate.");
  return { ...profile, currency: profile.currency.toUpperCase(), model_rates };
}
export function safeProfileFileName(version: string) {
  const slug = version.trim().replace(/[^A-Za-z0-9_-]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 96);
  return `agent-usage-pricing-${slug || "profile"}.json`;
}
function downloadProfile(profile: PricingProfile) {
  const blob = new Blob([`${JSON.stringify(profile, null, 2)}\n`], { type: "application/json" });
  const link = document.createElement("a"); const url = URL.createObjectURL(blob); link.href = url; link.download = safeProfileFileName(profile.profile_version); link.hidden = true; document.body.append(link); link.click(); link.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 0);
}

export function PricingSettings({ open, source, onClose, onApplied }: { open: boolean; source?: UsageSource; onClose: () => void; onApplied: () => Promise<void>; }) {
  const panel = useRef<HTMLDialogElement>(null); const fileInput = useRef<HTMLInputElement>(null);
  const [metadata, setMetadata] = useState<PricingMetadata | null>(null); const [base, setBase] = useState<Omit<PricingProfile, "model_rates"> | null>(null); const [rows, setRows] = useState<DraftRate[]>([]);
  const [busy, setBusy] = useState(false); const [error, setError] = useState(""); const [status, setStatus] = useState("");
  useEffect(() => { const element = panel.current; if (!element) return; if (open && !element.open) element.show(); if (!open && element.open) element.close(); }, [open]);
  useEffect(() => { const element = panel.current; if (!element) return; const closed = () => onClose(); element.addEventListener("close", closed); return () => element.removeEventListener("close", closed); }, [onClose]);
  useEffect(() => { if (!open) return; let active = true; setError(""); setStatus(""); getPricingProfile(source).then((response) => { if (!active) return; setMetadata(response.pricing); const { model_rates, ...profile } = response.profile; setBase(profile); setRows(rowsFromProfile(response.profile)); }).catch(() => active && setError("Pricing settings are unavailable. Current dashboard data remains unchanged.")); return () => { active = false; }; }, [open, source]);
  const updateBase = (key: keyof Omit<PricingProfile, "model_rates">, value: string | number) => setBase((current) => current ? { ...current, [key]: value } : current);
  const updateRow = (id: number, key: keyof DraftRate, value: string) => setRows((current) => current.map((row) => row.id === id ? { ...row, [key]: value } : row));
  async function save() { if (!base) return; setError(""); setStatus(""); let profile: PricingProfile; try { profile = profileFromDraft(base, rows); } catch (reason) { setError(reason instanceof Error ? reason.message : "Check the pricing profile."); return; } setBusy(true); try { const result = await savePricingProfile(profile, source); setMetadata(result.pricing); const { model_rates, ...next } = result.profile; setBase(next); setRows(rowsFromProfile(result.profile)); await onApplied(); setStatus("Saved. Dashboard estimates use this profile."); } catch (reason) { setError(reason instanceof Error ? reason.message : "Pricing profile was not saved."); } finally { setBusy(false); } }
  async function reset() { setError(""); setStatus(""); setBusy(true); try { const result = await resetPricingProfile(source); setMetadata(result.pricing); const { model_rates, ...next } = result.profile; setBase(next); setRows(rowsFromProfile(result.profile)); await onApplied(); setStatus("Bundled pricing restored."); } catch (reason) { setError(reason instanceof Error ? reason.message : "Bundled pricing was not restored."); } finally { setBusy(false); } }
  function importProfile(event: React.ChangeEvent<HTMLInputElement>) { const file = event.target.files?.[0]; event.target.value = ""; if (!file) return; setError(""); setStatus(""); if (file.size > MAX_PRICING_IMPORT_BYTES) { setError("Pricing profile files must be 1 MiB or smaller."); return; } file.text().then((content) => { const profile = JSON.parse(content) as unknown; validateImportedPricingProfile(profile); const rows = rowsFromProfile(profile); const { model_rates, ...base } = profile; profileFromDraft(base, rows); setBase(base); setRows(rows); setStatus("Imported into the editor. Save to apply it."); }).catch(() => setError("That file is not a valid pricing profile.")); }
  function exportProfile() { if (!base) return; try { downloadProfile(profileFromDraft(base, rows)); setStatus("Profile exported as JSON."); } catch (reason) { setError(reason instanceof Error ? reason.message : "Check the pricing profile before exporting."); } }
  return <dialog ref={panel} id="pricing-settings" className="pricing-panel" closedby="any" aria-labelledby="pricing-settings-title">
    <div className="pricing-panel-heading"><div><p className="eyebrow">Local settings</p><h2 id="pricing-settings-title">Pricing settings</h2></div><button className="icon-button" type="button" onClick={() => panel.current?.close()} aria-label="Close pricing settings">×</button></div>
    {metadata && <dl className="pricing-metadata"><dt>Active source</dt><dd>{metadata.source === "bundled" ? "Bundled defaults" : "Local profile"}</dd><dt>Version</dt><dd>{metadata.profile_version}</dd><dt>Currency</dt><dd>{metadata.currency}</dd><dt>Effective from</dt><dd>{metadata.effective_from}</dd><dt>Priced models</dt><dd>{metadata.priced_models}</dd></dl>}
    <p className="pricing-note">Rates apply to the selected local history. The effective date records provenance; it does not limit which past data is re-priced.</p>
    {error && <p className="pricing-message error" role="alert">{error}</p>}{status && <p className="pricing-message" role="status">{status}</p>}
    {base && <form className="pricing-form" onSubmit={(event) => { event.preventDefault(); void save(); }}>
      <label>Profile version<input name="profile-version" value={base.profile_version} onChange={(event) => updateBase("profile_version", event.target.value)} required maxLength={128} /></label>
      <label>Currency<input name="currency" value={base.currency} onChange={(event) => updateBase("currency", event.target.value.toUpperCase())} required pattern="[A-Z]{3}" maxLength={3} /></label>
      <label>Effective from<input name="effective-from" type="date" value={base.effective_from} onChange={(event) => updateBase("effective_from", event.target.value)} required /></label>
      <fieldset className="rate-list"><legend>Model rates</legend><p className="field-help">Rates are expressed per one million tokens in the profile currency.</p>{rows.map((row, index) => <section className="rate-row" key={row.id} aria-label={`Model rate ${index + 1}`}><div className="rate-row-heading"><label>Model ID<input name={`model-${row.id}`} value={row.model} onChange={(event) => updateRow(row.id, "model", event.target.value)} required maxLength={128} /></label>{rows.length > 1 && <button type="button" className="link-button" onClick={() => setRows((current) => current.filter((item) => item.id !== row.id))}>Remove</button>}</div><div className="rate-fields">{rateFields.map(([key, label]) => <label key={key}>{label}<input name={`${key}-${row.id}`} type="number" min="0" max={MAX_RATE_PER_MILLION_TOKENS} step="any" inputMode="decimal" value={row[key]} onChange={(event) => updateRow(row.id, key, event.target.value)} required /></label>)}</div></section>)}<button type="button" className="link-button" onClick={() => setRows((current) => [...current, { id: Math.max(0, ...current.map((row) => row.id)) + 1, model: "", input: "", cached_input: "", cache_write: "", output: "" }])} disabled={rows.length >= MAX_MODEL_RATES}>Add model rate</button></fieldset>
      <div className="pricing-actions"><button className="button" type="submit" disabled={busy}>{busy ? "Saving…" : "Save pricing"}</button><button className="link-button" type="button" onClick={exportProfile} disabled={busy}>Export JSON</button><button className="link-button" type="button" onClick={() => fileInput.current?.click()} disabled={busy}>Import JSON</button><button className="link-button danger-link" type="button" onClick={() => void reset()} disabled={busy || metadata?.source === "bundled"}>Reset to bundled</button></div><input ref={fileInput} className="visually-hidden" type="file" accept="application/json,.json" onChange={importProfile} /></form>}
  </dialog>;
}
