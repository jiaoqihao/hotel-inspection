import { createContext, useContext, useEffect, useRef, type ReactNode, type Ref } from 'react';
import { Camera, Headphones, Phone, ClipboardList, type LucideIcon } from 'lucide-react';

export const workAreas = [
  { page: 'vision', label: '摄像头巡检', Icon: Camera },
  { page: 'badge', label: '挂牌与胸牌语音', Icon: Headphones },
  { page: 'phone', label: '前台电话', Icon: Phone },
];

export const WorkspaceTools = createContext<ReactNode>(null);

export function WorkHeading({ title, meta, children, headingRef }: {
  title: string; meta?: ReactNode; children?: ReactNode; headingRef?: Ref<HTMLHeadingElement>;
}) {
  const tools = useContext(WorkspaceTools);
  return <header className="work-heading">
    <div className="heading-title"><h1 ref={headingRef}>{title}</h1>{meta && <small>{meta}</small>}</div>
    {(tools || children) && <div className="heading-tools">{children}{tools}</div>}
  </header>;
}

export function ModuleNav({label,items,current,select}: {
  label:string; items: readonly (readonly [string,string])[]; current:string; select:(id:string)=>void;
}) {
  const ref=useRef<HTMLElement>(null);
  useEffect(()=>{
    const nav=ref.current, button=nav?.querySelector<HTMLElement>('[aria-current="page"]');
    if (!nav || !button) return;
    const bounds=nav.getBoundingClientRect(), box=button.getBoundingClientRect();
    if (box.left<bounds.left) nav.scrollLeft+=box.left-bounds.left;
    else if (box.right>bounds.right) nav.scrollLeft+=box.right-bounds.right;
  },[current]);
  return <nav className="workspace-nav" ref={ref} aria-label={label}>
    {items.map(([id,name])=><button key={id} aria-current={id===current?'page':undefined} onClick={()=>select(id)}>{name}</button>)}
  </nav>;
}

export function EmptyState({ title, detail, icon: Icon = ClipboardList }: {
  title: string; detail?: string; icon?: LucideIcon;
}) {
  return <div className="work-empty">
    <span className="work-icon"><Icon size={22} aria-hidden="true"/></span>
    <strong>{title}</strong>{detail && <p>{detail}</p>}
  </div>;
}

export function StateTag({ value }: { value: string }) {
  const tone = ['已完成','已确认','已复查','等待下次巡检'].includes(value) ? 'green'
    : ['待整改','待复核','到期候检','等待或正在分析','抓帧中','分析中'].includes(value) ? 'amber'
    : value.includes('失败') ? 'red' : 'neutral';
  return <span className={`tag ${tone}`}>{value}</span>;
}
