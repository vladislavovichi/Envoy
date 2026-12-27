export function element<K extends keyof HTMLElementTagNameMap>(
  tag: K,
  text?: string,
  attributes: Record<string, string> = {},
): HTMLElementTagNameMap[K] {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  for (const [name, value] of Object.entries(attributes)) node.setAttribute(name, value);
  return node;
}

export function button(text: string, style = "secondary"): HTMLButtonElement {
  return element("button", text, { type: "button", class: style });
}

export function field(label: string, control: HTMLInputElement | HTMLTextAreaElement | HTMLSelectElement, hint?: string): HTMLElement {
  const node = element("div", undefined, { class: "field" });
  node.append(element("label", label, { for: control.id }), control);
  if (hint !== undefined) {
    const id = `${control.id}-hint`;
    control.setAttribute("aria-describedby", id);
    node.append(element("p", hint, { id, class: "muted" }));
  }
  return node;
}

export function disclosure(title: string): HTMLDetailsElement {
  const node = element("details", undefined, { class: "disclosure" });
  const summary = element("summary", title);
  summary.onclick = () => node.classList.remove("instant-disclosure");
  node.append(summary);
  return node;
}

export function revealDisclosure(node: HTMLDetailsElement): void {
  node.classList.add("instant-disclosure");
  node.open = true;
}

export function playGlint(surface: HTMLElement): void {
  if (matchMedia("(prefers-reduced-motion: reduce)").matches) return;
  surface.classList.remove("edge-glint");
  void surface.offsetWidth;
  surface.classList.add("edge-glint");
}
