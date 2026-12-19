import { describe, expect, it } from "vitest";
import { currency, tokens } from "./format";
describe("formatters", () => { it("formats compact tokens and currency", () => { expect(tokens(1250000)).toBe("1.3M"); expect(currency(4.2)).toBe("$4.20"); }); });
