export const iconPaths = {
  calendar: 'M4 5h16v16H4z M8 3v4m8-4v4M4 10h16M8 14h2m4 0h2m-8 3h2',
  calendarCancel: 'M5 5h14a1 1 0 0 1 1 1v13a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V6a1 1 0 0 1 1-1zM8 3v4m8-4v4M4 9h16m-10 4 4 4m0-4-4 4',
  tune: 'M4 7h6m4 0h6M4 17h10m4 0h2M14 7a2 2 0 1 1-4 0 2 2 0 1 1 4 0M18 17a2 2 0 1 1-4 0 2 2 0 1 1 4 0',
  person: 'M16 8a4 4 0 1 1-8 0 4 4 0 0 1 8 0M4 21v-2a6 6 0 0 1 6-5h4a6 6 0 0 1 6 5v2',
  bell: 'M5 10a7 7 0 0 1 14 0v4l2 3H3l2-3zM10 20q2 3 4 0',
  clock: 'M22 12a10 10 0 1 1-20 0 10 10 0 0 1 20 0zM12 7v5l3 2',
  pin: 'M20 10c0 5-8 12-8 12S4 15 4 10a8 8 0 1 1 16 0zM14.5 10a2.5 2.5 0 1 1-5 0 2.5 2.5 0 0 1 5 0z',
  plus: 'M4 12h16M12 4v16',
  shield: 'M12 2l9 4v6q0 6-9 10Q3 18 3 12V6zM8 12l3 3 5-6',
  refresh: 'M20 11a8 8 0 1 0-2 7M20 4v7h-7',
  chevron: 'm6 9 6 6 6-6',
};

export function icon(name: keyof typeof iconPaths, size = 21): SVGSVGElement {
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  const path = document.createElementNS(ns, "path");
  path.setAttribute("d", iconPaths[name]);
  for (const [key, value] of Object.entries({
    viewBox: "0 0 24 24", width: String(size), height: String(size), fill: "none",
    stroke: "currentColor", "stroke-width": "1.8", "stroke-linecap": "round",
    "stroke-linejoin": "round", "aria-hidden": "true",
  })) svg.setAttribute(key, value);
  svg.append(path);
  return svg;
}
