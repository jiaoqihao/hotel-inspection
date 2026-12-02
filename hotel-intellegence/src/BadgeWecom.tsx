import { ActionButton } from './ActionButton';
import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from 'react';
import { base as voiceBase, type Api } from './BadgeScripts';
import { request } from './Store';
import type { WecomChannel } from './Wecom';

type Settings = { clock: string; enabled: boolean; configured: boolean; today: string; yesterday: string; instructions: string; deepseek: boolean };
type Run = {
  id: number;
  day: string;
  revision: number;
  state: string;
  sent: number;
  total: number;
  info: string;
};
type Finding = {
  record: string;
  employee: string;
  title: string;
  time: string;
  status: string;
  quote?: string;
  version: number;
  segment?: number;
  start?: number;
};
type Entry = {
  record: string;
  start: number;
  time: string;
  title: string;
  state: string;
  owner?: string;
  due?: string;
  point?: string;
  result?: string;
};
type Report = {
  day: string;
  count: number;
  done: number;
  pending: number;
  failed: number;
  undated: number;
  people: Record<string, { count: number; checks: Record<string, Record<string, number>> }>;
  events: Entry[];
  tasks: Entry[];
  evidence: Finding[];
  categories?: Record<string, number>;
  reviews?: Record<string, number>;
};
type Recording = { id: string; segments: { id: number; start: number; text: string; overlap?: boolean }[] };
type Listen = (id: string, start: number) => void;

function Guide() {
  return (
    <details className="wc-guide">
      <summary>如何获取群 Webhook</summary>
      <ol>
        <li>在企业微信电脑端打开门店内部管理群。</li>
        <li>
          右键群聊选择「管理聊天信息」，在「消息推送」中选择「自定义消息推送」。部分客户端显示「添加群机器人」。
        </li>
        <li>保存机器人，复制 Webhook 地址。</li>
        <li>保存群地址后发送测试消息，在群中核对。</li>
      </ol>
      <a href="https://cloud.tencent.com/document/product/1759/128391" target="_blank" rel="noreferrer">
        查看腾讯图文操作指引 ↗
      </a>
    </details>
  );
}

function Evidence({
  row,
  records,
  listen,
  api,
  changed,
}: {
  row: Finding;
  records: Recording[];
  listen: Listen;
  api: Api;
  changed: () => void;
}) {
  const segments = records.find((r) => r.id === row.record)?.segments || [];
  const [sid, setSid] = useState(String(row.segment ?? '')),
    [result, setResult] = useState('符合'),
    [busy, setBusy] = useState(false),
    [error, setError] = useState('');
  const seg = segments.find((s) => String(s.id) === sid);
  return (
    <details className="wc-evidence">
      <summary>
        {row.time} · {row.employee || '佩戴者待确认'} · {row.title} · {row.status}
      </summary>
      {row.quote && <p>{row.quote}</p>}
      <div className="wc-fields">
        <label>
          复核发言
          <select value={sid} onChange={(e) => setSid(e.target.value)}>
            <option value="">选择录音发言</option>
            {segments.map((s) => (
              <option key={s.id} value={s.id}>
                {Math.floor(s.start)} 秒 · {s.text.slice(0, 40)}
              </option>
            ))}
          </select>
        </label>
        <label>
          复核结论
          <select value={result} onChange={(e) => setResult(e.target.value)}>
            {['符合', '已确认偏差', '证据不足', '排除'].map((s) => (
              <option key={s}>{s}</option>
            ))}
          </select>
        </label>
      </div>
      <div className="wc-actions">
        <button className="secondary" disabled={!seg} onClick={() => seg && listen(row.record, seg.start)}>
          回听发言
        </button>
        <ActionButton
          className="secondary"
          disabled={!seg || busy}
          onClick={async () => {
            setBusy(true);
            try {
              await api(voiceBase + '/reviews/' + row.record, 'POST', {
                segment: Number(sid),
                version: row.version,
                status: result,
              });
              changed();
            } catch (e) {
              setError((e as Error).message);
            } finally {
              setBusy(false);
            }
          }}
        >
          保存复核
        </ActionButton>
      </div>
      {error && <p role="alert">{error}</p>}
    </details>
  );
}

function ScrollList({ label, children }: { label: string; children: ReactNode }) {
  const ref = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    const list = ref.current!;
    const rows = Array.from(list.children).slice(0, 5);
    const resize = () => {
      list.style.maxHeight = list.children.length > 5
        ? `${rows.reduce((height, row) => height + row.getBoundingClientRect().height, 0)}px`
        : '';
    };
    resize();
    const observer = new ResizeObserver(resize);
    observer.observe(list);
    rows.forEach((row) => observer.observe(row));
    return () => observer.disconnect();
  }, [children]);
  return <div className="wc-entry-list" ref={ref} role="region" aria-label={label} tabIndex={0}>{children}</div>;
}

function Entries({ title, items, listen }: { title: string; items: Entry[]; listen: Listen }) {
  if (!items.length) return null;
  return (
    <section>
      <h3>{title}</h3>
      {items.map((r, i) => (
          <div className="wc-rule" key={r.record + ':' + i}>
            <div>
              <strong>{r.title}</strong>
              <small>
                {r.time} · {r.state}
                {r.owner && ' · 负责人 ' + r.owner + ' · 期限 ' + r.due}
              </small>
            </div>
            <button className="text-button" onClick={() => listen(r.record, r.start)}>
              回听
            </button>
          </div>
        ))}
    </section>
  );
}

export default function BadgeWecom({
  admin,
  api,
  records,
  listen,
  channel = 'voice',
}: {
  admin: boolean;
  api: Api;
  records: Recording[];
  listen: Listen;
  channel?: WecomChannel;
}) {
  const base = 'api/wecom/' + channel;
  const [editing,setEditing] = useState(false);
  const [settings, setSettings] = useState<Settings>(),
    [hook, setHook] = useState(''),
    [clock, setClock] = useState('09:00'),
    [enabled, setEnabled] = useState(false);
  const [instructions, setInstructions] = useState('');
  const [day, setDay] = useState(''),
    [report, setReport] = useState<Report>(),
    [runs, setRuns] = useState<Run[]>([]);
  const [busy, setBusy] = useState(false),
    [message, setMessage] = useState(''),
    [error, setError] = useState(''),
    [revision, setRevision] = useState(0);
  const [parts, setParts] = useState<{ label: string; items: string[] } | null>(null);
  useEffect(() => {
    let live = true;
    request<Settings>(base + '/settings')
      .then((s) => {
        if (live) {
          setSettings(s);
          setEditing(admin && !s.configured);
          setClock(s.clock);
          setEnabled(s.enabled);
          setInstructions(s.instructions);
          setDay(s.today);
        }
      })
      .catch((e) => live && setError(e.message));
    return () => {
      live = false;
    };
  }, [base]);
  useEffect(() => {
    if (!day) return;
    let live = true;
    setReport(undefined);
    setParts(null);
    request<Report>(base + '/preview?day=' + day)
      .then((r) => live && setReport(r))
      .catch((e) => live && setError(e.message));
    return () => {
      live = false;
    };
  }, [base, day, revision]);
  useEffect(() => {
    let live = true;
    const poll = () =>
      request<Run[]>(base + '/history')
        .then((r) => live && setRuns(r))
        .catch((e) => live && setError(e.message));
    void poll();
    const timer = setInterval(poll, 5000);
    return () => {
      live = false;
      clearInterval(timer);
    };
  }, [base]);
  async function act(fn: () => Promise<void>) {
    setBusy(true);
    setMessage('');
    setError('');
    try {
      await fn();
      setRuns(await request<Run[]>(base + '/history'));
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  useEffect(() => {
    if (!message) return;
    const timer = window.setTimeout(()=>setMessage(''), 5000);
    return () => window.clearTimeout(timer);
  }, [message]);
  const emptyReport = report && !report.count && !report.undated && !report.events.length && !report.tasks.length
    && !report.evidence?.length && !Object.keys(report.people || {}).length;
  const latest = runs.find((r) => r.day === day),
    update = !!latest && ['已发送', '已取消'].includes(latest.state);
  return (
    <div className="wc-page">
      <section className="panel wc-card">
        <div className="wc-line">
          <h2>推送设置</h2>
          <div className="wc-actions">
            {settings && !editing && <span className="wc-schedule">{!settings.configured ? '未配置群地址' :
              settings.enabled ? '每日 '+settings.clock+'（北京时间）' : '自动发送已关闭'}</span>}
            {admin && settings && <button className="secondary small" aria-expanded={editing} aria-controls="push-settings"
              onClick={()=>setEditing(!editing)}>{editing?'收起':'编辑'}</button>}
          </div>
        </div>
        {admin && settings && editing && (
          <form
            className="wc-form" id="push-settings"
            onSubmit={(e) => {
              e.preventDefault();
              void act(async () => {
                const s = await api(base + '/settings', 'PUT', {
                  webhook: hook.trim() || null,
                  clock,
                  enabled,
                  instructions,
                });
                setSettings(s);
                setHook(''); setEditing(false);
                setMessage('推送设置已保存');
              });
            }}
          >
            <label>
              群 Webhook
              <input
                type="password"
                autoComplete="new-password"
                value={hook}
                onChange={(e) => setHook(e.target.value)}
                placeholder={
                  settings.configured ? '留空沿用已保存地址' : '粘贴内部管理群 Webhook'
                }
              />
            </label>
            <Guide/>
            <div className="wc-actions">
              <label className="wc-check">
                <input type="checkbox" checked={enabled} onChange={(e) => setEnabled(e.target.checked)} />
                每日发送昨日报
              </label>
              <label>
                北京时间{' '}
                <input required type="time" value={clock} onChange={(e) => setClock(e.target.value)} />
              </label>
            </div>
            <label>消息编辑要求（选填）<textarea value={instructions} maxLength={1000} rows={2}
              onChange={e => setInstructions(e.target.value)}/></label>
            <p>仅向 DeepSeek 发送脱敏摘要。</p>
            {!settings.deepseek && <p role="status">请在服务账户设置 DEEPSEEK_API_KEY 后重启服务。</p>}
            <div className="wc-actions">
              <button aria-busy={Boolean(busy)} className="primary" disabled={busy}>
                保存设置
              </button>
              <ActionButton
                type="button"
                className="secondary"
                disabled={busy || !settings.configured || !!hook}
                onClick={() => act(async () => setMessage((await api(base + '/test')).message))}
              >
                发送测试消息
              </ActionButton>
            </div>
            {enabled && <small>定时发送需要门店后台持续运行。</small>}
          </form>
        )}
      </section>
      {error && (
        <p className="inline-notice" role="alert">
          {error}
        </p>
      )}
      {message && (
        <p className="inline-notice" role="status">
          {message}
        </p>
      )}
      <section className="panel wc-card">
        <div className="wc-line">
          <h2>日报</h2>
          <label>
            数据日期{' '}
            <input
              type="date"
              max={settings?.today}
              value={day}
              onChange={(e) => {
                setDay(e.target.value);
                setReport(undefined);
              }}
            />
          </label>
        </div>
        {report && (
          <>
            {emptyReport ? <p>当日暂无记录</p> : channel === 'voice' ? <><p>
              {report.count} 段正式录音 · 已分析 {report.done} · 待分析 {report.pending} · 分析失败{' '}
              {report.failed}
            </p>
            {report.undated > 0 && <p>另有 {report.undated} 段录音缺录制时间，日期待核实。</p>}
            <Entries title="重要事件" items={report.events} listen={listen} />
            {Object.keys(report.people).length>0 && <h3>员工话术</h3>}
            {Object.entries(report.people).map(([name, p]) => (
              <div className="wc-rule" key={name}>
                <strong>{name}</strong>
                <div>
                  {p.count ? p.count + ' 段录音' : '无录音'}
                  {Object.entries(p.checks).map(([title, counts]) => (
                    <small key={title}>
                      {title} ·{' '}
                      {Object.entries(counts)
                        .map(([k, v]) => k + ' ' + v)
                        .join('、')}
                    </small>
                  ))}
                  {p.count > 0 && !Object.keys(p.checks).length && <small>暂无适用话术结果</small>}
                </div>
              </div>
            ))}

            {report.evidence.length > 0 && (
              <details>
                <summary>话术依据与人工复核（{report.evidence.length}）</summary>
                {report.evidence.map((r, i) => (
                  <Evidence
                    key={[day, r.record, r.segment, r.version, i].join('-')}
                    row={r}
                    records={records}
                    api={api}
                    listen={listen}
                    changed={() => {
                      setMessage('复核已保存');
                      setRevision((v) => v + 1);
                    }}
                  />
                ))}
              </details>
            )}
            <Entries title="待解决事项" items={report.tasks} listen={listen} /></> : <>
              <p>{report.count} 条正式记录 · 已分析 {report.done} · 待分析 {report.pending} · 分析失败 {report.failed}</p>
              {report.undated > 0 && <p>另有 {report.undated} 条缺少时间，未计入本日。</p>}
              <p>{Object.entries(report.categories || report.reviews || {}).map(([name,count]) => `${name} ${count}`).join(' · ')}</p>
              {[['重要发现',report.events],['待办事项',report.tasks]].map(([label,rows]) => <section key={label as string}>
                <h3>{label as string}</h3>{(rows as Entry[]).length ? <ScrollList label={label as string}>{(rows as Entry[]).map((row,i) => <div className="wc-rule" key={i}>
                  <div><strong>{row.title}</strong><small>{[row.point,row.result,row.state].filter(Boolean).join(' · ')}</small></div>
                  <a className="text-button" href={channel==='camera'?'#vision/'+row.record:'#phone/'+row.record}>查看来源</a>
                </div>)}</ScrollList> : <p>暂无有据可查的条目。</p>}
              </section>)}

            </>}
            <div className="wc-actions">
              {channel === 'voice' && report.count > 0 && <ActionButton
                className="secondary"
                disabled={busy}
                onClick={() =>
                  act(async () => {
                    setMessage((await api(base + '/prepare', 'POST', { day })).message);
                    setRevision((v) => v + 1);
                  })
                }
              >
                用已有转写检查话术
              </ActionButton>}
              <ActionButton
                className="secondary"
                disabled={busy}
                onClick={() =>
                  act(async () => {
                    setParts({
                      label: '群消息预览',
                      items: (await api(base + '/message-preview', 'POST', { day, update })).parts,
                    });
                  })
                }
              >
                {busy ? '正在处理…' : '预览群消息'}
              </ActionButton>
              {admin && (
                <ActionButton
                  className="primary"
                  disabled={busy || !settings?.configured || (!!latest && !update)}
                  onClick={() =>
                    act(async () => {
                      await api(base + '/send', 'POST', { day, update, previous: latest?.revision || 0 });
                      setMessage('日报已加入发送队列，可在发送记录查看回执');
                    })
                  }
                >
                  {update ? '发送更新版' : '发送日报'}
                </ActionButton>
              )}
            </div>
          </>
        )}
      </section>
      {runs.length > 0 && <section className="panel wc-card">
        <h2>发送记录</h2>
        {runs.map((r) => (
          <div className="wc-rule" key={r.id}>
            <div>
              <strong>
                {r.day} · 第 {r.revision} 版
              </strong>
              <small>
                {r.state} · 已送达 {r.sent}/{r.total} 条　{r.info}
              </small>
            </div>
            <div className="wc-actions">
              {r.total > 0 && (
                <ActionButton
                  className="text-button"
                  onClick={() =>
                    act(async () =>
                      setParts({
                        label: r.day + ' · 第 ' + r.revision + ' 版',
                        items: (await request<{ parts: string[] }>(base + '/history/' + r.id)).parts,
                      }),
                    )
                  }
                >
                  查看消息
                </ActionButton>
              )}
              {admin &&
                (r.state === '回执未知'
                  ? ['已收到', '确认未收到']
                  : ['生成失败', '发送失败'].includes(r.state)
                    ? ['重试']
                    : []
                ).map((a) => (
                  <ActionButton
                    key={a}
                    className="secondary"
                    disabled={busy}
                    onClick={() =>
                      act(async () => {
                        await api(base + '/history/' + r.id, 'POST', { action: a });
                        setMessage('已更新发送进度');
                      })
                    }
                  >
                    {a}
                  </ActionButton>
                ))}
            </div>
          </div>
        ))}
      </section>}
      {parts && (
        <section className="panel wc-card" role="region" aria-label={parts.label}>
          <div className="wc-line">
            <h2>{parts.label}</h2>
            <button className="secondary" onClick={() => setParts(null)}>
              收起消息
            </button>
          </div>
          {parts.label === '群消息预览' && <p>发送时按最新数据重新生成。</p>}
          {parts.items.map((s, i) => (
            <pre key={i}>{s}</pre>
          ))}
        </section>
      )}
    </div>
  );
}
