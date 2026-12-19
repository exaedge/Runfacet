export const themes = ["Facet", "Ledger", "Signal", "Atlas", "Studio"] as const;
export const appearances = ["System", "Light", "Dark"] as const;

export function readDisplayPreference<T extends string>(key: string, options: readonly T[]): T {
  try {
    const saved = window.localStorage.getItem(`runfacet.${key}`);
    return options.find((value) => value === saved) ?? options[0];
  } catch {
    return options[0];
  }
}

export function saveDisplayPreference(key: string, value: string) {
  try {
    window.localStorage.setItem(`runfacet.${key}`, value);
  } catch {
    // The current view continues to work when browser storage is unavailable.
  }
}
