import { afterEach, expect, it, vi } from "vitest";
import type { ReactElement, ReactNode } from "react";
const driver = vi.hoisted(() => {
  let state = "";
  return { reset() { state = ""; }, useState: () => [state, (next: string) => { state = next; }], useRef: () => ({ current: null }), useEffect: () => {} };
});
vi.mock("react", async (original) => ({ ...await original<typeof import("react")>(), ...driver }));
import { CheckboxFilter } from "./App";

type Node = ReactElement<Record<string, any>>;
function nodes(tree: ReactNode): Node[] {
  if (Array.isArray(tree)) return tree.flatMap(nodes);
  if (!tree || typeof tree !== "object" || !("props" in tree)) return [];
  const node = tree as Node;
  return [node, ...nodes(node.props.children)];
}
afterEach(() => driver.reset());
it.each(["Project", "Model"])("%s bulk controls select loaded options under search, retain search/open, and skip no-ops", (label) => {
  const options = Array.from({ length: 14 }, (_, i) => `${label}-${i}`);
  let selected: string[] = [];
  const onChange = vi.fn((next: string[]) => { selected = next; });
  const onOpenChange = vi.fn();
  const render = () => nodes(CheckboxFilter({ label, name: label.toLowerCase(), options, selected, open: true, onChange, onOpenChange }));
  const button = (name: string) => render().find((node) => node.type === "button" && node.props.children === name)!;
  expect(button("Clear selection").props.disabled).toBe(true);
  button("Clear selection").props.onClick(); expect(onChange).not.toHaveBeenCalled();
  render().find((node) => node.type === "input" && node.props.type === "search")!.props.onChange({ target: { value: "-13" } });
  expect(render().filter((node) => node.props.type === "checkbox")).toHaveLength(1);
  button("Select all 14").props.onClick(); expect(selected).toEqual(options);
  expect(button("Select all 14").props.disabled).toBe(true);
  button("Select all 14").props.onClick(); expect(onChange).toHaveBeenCalledTimes(1);
  render().find((node) => node.props.type === "checkbox")!.props.onChange();
  expect(selected).toEqual(options.slice(0, 13));
  button("Clear selection").props.onClick(); expect(selected).toEqual([]);
  expect(render().find((node) => node.props.type === "search")!.props.value).toBe("-13");
  expect(render().find((node) => node.type === "strong")!.props.children).toBe("All");
  expect(onOpenChange).not.toHaveBeenCalled();
  options.length = 0;
  expect(button("Select all 0")).toBeUndefined();
});

it("shows short lists and Effort directly without search or bulk controls", () => {
  const cases = [
    { label: "Project", name: "project", options: ["Main", "Side"] },
    { label: "Effort", name: "reasoning", options: ["low", "medium", "high", "xhigh", "max", "unknown"] },
  ];
  for (const { options, ...filter } of cases) {
    const tree = nodes(CheckboxFilter({ ...filter, options, selected: [], open: true, onChange: vi.fn(), onOpenChange: vi.fn() }));
    expect(tree.filter((node) => node.props.type === "checkbox").map((node) => node.props.value)).toEqual(options);
    expect(tree.some((node) => node.props.type === "search" || node.props.className === "filter-actions")).toBe(false);
  }
});
