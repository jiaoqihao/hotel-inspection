import {useState, type FormEvent} from 'react';
import {Building2} from 'lucide-react';
import {hotelUrl, request, useHotelSession} from './Store';

export default function HotelConfiguration({token}: {token: string}) {
  const session = useHotelSession();
  const [adding, setAdding] = useState(false);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState('');
  if (!session) return null;
  const admin = session.user?.role === '管理员';
  async function create(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (!session) return;
    const form = e.currentTarget;
    const data = Object.fromEntries(new FormData(form));
    if (data.password !== data.confirmPassword) {
      setMessage('两次输入的密码不一致。');
      return;
    }
    setBusy(true); setMessage('');
    try {
      const hotel = await request<{key: string}>('api/hotels', {
        method: 'POST', headers: {'Content-Type':'application/json', 'x-local-token':token},
        body: JSON.stringify({hotel:data.hotel, username:data.username, password:data.password}),
      });
      form.reset();
      location.assign(hotelUrl(session, hotel.key) + '#settings');
    } catch (err) { setMessage((err as Error).message); setBusy(false); }
  }
  return <section className="work-card hotel-config" id="hotel-settings">
    <header className="work-card-head"><Building2 size={19}/><h2>酒店配置</h2></header>
    <div className="config-body">
      <p>当前酒店：<strong>{session.hotel || '尚未选择'}</strong></p>
      <p>本机与服务器使用相同配置方式，各自保存酒店、账号和业务数据。</p>
      {session.hotels.length ? <div className="hotel-entry-list">{session.hotels.map(h =>
        <a className="secondary small" key={h.key} href={hotelUrl(session,h.key) + '#settings'}>
          {h.name}{h.name === session.hotel ? ' · 当前酒店' : ' · 进入设置'}
        </a>)}</div> : <p>尚未登记酒店。请添加酒店后配置前台主机和业务设备。</p>}
      {admin && <button className="secondary small" aria-expanded={adding}
        onClick={() => {setAdding(!adding);setMessage('');}}>{adding ? '收起添加酒店' : '添加酒店'}</button>}
      {admin && adding && <form onSubmit={create} aria-label="添加酒店">
        <fieldset disabled={busy}>
          <label>酒店名称或编号<input name="hotel" required maxLength={80} placeholder="例如：001 或 苏州新区店" autoComplete="off"/></label>
          <label>管理员账号<input name="username" required maxLength={100} defaultValue="manager" autoComplete="username"/></label>
          <div className="form-row">
            <label>管理员密码<input name="password" type="password" required minLength={12} maxLength={512} autoComplete="new-password"/></label>
            <label>确认密码<input name="confirmPassword" type="password" required minLength={12} maxLength={512} autoComplete="new-password"/></label>
          </div>
          <p>密码至少 12 位。请记住酒店名称和账号密码；酒店名称作为固定标识使用。</p>
          <p>新酒店从空白工作台开始，不会迁移或删除现有记录。本机模式可直接进入；账号用于该酒店的多人登录。</p>
          <button className="primary small" disabled={!token}>{busy ? '正在创建…' : '保存并进入酒店'}</button>
        </fieldset>
      </form>}
      {message && <p className="work-notice" role="alert">{message}</p>}
    </div>
  </section>;
}
