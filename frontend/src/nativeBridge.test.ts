import { describe, expect, it, vi } from "vitest";
import { isManagedNativeBridge, requestManagedRefresh, requestManagedSchedule, settlesManagedRefresh } from "./nativeBridge";

describe("managed native bridge", () => {
  it("requires both the explicit bridge mode and the native message handler", () => {
    expect(isManagedNativeBridge("?nativeBridge=1", undefined)).toBe(false);
    expect(isManagedNativeBridge("", { postMessage: vi.fn() })).toBe(false);
    expect(isManagedNativeBridge("?nativeBridge=1", { postMessage: vi.fn() })).toBe(true);
  });

  it("sends only the bounded refresh intent", () => {
    const postMessage = vi.fn();
    requestManagedRefresh({ postMessage }, "active");
    expect(postMessage).toHaveBeenCalledExactlyOnceWith({ type: "refresh", mode: "active" });
  });

  it("passes the selected Full refresh schedule to the native coordinator", () => {
    const postMessage = vi.fn();
    requestManagedSchedule({ postMessage }, "manual");
    expect(postMessage).toHaveBeenCalledExactlyOnceWith({ type: "schedule", interval: "manual" });
  });

  it.each(["usage-insights-snapshot-updated", "usage-insights-refresh-failed"])(
    "settles manual pending only for explicit or legacy %s results",
    (type) => {
      expect(settlesManagedRefresh(new CustomEvent(type, { detail: { background: true } }))).toBe(false);
      expect(settlesManagedRefresh(new CustomEvent(type, { detail: { background: false } }))).toBe(true);
      expect(settlesManagedRefresh(new Event(type))).toBe(true);
    },
  );
});
