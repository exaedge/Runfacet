# Frontend implementation standards

[日本語](frontend-standards.ja.md)

- Use semantic landmarks, one page `h1`, sequential headings, native buttons, and a semantic table.
- Use `<search>` for the detailed filter group.
- Use a non-modal `<dialog>` opened with `show()` and styled as a right-side panel for conversation details. It is closed by default, does not block the dashboard, and always provides close-button and Esc behavior. Treat `closedby="any"` as progressive enhancement.
- Present third-party notices in a small, closed-by-default `<details>` block in the page footer; do not add a separate notices page or modal.
- Use the document as the only vertical scroll container. A narrow table may scroll horizontally.
- Reserve chart and status geometry before data loads or refreshes.
- Keep previous data rendered while refresh is pending or failed.
- Use stable row IDs, controlled filter/sort/limit state, and preserve `window.scrollY` across atomic snapshot replacement.
- Use semantic CSS tokens. Keep layout width independent from type size.
- Typography baseline: `2rem` h1, `1.471rem` h2, `1.25rem` h3, `1rem` body; do not override browser root size.
- Declare light/dark `color-scheme` and define semantic tokens for both.
- Use ECharts only through the product adapter, with tree-shaken modules, ARIA component, non-color cues, and an adjacent data summary.
- Do not rely on `content-visibility`; if later added, pair it with `contain-intrinsic-size` and a containment fallback.
