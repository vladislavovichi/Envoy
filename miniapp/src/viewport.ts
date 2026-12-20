export function trackVisualViewport(): void {
  const viewport = window.visualViewport;
  if (!viewport) return;

  const root = document.documentElement;
  let frame: number | undefined;

  function update(): void {
    frame = undefined;
    if (!viewport || viewport.width <= 0 || viewport.height <= 0) return;

    const { width, height, offsetLeft, offsetTop, scale } = viewport;
    root.style.setProperty("--visual-left", `${Math.max(0, offsetLeft)}px`);
    root.style.setProperty("--visual-top", `${Math.max(0, offsetTop)}px`);
    root.style.setProperty("--visual-right", `${Math.max(0, root.clientWidth - width - offsetLeft)}px`);
    root.style.setProperty("--visual-bottom", `${Math.max(0, root.clientHeight - height - offsetTop)}px`);
    // Keep the page layout stable during pinch zoom. The browser handles panning.
    if (scale === 1) root.style.setProperty("--unzoomed-height", `${height}px`);
    else root.style.removeProperty("--unzoomed-height");
  }

  function schedule(): void {
    frame ??= window.requestAnimationFrame(update);
  }

  viewport.addEventListener("resize", schedule);
  viewport.addEventListener("scroll", schedule);
  window.addEventListener("resize", schedule);
  update();
}
