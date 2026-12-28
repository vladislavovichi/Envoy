import { useEffect, useLayoutEffect, useRef, useState, type MouseEvent, type ReactNode } from "react";
import { createRoot } from "react-dom/client";
import { Admin } from "./admin";
import { ApiClient, ApiError } from "./api";
import { CalendarSettings } from "./calendar";
import { OwnerKey } from "./crypto";
import { DraftStore } from "./draft";
import { playGlint } from "./dom";
import { locale, t } from "./locale";
import { MeetingQuickAdd, Meetings } from "./meetings";
import { Profile } from "./profile";
import { Terms } from "./terms";
import { stores, webApp, type TelegramWebApp } from "./telegram";
import { Button, Icon } from "./ui";
import { trackVisualViewport } from "./viewport";

type View = "meetings" | "editor" | "profile" | "admin";
const tabs = [
  ["meetings", "app.meetings", "calendar"], ["editor", "app.terms", "tune"],
  ["profile", "app.profile", "person"], ["admin", "app.admin", "shield"],
] as const;

function Page({ title, children }: { title: string; children: ReactNode }) {
  useLayoutEffect(() => { document.title = `Envoy · ${title}`; }, [title]);
  return <div className="content"><header className="page-header"><h1>{title}</h1></header>{children}</div>;
}

function App({ telegram }: { telegram: TelegramWebApp | undefined }) {
  const [api] = useState(() => new ApiClient(location.origin, telegram?.initData ?? "", (input, init) => fetch(input, init)));
  const calendar = location.hash === "#calendar";
  const title = calendar ? t("common.calendar") : t("app.editor_title");
  if (!telegram?.initData) return <Page title={title}><p role="status" className="notice">{t("app.open_from_chat")}</p></Page>;
  if (calendar) return <Page title={title}><CalendarSettings api={api} /></Page>;
  return <Shell api={api} telegram={telegram} />;
}

function Shell({ api, telegram }: { api: ApiClient; telegram: TelegramWebApp }) {
  const [session] = useState(() => {
    const { secure, device } = stores(telegram);
    return { secure, device, drafts: new DraftStore(device, secure), ownerKey: new OwnerKey(secure) };
  });
  const entry = new URLSearchParams(location.search).get("view");
  const [view, setView] = useState<View | undefined>(() => entry === "admin" ? undefined
    : entry === "editor" || location.hash === "#draft" ? "editor" : entry === "profile" ? "profile" : "meetings");
  const [editorOpened, setEditorOpened] = useState(view === "editor");
  const [focusHeading, setFocusHeading] = useState(false);
  const [admin, setAdmin] = useState(false);
  const revision = useRef(0);
  const currentView = useRef(view);
  currentView.current = view;
  const scroll = useRef<Partial<Record<View, number>>>({});
  const shell = useRef<HTMLDivElement>(null);
  const viewport = useRef<HTMLDivElement>(null);
  const openingEditor = useRef<ReturnType<typeof setTimeout>>(undefined);

  function scroller() {
    return viewport.current && getComputedStyle(viewport.current).overflowY === "auto" ? viewport.current : shell.current;
  }
  function select(next: View, focus = false) {
    if (next === currentView.current) return;
    const previous = currentView.current;
    if (previous) scroll.current[previous] = scroller()?.scrollTop ?? 0;
    currentView.current = next;
    setFocusHeading(focus);
    if (next === "editor") setEditorOpened(true);
    setView(next);
  }
  function accessLost() {
    revision.current++;
    setAdmin(false);
    if (currentView.current === "admin") select("meetings");
  }
  async function checkAdmin() {
    const current = ++revision.current;
    try {
      await api.checkAdmin();
      if (current !== revision.current) return;
      setAdmin(true);
      if (!currentView.current && entry === "admin") select("admin");
    } catch (error) {
      if (current === revision.current && error instanceof ApiError && [401, 403].includes(error.status)) accessLost();
    }
    if (!currentView.current) select("meetings");
  }
  useEffect(() => {
    void checkAdmin();
    const visible = () => { if (!document.hidden) void checkAdmin(); };
    document.addEventListener("visibilitychange", visible);
    return () => {
      revision.current++;
      clearTimeout(openingEditor.current);
      document.removeEventListener("visibilitychange", visible);
    };
  }, [api]);
  useLayoutEffect(() => {
    const target = scroller();
    if (view && target) target.scrollTop = scroll.current[view] ?? 0;
    const tab = tabs.find(([key]) => key === view);
    if (tab) document.title = `Envoy · ${t(view === "editor" ? "app.editor_title" : tab[1])}`;
  }, [view]);

  function edit() {
    if (matchMedia("(prefers-reduced-motion: reduce)").matches) select("editor", true);
    else if (openingEditor.current === undefined) {
      openingEditor.current = setTimeout(() => {
        openingEditor.current = undefined;
        if (currentView.current === "meetings") select("editor", true);
      }, 240);
    }
  }
  function glint(event: MouseEvent) {
    const surface = (event.target as Element).closest<HTMLElement>(".glass-button");
    if (surface) playGlint(surface);
  }

  return <div className="app-shell" ref={shell} onClick={glint}>
    <nav className="app-tabs" aria-label={t("app.navigation")}>
      {tabs.filter(([key]) => key !== "admin" || admin).map(([key, label, icon]) =>
        <Button key={key} className="text-button" aria-pressed={view === key} onClick={() => select(key)}>
          <Icon name={icon} />{t(label)}
        </Button>)}
    </nav>
    <div className="app-views" ref={viewport}>
      <Meetings api={api} edit={edit} active={view === "meetings"} />
      {editorOpened && <Terms api={api} ownerKey={session.ownerKey} drafts={session.drafts} draftStorageAvailable={session.device.available}
        active={view === "editor"} focusHeading={focusHeading} />}
      <Profile api={api} user={telegram.initDataUnsafe?.user} active={view === "profile"} />
      {admin && <Admin api={api} active={view === "admin"} accessLost={accessLost}
        secure={session.secure} device={session.device} drafts={session.drafts} />}
    </div>
    <MeetingQuickAdd edit={edit} hidden={view !== "meetings"} />
  </div>;
}

document.documentElement.lang = locale;
trackVisualViewport();
const telegram = webApp();
const theme = () => {
  const scheme = telegram?.colorScheme;
  if (scheme === "light" || scheme === "dark") document.documentElement.dataset.theme = scheme;
};
theme();
telegram?.onEvent?.("themeChanged", theme);
telegram?.ready();
if (telegram?.initData && telegram.isVersionAtLeast("7.7")) telegram.disableVerticalSwipes?.();
createRoot(document.getElementById("app")!).render(<App telegram={telegram} />);
