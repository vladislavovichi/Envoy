import { useEffect, useRef, useState } from "react";
import { t } from "./locale";
import { Button, Icon } from "./ui";

export function CopyText({ label, text, command = false }: { label: string; text: string; command?: boolean }) {
  const [status, setStatus] = useState<"idle" | "copied" | "manual">("idle");
  const fallback = useRef<HTMLTextAreaElement>(null);
  useEffect(() => {
    if (status === "manual") {
      fallback.current?.select();
      fallback.current?.scrollIntoView({ block: "center", behavior: "instant" });
    }
    if (status !== "copied") return;
    const timer = setTimeout(() => setStatus("idle"), 2500);
    return () => clearTimeout(timer);
  }, [status]);

  async function copy() {
    try {
      await navigator.clipboard.writeText(text);
      setStatus("copied");
    } catch {
      setStatus("manual");
    }
  }

  return <span className="copy-text">
    <Button className="text-button" onClick={copy} aria-label={label}>
      <Icon name="copy" size={16} />
      <span role="status">{status === "copied" ? t("common.copied") : command ? text : label}</span>
    </Button>
    {status === "manual" && <label>{t("common.manual")}
      <textarea ref={fallback} readOnly rows={command ? 1 : 4} value={text} onFocus={event => event.target.select()} />
    </label>}
  </span>;
}
