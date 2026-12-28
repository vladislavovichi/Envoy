import { useLayoutEffect, useRef, type ComponentProps, type ReactNode } from "react";
import { iconPaths } from "./icons";

export function Icon({ name, size = 21 }: { name: keyof typeof iconPaths; size?: number }) {
  return <svg viewBox="0 0 24 24" width={size} height={size} fill="none" stroke="currentColor"
    strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
    <path d={iconPaths[name]} />
  </svg>;
}

export function Button({ className = "secondary", type = "button", ...props }: ComponentProps<"button">) {
  return <button className={className} type={type} {...props} />;
}

export function Disclosure({ title, className = "", children, ...props }:
  Omit<ComponentProps<"details">, "title"> & { title: ReactNode }) {
  return <details className={`disclosure ${className}`.trim()} {...props}>
    <summary onClick={event => event.currentTarget.parentElement?.classList.remove("instant-disclosure")}>{title}</summary>
    {children}
  </details>;
}

export function Field({ id, label, hint, children }: { id: string; label: string; hint?: string; children: ReactNode }) {
  return <div className="field">
    <label htmlFor={id}>{label}</label>{children}
    {hint !== undefined && <p id={`${id}-hint`} className="muted">{hint}</p>}
  </div>;
}

export function revealDisclosure(node: Element | null | undefined): void {
  if (!(node instanceof HTMLDetailsElement)) return;
  node.classList.add("instant-disclosure");
  node.open = true;
}

export function Modal({ open, busy = false, focus, onClose, children, ...props }:
  Omit<ComponentProps<"dialog">, "onClose"> & { busy?: boolean; focus?: string; onClose: () => void }) {
  const ref = useRef<HTMLDialogElement>(null);
  const closed = useRef(onClose);
  closed.current = onClose;
  useLayoutEffect(() => {
    const dialog = ref.current!;
    if (open && !dialog.open) dialog.showModal();
    if (!open && dialog.open) {
      dialog.close();
      closed.current();
    }
    if (open && focus) dialog.querySelector<HTMLElement>(focus)?.focus({ preventScroll: true });
  }, [open, focus]);
  return <dialog {...props} ref={ref} onCancel={event => {
    event.preventDefault();
    if (busy) return;
    event.currentTarget.close();
    closed.current();
  }}>{children}</dialog>;
}
