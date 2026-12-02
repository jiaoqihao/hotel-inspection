import { ModuleNav, WorkHeading } from './Workspace';
import { useEffect, useState, type ComponentProps } from 'react';
import BadgeWecom from './BadgeWecom';
import './wecom.css';

export const channels = [{ id: 'camera', title: '摄像头巡检' },
  { id: 'voice', title: '语音分析' },
  { id: 'phone', title: '电话录音' }] as const;
export type WecomChannel = typeof channels[number]['id'];

function selectedChannel(): WecomChannel {
  const value = location.hash.split('/')[1];
  return channels.find(c => c.id === value)?.id || 'voice';
}

export default function Wecom({ onChannel, ...props }: ComponentProps<typeof BadgeWecom> & {onChannel: (id: string) => void}) {
  const [channel, setChannel] = useState<WecomChannel>(selectedChannel);
  useEffect(() => {
    const changed = () => setChannel(selectedChannel());
    window.addEventListener('hashchange', changed);
    return () => window.removeEventListener('hashchange', changed);
  }, []);
  useEffect(() => { onChannel(channel); }, [channel, onChannel]);
  return <div className="wc-page">
    <WorkHeading title="企微推送"/>
    <ModuleNav label="企微日报类型" items={channels.map(c=>[c.id,c.title])} current={channel}
      select={id=>{ const next=channels.find(c=>c.id===id)!; history.replaceState(null,'','#wecom/'+next.id); setChannel(next.id); }}/>
    <BadgeWecom key={channel} {...props} channel={channel}/>
  </div>;
}
