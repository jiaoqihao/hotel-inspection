import { ActionButton } from './ActionButton';
import { Building2, ArrowUpRight, ChevronRight, ClipboardList } from "lucide-react";
import { workAreas, WorkHeading, EmptyState } from "./Workspace";
import { createContext, useContext, useEffect, useState, type ReactNode, type FormEvent } from "react";

export type User = { name: string; role: string; department: string; phone?:{quality:boolean;audio:boolean;numbers:boolean;export:boolean} };
export async function request<T>(
  path: string,
  options: RequestInit = {},
): Promise<T> {
  const res = await fetch(path, options);
  const data = await res.json();
  if (!res.ok)
    throw Error(
      typeof data.detail === "string" ? data.detail : "操作失败，请核对输入",
    );
  return data;
}
type Hotel = { name: string; key: string };
type Session = { user: User | null; store: boolean; hotel: string | null; reportHotel?: string | null; hotels: Hotel[] };
const HotelSession = createContext<Session | null>(null);
export function useHotel() { return useContext(HotelSession)?.hotel || ''; }
export function useHotelSession() { return useContext(HotelSession); }

export function hotelUrl(session: Session, key: string) {
  const root = session.hotel ? '../../' : './';
  return root + 'hotels/' + key + '/';
}

export function HotelSelector() {
  const session = useContext(HotelSession);
  if (!session) return null;
  const hotels = session.hotels || [];
  return <label className="workspace-hotel">
    <select aria-label="切换酒店" disabled={!hotels.length} value={hotels.find(h => h.name === session.hotel)?.key || ''}
      onChange={e => location.assign(hotelUrl(session, e.target.value))}>
      {!session.hotel && <option value="" disabled>{hotels.length ? '选择酒店' : '尚未配置酒店'}</option>}
      {hotels.map(h => <option key={h.key} value={h.key}>{h.name}</option>)}
    </select>
  </label>;
}

function LoginBrand() {
  return <div className="login-mast"><span className="brand-mark inn-mark" aria-hidden="true"><i/><i/><i/></span><strong>栖鉴</strong></div>;
}

export function Store({
  children,
}: {
  children: (user: User, store: boolean) => ReactNode;
}) {
  const [state, setState] = useState<Session | null>(null);
  const [message, setMessage] = useState("");
  const [loggingIn,setLoggingIn] = useState(false);
  const refresh = () => {
    const report = location.hash.match(/^#vision\/([a-f0-9]{32})$/)?.[1];
    return request<Session>("api/session" + (report ? "?report=" + report : ""))
      .then(next => {
        if (next.reportHotel) location.replace(hotelUrl(next, next.reportHotel) + location.hash);
        else if (next.hotels?.length === 1 && !next.hotel && !location.hash && !new URLSearchParams(location.search).has('legacy'))
          location.replace(hotelUrl(next, next.hotels[0].key));
        else setState(next);
      })
      .catch((e) => setMessage(e.message));
  };
  useEffect(() => {
    void refresh();
  }, []);
  async function login(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (loggingIn) return;
    setLoggingIn(true);
    const data = Object.fromEntries(new FormData(e.currentTarget));
    try {
      await request("api/session/login", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(data),
      });
      setMessage("");
      await refresh();
    } catch (err) {
      setMessage((err as Error).message);
    } finally { setLoggingIn(false); }
  }
  if (state?.hotels?.length && !state.hotel && !location.hash && !new URLSearchParams(location.search).has('legacy')) {
    return <main className="store-login"><section className="panel"><LoginBrand/><div className="login-body">
      <WorkHeading title="选择酒店" />
      <div className="hotel-directory">{state.hotels.map(h => <a className="secondary" key={h.key} href={hotelUrl(state,h.key)}><Building2 size={18}/><span>{h.name}</span><ChevronRight size={16}/></a>)}</div>
    </div></section></main>;
  }
  if (state?.user) return <HotelSession.Provider value={state}>{children(state.user, state.store)}</HotelSession.Provider>;
  return (
    <main className="store-login">
      <section className="panel">
        <LoginBrand/>
        <div className="login-body">{state && <HotelSession.Provider value={state}><HotelSelector/></HotelSession.Provider>}<WorkHeading title={state?.hotel ? state.hotel + "登录" : "门店登录"}/>
        {state ? (
          <form onSubmit={login}>
            <label>
              账号
              <input required name="name" autoComplete="username" />
            </label>
            <label>
              密码
              <input
                required
                name="password"
                type="password"
                autoComplete="current-password"
              />
            </label>
            <button className="primary" disabled={loggingIn} aria-busy={loggingIn}>登录</button>
          </form>
        ) : (
          <ActionButton className="secondary" onClick={refresh}>连接本地服务</ActionButton>
        )}
        {message && <p className="work-notice" role="status">{message}</p>}</div>
      </section>
    </main>
  );
}

export function OperationsReport({ openPhoneReport }: { openPhoneReport?: () => void }) {
  const [groups, setGroups] = useState<Record<string, Record<string, number>>>({});
  const [reportError, setReportError] = useState("");
  const [reportsReady, setReportsReady] = useState(false);
  useEffect(() => {
    let active = true;
    void request<Record<string, Record<string, number>>>("api/reports")
        .then(data => { if (active) { setGroups(data); setReportsReady(true); setReportError(""); } })
        .catch((e) => active && setReportError(e.message));
    return () => { active = false; };
  }, []);
  return <div className="work-page">
    <WorkHeading title="运营报表">
      {openPhoneReport && <button className="secondary" onClick={openPhoneReport}>电话运营分析<ArrowUpRight size={16}/></button>}
    </WorkHeading>
      {reportError && <p className="work-notice" role="alert">{reportError}</p>}
      <div className="work-reports">{Object.entries(groups).map(([group, entries]) => {
        const area = workAreas.find(a => a.label === group || (group === "胸牌语音" && a.page === "badge"));
        const Icon = area?.Icon || ClipboardList;
        const total = Object.values(entries).reduce((sum, n) => sum + n, 0);
        return <section key={group} className="work-card work-report">
          <header><span className="work-icon"><Icon size={19}/></span><h3>{area?.label || group}</h3><strong>{total} <small>条</small></strong></header>
          {total ? <dl>{Object.entries(entries).map(([label, n]) =>
            <div key={label}><dt>{label}</dt><dd><span aria-hidden="true"><i style={{width: (100*n/total)+"%"}}/></span>{n}</dd></div>)}</dl> :
            <p className="report-empty">暂无记录</p>}
        </section>;
      })}</div>
      {!Object.keys(groups).length && !reportError && <EmptyState title={reportsReady ? "暂无模块统计" : "正在读取报表…"}/>}
  </div>;
}
