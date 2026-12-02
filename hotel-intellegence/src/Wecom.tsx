import { useEffect, useState, type ComponentProps } from 'react';
import BadgeWecom from './BadgeWecom';
import './wecom.css';

const channels = [{ id: 'camera', title: '摄像头巡检', detail: '巡检结果、异常与整改' },
  { id: 'voice', title: '语音分析', detail: '挂牌与胸牌、话术与待办' },
  { id: 'phone', title: '电话录音', detail: '通话分类、客需与工单' }] as const;
export type WecomChannel = typeof channels[number]['id'];

function selectedChannel(): WecomChannel {
  const value = location.hash.split('/')[1];
  return channels.find(c => c.id === value)?.id || 'voice';
}

export default function Wecom(props: ComponentProps<typeof BadgeWecom>) {
  const [channel, setChannel] = useState<WecomChannel>(selectedChannel);
  useEffect(() => {
    const changed = () => setChannel(selectedChannel());
    window.addEventListener('hashchange', changed);
    return () => window.removeEventListener('hashchange', changed);
  }, []);
  return <div className="wc-page">
    <header className="bd-heading"><div><h1>企微推送</h1><p>三类每日结构化信息 · 独立设置 · DeepSeek 编辑消息</p></div></header>
    <nav className="wc-channels" aria-label="企微日报类型">{channels.map(c => <button key={c.id}
      aria-current={channel === c.id ? 'page' : undefined} onClick={() => {
        history.replaceState(null, '', '#wecom/' + c.id); setChannel(c.id);
      }}><strong>{c.title}</strong><span>{c.detail}</span></button>)}</nav>
    <BadgeWecom key={channel} {...props} channel={channel}/>
  </div>;
}
