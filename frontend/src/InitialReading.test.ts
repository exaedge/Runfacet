import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { expect, it } from "vitest";
import { InitialReading } from "./InitialReading";

it("announces initial reading and renders an indeterminate progress indicator", () => {
  const markup = renderToStaticMarkup(createElement(InitialReading, { visible: true }));
  expect(markup).toContain('role="status"');
  expect(markup).toContain("Reading usage data…");
  expect(markup).toContain("<progress");
  expect(markup).not.toContain("value=");
  expect(renderToStaticMarkup(createElement(InitialReading, { visible: false }))).toBe("");
});
