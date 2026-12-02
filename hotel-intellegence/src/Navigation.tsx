import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from 'react';
import { ChevronRight, LogOut, Menu, PanelLeftClose, PanelLeftOpen, UserRound, X } from 'lucide-react';

export type NavEntry = { id: string; name: string; icon: string; children?: readonly (readonly [string, string])[] };
type Point = { x: number; y: number };

// The near edge follows the actual flyout, including a flyout flipped to the left.
export function insideMenuCorridor(origin: Point, point: Point, box: DOMRect) {
  const edge = origin.x <= box.left ? box.left : box.right;
  const fraction = (point.x - origin.x) / (edge - origin.x);
  if (!(fraction >= 0 && fraction <= 1)) return false;
  const upper = origin.y + (box.top - 5 - origin.y) * fraction;
  const lower = origin.y + (box.bottom + 5 - origin.y) * fraction;
  return point.y >= upper - 2 && point.y <= lower + 2;
}

export function Navigation({ entries, active, child, choose, icon, account, logout }: {
  entries: NavEntry[]; active: string; child?: string;
  choose: (id: string, child?: string) => void; icon: (name: string) => ReactNode;
  account: string; logout?: () => Promise<void>;
}) {
  const [compact, setCompact] = useState(() => { try { return localStorage.getItem('qijian-rail') === 'compact'; } catch { return false; } });
  const [mobile, setMobile] = useState(() => matchMedia('(max-width: 760px)').matches);
  const [drawer, setDrawer] = useState(false);
  const [menu, setMenu] = useState('');
  const [signingOut, setSigningOut] = useState(false);
  const [error, setError] = useState('');
  const dialog = useRef<HTMLDialogElement>(null);
  const mobileTrigger = useRef<HTMLButtonElement>(null);
  const nav = useRef<HTMLElement>(null);
  const popup = useRef<HTMLDivElement>(null);
  const pinnedMenu = useRef('');
  const origin = useRef<Point | null>(null);
  const lastInside = useRef<Point | null>(null);
  const indicator = useRef<HTMLSpanElement>(null);
  const previous = useRef(active);
  const index = Math.max(0, entries.findIndex(item => item.id === active));
  const current = entries.find(item => item.id === menu);
  const row = (id: string) => nav.current?.querySelector<HTMLElement>(`[data-module="${id}"]`);
  function closeMenu(restore = false) {
    if (restore) row(menu)?.querySelector<HTMLButtonElement>('.rail-expand')?.focus();
    origin.current = null;
    pinnedMenu.current = '';
    setMenu('');
  }
  function select(id: string, sub?: string) {
    closeMenu(); setDrawer(false); choose(id, sub);
  }
  useEffect(() => {
    const query = matchMedia('(max-width: 760px)');
    const change = () => { setMobile(query.matches); setDrawer(false); setMenu(''); };
    query.addEventListener('change', change);
    return () => query.removeEventListener('change', change);
  }, []);
  useLayoutEffect(() => {
    if (mobile && drawer) dialog.current?.showModal();
    else if (dialog.current?.open) dialog.current.close();
  }, [mobile, drawer]);
  useLayoutEffect(() => {
    if (active !== previous.current && !matchMedia('(prefers-reduced-motion: reduce)').matches) {
      indicator.current?.animate([{scale:'1 1'}, {scale:'0.99 1.10', offset:0.4}, {scale:'1 1'}], {duration:300});
    }
    previous.current = active;
  }, [active]);
  useLayoutEffect(() => {
    const trigger = row(menu), panel = popup.current;
    if (!trigger || !panel || mobile) return;
    const place = () => {
      const bounds = trigger.getBoundingClientRect();
      const right = bounds.right + 8;
      const left = right + panel.offsetWidth <= innerWidth - 8 ? right : Math.max(8, bounds.left - panel.offsetWidth - 8);
      panel.style.left = left + 'px';
      panel.style.top = Math.max(8, Math.min(bounds.top, innerHeight - panel.offsetHeight - 8)) + 'px';
    };
    place();
    const observer = new ResizeObserver(place);
    observer.observe(trigger); observer.observe(panel);
    window.addEventListener('resize', place);
    window.addEventListener('scroll', place, true);
    return () => { observer.disconnect(); window.removeEventListener('resize', place); window.removeEventListener('scroll', place, true); };
  }, [menu, mobile, compact]);
  useEffect(() => {
    if (!menu) return;
    const move = (event: PointerEvent) => {
      if (mobile || event.pointerType !== 'mouse' || !(event.target instanceof Element)) return;
      if (popup.current?.contains(event.target) || row(menu)?.contains(event.target)) { origin.current = null; return; }
      if (origin.current && popup.current && insideMenuCorridor(origin.current, {x:event.clientX,y:event.clientY}, popup.current.getBoundingClientRect())) return;
      const next = event.target.closest<HTMLElement>('[data-module]')?.dataset.module;
      origin.current = null;
      setMenu(entries.find(item => item.id === next)?.children?.length ? next! : '');
    };
    const outside = (event: PointerEvent) => { if (event.target instanceof Node && !nav.current?.contains(event.target)) closeMenu(); };
    document.addEventListener('pointermove', move);
    document.addEventListener('pointerdown', outside);
    return () => { document.removeEventListener('pointermove', move); document.removeEventListener('pointerdown', outside); };
  }, [menu, mobile, entries]);
  const collapse = () => {
    closeMenu(); setCompact(!compact);
    try { localStorage.setItem('qijian-rail', compact ? 'expanded' : 'compact'); } catch { /* Volatile preference. */ }
  };
  const body = <aside className="liquid-rail" data-compact={!mobile && compact}>
    <div className="rail-brand"><span className="rail-emblem" aria-hidden="true"><i/><i/><i/></span>
      <div className="rail-label"><strong>栖鉴</strong></div>
      {mobile && <button aria-label="关闭导航" onClick={() => setDrawer(false)}><X size={18}/></button>}</div>
    <nav aria-label="工作台主导航" ref={nav} onKeyDown={e => {
      if (e.key === 'Escape' && menu) { e.preventDefault(); e.stopPropagation(); closeMenu(true); }
    }} onBlur={e => { if (e.relatedTarget && !e.currentTarget.contains(e.relatedTarget)) closeMenu(); }}>
      {!mobile && <span className="rail-indicator" aria-hidden="true" ref={indicator} style={{transform:`translateY(${index * 48}px)`}}/>}
      {entries.map(item => <div className="rail-group" key={item.id}><div className="rail-row" data-module={item.id} data-active={active === item.id}
        onPointerEnter={e => { if (!mobile && e.pointerType === 'mouse' && !origin.current) setMenu(item.children?.length ? item.id : ''); }}
        onPointerMove={e => { if (menu === item.id) lastInside.current = {x:e.clientX, y:e.clientY}; }}
        onPointerLeave={e => { if (menu !== item.id || e.pointerType !== 'mouse') return;
          const box = e.currentTarget.getBoundingClientRect();
          origin.current = lastInside.current || {x:Math.min(box.right, Math.max(box.left, e.clientX)), y:Math.min(box.bottom, Math.max(box.top, e.clientY))};
          lastInside.current = null; }}>
        <button className="rail-link" title={item.name} aria-label={item.name} aria-current={active === item.id ? 'page' : undefined} onClick={() => select(item.id)}>
          {icon(item.icon)}<span className="rail-label">{item.name}</span></button>
        {!!item.children?.length && <button className="rail-expand" aria-label={item.name + '子菜单'} aria-expanded={menu === item.id}
          aria-controls={menu === item.id ? 'rail-submenu' : undefined} onClick={() => {
            if (menu === item.id && pinnedMenu.current === item.id) { closeMenu(); return; }
            pinnedMenu.current = item.id; setMenu(item.id);
          }}><ChevronRight size={14}/></button>}
      </div>{menu === item.id && current?.children && <div id="rail-submenu" ref={popup} className="rail-submenu" aria-label={item.name}>
        {current.children.map(([id,label]) => <button key={id} aria-current={active === item.id && child === id ? 'page' : undefined} onClick={() => select(item.id,id)}>{label}</button>)}
      </div>}</div>)}
    </nav>
    <div className="rail-foot"><div className="rail-account" title={account}><UserRound size={18}/><span className="rail-label">{account}</span></div>
      {logout && <button title="退出登录" aria-label="退出登录" aria-busy={signingOut} disabled={signingOut} onClick={async () => {
        setSigningOut(true); try { await logout(); } catch (err) { setError((err as Error).message); } finally { setSigningOut(false); }
      }}><LogOut size={16}/><span className="rail-label">退出登录</span></button>}
      {error && <p role="alert">{error}</p>}
      {!mobile && <button aria-label={compact ? '展开侧栏' : '收起侧栏'} title={compact ? '展开侧栏' : '收起侧栏'} onClick={collapse}>
        {compact ? <PanelLeftOpen size={17}/> : <PanelLeftClose size={17}/>}<span className="rail-label">收起侧栏</span></button>}
    </div></aside>;
  if (!mobile) return body;
  return <><button className="rail-mobile-open" ref={mobileTrigger} aria-label="打开主导航" aria-expanded={drawer} onClick={() => setDrawer(true)}><Menu size={20}/></button>
    <dialog className="rail-drawer" aria-label="主导航" ref={dialog} onClose={() => { setDrawer(false); closeMenu(); mobileTrigger.current?.focus(); }}
      onClick={e => { if (e.target === dialog.current) setDrawer(false); }}>{body}</dialog></>;
}
