export function playGlint(surface: HTMLElement): void {
  if (matchMedia("(prefers-reduced-motion: reduce)").matches) return;
  surface.classList.remove("edge-glint");
  void surface.offsetWidth;
  surface.classList.add("edge-glint");
}
