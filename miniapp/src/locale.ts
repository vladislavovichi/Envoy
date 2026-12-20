import ru from "./locales/ru.json";

export const locale = "ru";
export const dateLocale = "ru-RU";

type MessageKey = keyof typeof ru;
type Values = Readonly<Record<string, string | number>>;

const catalogs: Readonly<Record<string, Partial<Record<MessageKey, string>>>> = { ru };

function message(key: MessageKey): string {
  return catalogs[locale]?.[key] ?? ru[key];
}

function interpolate(template: string, resolve: (name: string) => string): string {
  return template.replace(/\{(\w+)\}/g, (_, name: string) => resolve(name));
}

export function t(key: MessageKey, values: Values = {}): string {
  return interpolate(message(key), name => {
    const value = values[name];
    if (value === undefined) throw new Error(`Missing value ${name} for message ${key}`);
    return String(value);
  });
}

export function appendMessage(
  parent: HTMLElement, key: MessageKey, values: Readonly<Record<string, Node>>,
): void {
  for (const [index, part] of message(key).split(/\{(\w+)\}/g).entries()) {
    if (index % 2 === 0) {
      parent.append(part);
    } else {
      const node = values[part];
      if (!node) throw new Error(`Missing node ${part} for message ${key}`);
      parent.append(node.cloneNode(true));
    }
  }
}
