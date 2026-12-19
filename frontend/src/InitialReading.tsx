export function InitialReading({ visible }: { visible: boolean }) {
  return visible ? <section className="initial-reading" role="status" aria-live="polite">
    <progress className="reading-spinner" aria-label="Reading usage data" />
    <span>Reading usage data…</span>
  </section> : null;
}
