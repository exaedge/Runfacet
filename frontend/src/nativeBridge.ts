export interface NativeUsageBridge {
  postMessage(message: { type: "refresh"; mode: "full" | "active" } | { type: "schedule"; interval: "manual" | "live" | "30s" | "1m" | "5m" }): void;
}

export function isManagedNativeBridge(search: string, bridge: NativeUsageBridge | undefined): boolean {
  return new URLSearchParams(search).get("nativeBridge") === "1" && bridge !== undefined;
}

export function requestManagedRefresh(bridge: NativeUsageBridge, mode: "full" | "active") {
  bridge.postMessage({ type: "refresh", mode });
}

export function requestManagedSchedule(bridge: NativeUsageBridge, interval: "manual" | "live" | "30s" | "1m" | "5m") {
  bridge.postMessage({ type: "schedule", interval });
}

export function settlesManagedRefresh(event: Event): boolean {
  return (event as CustomEvent<{ background?: boolean }>).detail?.background !== true;
}
