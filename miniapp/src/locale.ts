import ru from "./locales/ru.json";

type MessageKey = keyof typeof ru;
type Catalog = { dateLocale: string; messages: Partial<Record<MessageKey, string>> };
type Values = Readonly<Record<string, string | number>>;

const catalogs = {
  ru: { dateLocale: "ru-RU", messages: ru },
} satisfies Record<string, Catalog>;

export const locale: keyof typeof catalogs = "ru";
const catalog: Catalog = catalogs[locale];
export const dateLocale = catalog.dateLocale;
const placeholder = /\{(\w+)\}/g;

function message(key: MessageKey): string {
  return catalog.messages[key] ?? ru[key];
}

export function t(key: MessageKey, values: Values = {}): string {
  return message(key).replace(placeholder, (_, name: string) => {
    const value = values[name];
    if (!Object.hasOwn(values, name) || value === undefined) {
      throw new Error(`Missing value ${name} for message ${key}`);
    }
    return String(value);
  });
}

export function appendMessage(
  parent: HTMLElement, key: MessageKey, values: Readonly<Record<string, Node>>,
): void {
  for (const [index, part] of message(key).split(placeholder).entries()) {
    if (index % 2 === 0) {
      parent.append(part);
    } else {
      const node = values[part];
      if (!Object.hasOwn(values, part) || !node) {
        throw new Error(`Missing node ${part} for message ${key}`);
      }
      parent.append(node.cloneNode(true));
    }
  }
}
