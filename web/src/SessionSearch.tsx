import { useEffect, useRef, useState, type MouseEvent } from "react";
import { Icon } from "./Icon";
import { errorMessage, request } from "./api";
import type { Project } from "./types";

interface MenuState {
  id: string;
  title: string;
  archived: boolean;
  top: number;
  left: number;
}

export function SessionSearch({project, selected, open, rename, archive, restore}: {
  project: Project;
  selected: string;
  open: (id: string) => void;
  rename: (id: string, title: string) => void;
  archive: (id: string, title: string) => void;
  restore: (id: string) => void;
}) {
  const [query, setQuery] = useState("");
  const [result, setResult] = useState<{query: string; rows: Project["sessions"]; archived: Project["sessions"]} | null>(null);
  const [error, setError] = useState("");
  const [menu, setMenu] = useState<MenuState | null>(null);
  const menuRef = useRef<HTMLDivElement>(null);
  const term = query.trim();

  useEffect(() => {
    setError("");
    if (!term) return;
    const controller = new AbortController();
    const timer = setTimeout(() => {
      request<Project>("/api/sessions?q=" + encodeURIComponent(term), undefined, controller.signal)
        .then(data => setResult({query: term, rows: data.sessions, archived: data.archived_sessions ?? []}))
        .catch(e => { if (!controller.signal.aborted) setError(errorMessage(e)); });
    }, 120);
    return () => { clearTimeout(timer); controller.abort(); };
  }, [term, project]);

  useEffect(() => {
    if (!menu) return;
    function onPointerDown(e: Event) {
      const target = e.target as Node | null;
      if (menuRef.current?.contains(target)) return;
      if ((target as HTMLElement | null)?.closest?.(".session-menu-trigger")) return;
      setMenu(null);
    }
    function onKeyDown(e: KeyboardEvent) {
      if (e.key === "Escape") setMenu(null);
    }
    const closeMenu = () => setMenu(null);
    window.addEventListener("pointerdown", onPointerDown);
    window.addEventListener("keydown", onKeyDown);
    window.addEventListener("resize", closeMenu);
    window.addEventListener("scroll", closeMenu, true);
    return () => {
      window.removeEventListener("pointerdown", onPointerDown);
      window.removeEventListener("keydown", onKeyDown);
      window.removeEventListener("resize", closeMenu);
      window.removeEventListener("scroll", closeMenu, true);
    };
  }, [menu]);

  function toggleMenu(e: MouseEvent<HTMLButtonElement>, s: {id: string; title: string}, archived: boolean) {
    e.stopPropagation();
    if (menu?.id === s.id) {
      setMenu(null);
      return;
    }
    const rect = e.currentTarget.getBoundingClientRect();
    const menuWidth = 176;
    const menuHeight = archived ? 96 : 144;
    const left = Math.min(Math.max(8, rect.right - menuWidth + 12), Math.max(8, window.innerWidth - menuWidth - 8));
    const top = rect.bottom + menuHeight + 8 > window.innerHeight
      ? Math.max(8, rect.top - menuHeight - 4)
      : rect.bottom + 4;
    setMenu({id: s.id, title: s.title, archived, top, left});
  }

  function copyLink(sid: string) {
    const url = new URL(location.href);
    url.searchParams.delete("home");
    url.searchParams.delete("view");
    url.searchParams.set("session", sid);
    url.hash = "";
    void navigator.clipboard?.writeText(url.toString()).catch(() => {});
  }

  const rows = term ? (result?.query === term ? result.rows : null) : project.sessions;
  const archived = term ? (result?.query === term ? result.archived : []) : (project.archived_sessions ?? []);
  const selectedArchived = archived.some(s => s.id === selected);

  return <>
    <label className="session-search"><Icon name="search"/><span className="sr-only">Search sessions</span>
      <input type="search" value={query} placeholder="Search sessions" onChange={e => setQuery(e.target.value)}/>
    </label>
    <nav id="sessions" aria-label="Sessions">{rows?.map(s => <div className={"session-entry" + (menu?.id === s.id ? " menu-open" : "")} key={s.id}><button className="quiet"
      aria-current={s.id === selected ? "page" : undefined} onClick={() => open(s.id)}><Icon name="chat"/><span>{s.title}</span></button>
      <div className="session-row-actions">
        <button type="button" className="session-rename" aria-label={"Rename " + s.title} title="Rename session" onClick={() => { setMenu(null); rename(s.id, s.title); }}>
          <Icon name="edit"/></button>
        <button type="button" className="session-menu-trigger" aria-label={"Session actions for " + s.title} aria-haspopup="menu"
          aria-expanded={menu?.id === s.id} title="Session actions" onClick={e => toggleMenu(e, s, false)}>
          <Icon name="moreVertical"/></button>
      </div></div>)}</nav>
    <p className="empty-note" role="status">{error || (term ? rows === null ? "Searching…" :
      (rows.length + archived.length) ? (rows.length + archived.length) + " matching session" + (rows.length + archived.length === 1 ? "" : "s") : "No matching sessions."
      : !project.sessions.length && (archived.length ? "No active sessions." : "No sessions in this project yet."))}</p>
    {archived.length > 0 && <details className="archived-sessions" open={!!term || selectedArchived || undefined}>
      <summary>Archived ({archived.length})</summary>
      <nav aria-label="Archived sessions">{archived.map(s => <div className={"session-entry archived-entry" + (menu?.id === s.id ? " menu-open" : "")} key={s.id}><button className="quiet"
        aria-current={s.id === selected ? "page" : undefined} onClick={() => open(s.id)}><Icon name="archive"/><span>{s.title}</span></button>
        <button type="button" className="session-menu-trigger" aria-label={"Session actions for " + s.title} aria-haspopup="menu"
          aria-expanded={menu?.id === s.id} title="Session actions" onClick={e => toggleMenu(e, s, true)}>
          <Icon name="moreVertical"/></button></div>)}</nav>
    </details>}
    {menu && <div ref={menuRef} className="session-context-menu" role="menu" aria-label={"Actions for " + menu.title}
      style={{top: menu.top, left: menu.left}}>
      {menu.archived ? <>
        <button type="button" role="menuitem" onClick={() => { const sid = menu.id; setMenu(null); restore(sid); }}>
          <Icon name="restore"/><span>Restore</span></button>
        <button type="button" role="menuitem" onClick={() => { const sid = menu.id; setMenu(null); copyLink(sid); }}>
          <Icon name="copy"/><span>Copy link</span></button>
      </> : <>
        <button type="button" role="menuitem" onClick={() => { const {id: sid, title} = menu; setMenu(null); rename(sid, title); }}>
          <Icon name="edit"/><span>Rename</span></button>
        <button type="button" role="menuitem" onClick={() => { const sid = menu.id; setMenu(null); copyLink(sid); }}>
          <Icon name="copy"/><span>Copy link</span></button>
        <hr/>
        <button type="button" role="menuitem" onClick={() => { const {id: sid, title} = menu; setMenu(null); archive(sid, title); }}>
          <Icon name="archive"/><span>Archive</span></button>
      </>}
    </div>}
  </>;
}
