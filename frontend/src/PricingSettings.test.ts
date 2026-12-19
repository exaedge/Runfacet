import { describe, expect, it } from "vitest";
import { MAX_MODEL_RATES, MAX_PRICING_IMPORT_BYTES, MAX_RATE_PER_MILLION_TOKENS, isValidIsoDate, safeProfileFileName, validateImportedPricingProfile } from "./PricingSettings";

describe("pricing profile local file boundaries", () => {
  it("uses the backend-aligned limits", () => {
    expect(MAX_MODEL_RATES).toBe(128);
    expect(MAX_RATE_PER_MILLION_TOKENS).toBe(1_000_000_000_000);
    expect(MAX_PRICING_IMPORT_BYTES).toBe(1_048_576);
  });
  it("does not let profile versions control the exported file path", () => {
    expect(safeProfileFileName(" team / budget: 2026 ")).toBe("agent-usage-pricing-team-budget-2026.json");
    expect(safeProfileFileName("../../")).toBe("agent-usage-pricing-profile.json");
  });
});
describe("pricing profile import structure", () => {
  const profile = { schema_version: 1, profile_version: "team-budget", currency: "JPY", effective_from: "2026-10-01", model_rates: { "gpt-5.6-sol": { input: 8, cached_input: .8, cache_write: 10, output: 40 } } };
  it("rejects profile schema mismatches and unknown keys before editor rows are created", () => {
    expect(() => validateImportedPricingProfile({ ...profile, schema_version: 2 })).toThrow("schema version");
    expect(() => validateImportedPricingProfile({ ...profile, unexpected: true })).toThrow("exactly the pricing profile fields");
  });
  it("rejects excess models and unknown rate fields", () => {
    const tooMany = Object.fromEntries(Array.from({ length: 129 }, (_, index) => [`model-${index}`, profile.model_rates["gpt-5.6-sol"]]));
    expect(() => validateImportedPricingProfile({ ...profile, model_rates: tooMany })).toThrow("between 1 and 128");
    expect(() => validateImportedPricingProfile({ ...profile, model_rates: { model: { ...profile.model_rates["gpt-5.6-sol"], extra: 1 } } })).toThrow("exactly input");
  });
});
describe("pricing effective date", () => {
  it("rejects calendar dates that JavaScript would otherwise normalize", () => {
    expect(isValidIsoDate("2026-02-28")).toBe(true);
    expect(isValidIsoDate("2026-02-30")).toBe(false);
    expect(isValidIsoDate("2026-13-01")).toBe(false);
  });
});
