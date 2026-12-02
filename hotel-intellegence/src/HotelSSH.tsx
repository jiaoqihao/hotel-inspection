import { ActionButton } from './ActionButton';
import {useEffect, useState} from 'react';
import {Network} from 'lucide-react';
import {request, useHotel} from './Store';

type Endpoint = {host: string; port: number; username: string; hostKey: string};
type Status = {endpoint: Endpoint | null; publicKey: string; enabled: boolean; state: string;
  message: string; collector: boolean; lastContact: number | null};
const blank: Endpoint = {host: '', port: 22, username: 'hub', hostKey: ''};
const base = 'api/hub-ssh';

export default function HotelSSH({token}: {token: string}) {
  const hotel = useHotel();
  const [status, setStatus] = useState<Status | null>(null);
  const [form, setForm] = useState<Endpoint>(blank);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState('');
  const [offline, setOffline] = useState(false);

  useEffect(() => {
    if (!hotel) return;
    let active = true, initialized = false;
    let timer: ReturnType<typeof setTimeout>;
    async function refresh() {
      try {
        const data = await request<Status>(base);
        if (active) {
          setStatus(data);
          setOffline(false);
          if (!initialized) {setForm(data.endpoint || blank); initialized = true;}
        }
      } catch { if (active) setOffline(true); }
      if (active) timer = setTimeout(refresh, 4000);
    }
    void refresh();
    return () => {active = false; clearTimeout(timer);};
  }, [hotel]);

  if (!hotel) return <section className="work-card hotel-ssh">
    <header className="work-card-head"><Network size={19}/><h2>前台主机 SSH 连接</h2></header>
    <div className="ssh-body"><p>请先在「酒店配置」中添加或进入酒店，再配置该店的前台主机连接。</p></div>
  </section>;
  const dirty = !status?.endpoint || Object.keys(blank).some(k =>
    form[k as keyof Endpoint] !== status.endpoint?.[k as keyof Endpoint]);
  const locked = busy || !status || status.enabled;
  const canConnect = !busy && !offline && !dirty && Boolean(status?.publicKey && token);
  async function action(which: 'save' | 'key' | 'test' | 'connect' | 'disconnect') {
    setBusy(true); setMessage('');
    try {
      const options = {method: which === 'save' ? 'PUT' : 'POST',
        headers: {'Content-Type': 'application/json', 'x-local-token': token},
        body: which === 'save' ? JSON.stringify(form) : undefined};
      if (which === 'test') {
        setMessage((await request<{message: string}>(base + '/test', options)).message);
      } else {
        const next = await request<Status>(which === 'save' ? base : base + '/' + which, options);
        setStatus(next);
        if (which === 'save') {setForm(next.endpoint || blank); setMessage('本店 SSH 配置已保存。');}
      }
    } catch (e) {setMessage((e as Error).message);}
    finally {setBusy(false);}
  }
  return <section className="work-card hotel-ssh">
    <header className="work-card-head"><Network size={19}/><h2>前台主机 SSH 连接</h2></header>
    <div className="ssh-body">
      <p>{hotel} · <strong>{offline ? '状态暂不可用' : status?.state || '正在读取'}</strong></p>
      {status?.message && <p>{status.message}</p>}
      <form onSubmit={e => {e.preventDefault(); void action('save');}}>
        <fieldset disabled={locked}>
          <label>SSH 主机地址<input required value={form.host} placeholder="可从服务器访问的 IP 或域名"
            onChange={e => setForm({...form, host:e.target.value})}/></label>
          <div className="form-row"><label>SSH 端口<input type="number" required min={1} max={65535}
            value={form.port || ''} onChange={e => setForm({...form, port:Number(e.target.value)})}/></label>
          <label>登录用户<input required value={form.username} onChange={e => setForm({...form, username:e.target.value})}/></label></div>
          <label>前台主机公钥<textarea required rows={2} spellCheck={false} placeholder="ssh-ed25519 AAAA…"
            value={form.hostKey} onChange={e => setForm({...form, hostKey:e.target.value})}/></label>
          <p>在前台 Linux 主机上运行 <code>cat /etc/ssh/ssh_host_ed25519_key.pub</code> 可查看主机公钥。</p>
          <button className="secondary small" disabled={!dirty || !token}>保存连接配置</button>
        </fieldset>
      </form>
      {status?.publicKey ? <label>平台登录公钥<textarea readOnly rows={2} value={status.publicKey}
        onFocus={e => e.currentTarget.select()}/><small>将此行加入前台登录用户的 ~/.ssh/authorized_keys。</small></label> :
        <ActionButton className="secondary small" disabled={busy || !status || !token} onClick={() => action('key')}>生成本店登录公钥</ActionButton>}
      <div className="ssh-actions">
        <ActionButton className="secondary small" disabled={!canConnect} onClick={() => action('test')}>测试 SSH 登录</ActionButton>
        {status?.enabled ? <ActionButton className="secondary small" disabled={busy || !token}
          onClick={() => action('disconnect')}>断开连接</ActionButton> :
          <ActionButton className="primary small" disabled={!canConnect} onClick={() => action('connect')}>连接前台主机</ActionButton>}
      </div>
      {status && <p>{status.collector ? '采集端连接地址为 http://127.0.0.1:8765，使用本店采集密钥。' :
        '本店可以测试和保持 SSH 登录。开启前台采集并配置本店采集密钥后，连接将转发巡检任务与图片。'}</p>}
      {status?.lastContact && <p>最近采集通信　{new Date(status.lastContact * 1000).toLocaleString('zh-CN')}</p>}
      {message && <p className="work-notice" role="status">{message}</p>}
    </div>
  </section>;
}
