import { downloadServerHtml } from './export';
import { ActionButton } from './ActionButton';
import { useEffect, useRef, useState } from 'react';
import { ArrowLeft, ChevronRight, ClipboardList, FileImage, Plus, Upload, Video } from 'lucide-react';
import { EmptyState, WorkHeading, StateTag } from './Workspace';
import {useHotel} from './Store';
import HotelFilter from './HotelFilter';
import UniformStyles from './UniformStyles';

type Summary = { hotel?:string; id: string; filename: string; created: string; scene: string; state: string; review: string };
type Attempt = {hotel?:string; name:string; started:number; outcome:string; job:string|null};
type Group = { gesture?:{person:number; seconds:number; style:string}; frames: {file: string; role?:string; seconds: number | null}[]; findings: {name: string; status: string; detail: string; level: string}[] };
type Report = Summary & {kind: string; error: string; groups: Group[]; model: string; reviewNote?: string; gestureCount?:number; gestureVersion?:number; sourceJobId?: string; recheckId?: string; retestedAt?: string; retestError?: string};
type Setup = {hotels?:string[]; poseInstalled?:boolean; installed: boolean; profiles: Record<string,string[]>; model: string};
const base = 'api/vision';
const PAGE_SIZE = 8;
const stamp = (s: number | null) => s === null ? '输入图片' : `${Math.floor(s / 60)}:${(s % 60).toFixed(2).padStart(5,'0')}`;
async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(base + path, init);
  if (!response.ok) {
    const body = await response.json().catch(() => ({}));
    throw new Error(typeof body.detail === 'string' ? body.detail : '巡检服务请求失败');
  }
  return response.json();
}
function exportReport(report: Report) {
  const url = URL.createObjectURL(new Blob([JSON.stringify(report, null, 2)], {type: 'application/json'}));
  const link = document.createElement('a');
  link.href = url;
  link.download = report.filename + '-巡检报告.json';
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export default function Vision({navigation,token,pending,setPending,canExport=true}: {navigation: React.ReactNode;token: string;pending:boolean;setPending:(value:boolean)=>void;canExport?:boolean}) {
  const workspace = useHotel();
  const [creating, setCreating] = useState(false);
  const fileInput = useRef<HTMLInputElement>(null);
  const [setup, setSetup] = useState<Setup | null>(null);
  const [scene, setScene] = useState('公区卫生');
  const [checks, setChecks] = useState<string[] | null>(null);
  const [file, setFile] = useState<File | null>(null);
  const [interval, setIntervalValue] = useState(5);
  const [standard, setStandard] = useState('');
  const [tie,setTie] = useState('');
  const [hair,setHair] = useState('');
  const [result, setResult] = useState<{query: string; jobs: Summary[]} | null>(null);
  const [hotelFilter,setHotelFilter] = useState<string|null>(null);
  const [cameraHotels,setCameraHotels] = useState<string[]>([]);
  const [uploadHotel,setUploadHotel] = useState('');
  const hotelQuery = hotelFilter === null ? '' : '&hotel='+encodeURIComponent(hotelFilter);
  const hotels = [...new Set([...cameraHotels,...(setup?.hotels||[])])].sort();
  const [history,setHistory] = useState<Attempt[]>([]);
  const [historyOffline,setHistoryOffline] = useState(false);
  const [offset, setOffset] = useState(0);
  const listQuery = '/jobs?limit=' + (PAGE_SIZE + 1) + '&offset=' + offset + '&pending=' + pending + hotelQuery;
  const jobs = result?.query === listQuery ? result.jobs : [];
  const hasNext = jobs.length > PAGE_SIZE;
  const [id, setId] = useState(window.location.hash.match(/^#vision\/([a-f0-9]{32})$/)?.[1] || '');
  const [report, setReport] = useState<Report | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [refreshError, setRefreshError] = useState('');
  const [note, setNote] = useState('');
  const options = setup?.profiles[scene] || [];
  const chosen = checks ?? options;
  const gestureScan = scene==='前台接待' && chosen.includes('仪容仪表') && (!file || /\.(mp4|mov|mkv|avi|webm|m4v)$/i.test(file.name));
  async function importTemplate(input?: File) {
    if (!input || !setup) return;
    try {
      if (input.size > 32768) throw new Error();
      const template = JSON.parse(await input.text());
      const allowed = setup.profiles[template.scene];
      if (!allowed || !Array.isArray(template.checks) || !template.checks.length ||
          !template.checks.every((x: unknown) => typeof x === 'string' && allowed.includes(x)) ||
          typeof template.standard !== 'string' || template.standard.length > 1200) throw new Error();
      setScene(template.scene); setChecks(template.checks); setStandard(template.standard); setError('');
    } catch {setError('模板格式无效，请使用下方示例中的场景和检查项名称。');}
  }
  useEffect(() => {
    let active = true;
    let timer: ReturnType<typeof setTimeout>;
    async function refresh() {
      try {
        const [config, list, selected] = await Promise.all([
          request<Setup>('/status'), request<Summary[]>(listQuery), id ? request<Report>('/jobs/' + id) : null]);
        if (active) {
          setSetup(config); setResult({query: listQuery, jobs: list}); setReport(selected); setRefreshError('');
          if (!id && offset > 0 && !list.length) setOffset(Math.max(0, offset - PAGE_SIZE));
        }
      } catch (e) { if (active) setRefreshError((e as Error).message); }
      if (active) timer = setTimeout(refresh, 2500);
    }
    refresh();
    return () => {active = false; clearTimeout(timer);};
  }, [id,offset,listQuery]);
  useEffect(() => {
    if(id || creating) return;
    let active=true;
    let timer: ReturnType<typeof setTimeout>;
    async function refreshHistory(){
      try {
        const response=await fetch('api/patrol'+(hotelQuery?'?'+hotelQuery.slice(1):''));
        if(!response.ok)throw Error();
        const result=await response.json();
        if(active){setHistory(result.history);setCameraHotels(result.hotels||[]);setHistoryOffline(false);}
      } catch {if(active)setHistoryOffline(true);}
      if(active)timer=setTimeout(refreshHistory,3500);
    }
    refreshHistory();
    return ()=>{active=false;clearTimeout(timer);};
  },[id,creating,hotelQuery]);
  function select(next: string) {
    window.history.replaceState(null, '', next ? '#vision/'+next : '#vision');
    setCreating(false); setReport(null); setId(next); setNote(''); setError('');}
  async function submit() {
    if (!file || !chosen.length) return;
    setBusy(true); setError('');
    try {
      const body = new FormData();
      body.set('hotel',uploadHotel.trim()); body.set('file',file); body.set('scene',scene); body.set('standard',standard);
      body.set('checks',JSON.stringify(chosen)); body.set('interval',String(interval));
      if(gestureScan){body.set('tieStyle',tie);body.set('hairStyle',hair);}
      const job = await request<{id:string}>('/jobs',{method:'POST', headers:{'x-local-token':token},body});
      select(job.id);
    } catch(e) {setError((e as Error).message);}
    finally {setBusy(false);}
  }
  async function action(state?: string) {
    setBusy(true); setError('');
    try {
      if (state) {
        const updated = await request<Report>('/jobs/'+id+'/review',{method:'POST',headers:{'x-local-token':token,'Content-Type':'application/json'},body:JSON.stringify({state,note:note || report?.reviewNote || ''})});
        setReport(updated);
      } else {
        await request('/jobs/'+id+(report?.state==='失败'?'/retry':'/retest'),{method:'POST',headers:{'x-local-token':token}});
        setReport(await request<Report>('/jobs/'+id));
      }
    } catch(e) {setError((e as Error).message);}
    finally {setBusy(false);}
  }
  const outcomes=new Map(history.map(run=>[run.job,run.outcome]));
  const withoutReport=history.filter(run=>!run.job);
  const visibleJobs = jobs.slice(0, PAGE_SIZE);
  return <section className="work-page vision">
    {(creating || id) && <button className="work-back" onClick={()=>select('')}><ArrowLeft size={16}/>返回巡检记录</button>}
    <WorkHeading title={creating ? '新建巡检' : id ? '巡检报告' : '摄像头巡检'}>
      {!creating && !id && <button className="primary" onClick={()=>{setError('');setUploadHotel(workspace || hotelFilter || '');setCreating(true);}}><Plus size={16}/>新建巡检</button>}
    </WorkHeading>{navigation}
    {(error || refreshError) && <p role="alert" className="work-notice">{error || refreshError}</p>}
    {creating && <section className="work-card vision-card vision-compose">
      <p className="work-muted">采样画面和检查标准将发送至已配置的云端视觉 API，原始视频保留在本机。</p>
      <input hidden ref={fileInput} type="file" accept=".jpg,.jpeg,.png,.bmp,.webp,.mp4,.mov,.mkv,.avi,.m4v,.webm" onChange={e=>setFile(e.target.files?.[0] || null)}/>
      <button className="vision-upload" onClick={()=>fileInput.current?.click()}>
        <span className="work-icon"><Upload size={22}/></span><strong>{file?.name || '选择图片或视频'}</strong>
        <small>{file ? '点击更换素材' : '单文件最多 300 MB，视频最长 30 分钟'}</small>
      </button>
      <h2>检查设置</h2>
      <label>所属酒店<input readOnly={Boolean(workspace)} list="inspection-hotels" maxLength={80} value={uploadHotel} onChange={e=>setUploadHotel(e.target.value)} placeholder="选择或输入酒店名称"/></label>
      <datalist id="inspection-hotels">{hotels.filter(Boolean).map(h=><option key={h} value={h}/>)}</datalist>
      <div className="vision-fields"><label>巡检场景<select value={scene} onChange={e=>{setScene(e.target.value); setChecks(null);}}>{Object.keys(setup?.profiles || {'公区卫生':[]}).map(s=><option key={s}>{s}</option>)}</select></label>
      <label>视频采样间隔（秒）<input type="number" min="1" max="120" value={interval} onChange={e=>setIntervalValue(Number(e.target.value))}/></label></div>
      <fieldset className="vision-options"><legend>检查项</legend>{options.map(name=><label key={name}><input type="checkbox" checked={chosen.includes(name)} onChange={e=>setChecks(e.target.checked ? [...chosen,name] : chosen.filter(x=>x!==name))}/>{name}</label>)}</fieldset>
      {gestureScan && <UniformStyles tie={tie} hair={hair} onTie={setTie} onHair={setHair}/>}
      <label>现场检查标准（选填）<textarea rows={2} maxLength={1200} value={standard} onChange={e=>setStandard(e.target.value)} placeholder="例如：画面右侧门内为禁入区域；仅在该条件适用于本段素材时填写。"/></label>
      <details className="vision-group"><summary>导入场景检查模板</summary><code>{JSON.stringify({scene:'公区卫生',checks:['地面垃圾','物品乱堆'],standard:'只检查通道可见地面。'})}</code><label>模板文件<input type="file" accept=".json" onChange={e=>importTemplate(e.target.files?.[0])}/></label></details>
      <p className="muted">{gestureScan ? '每秒约取 4 帧，识别全身正对镜头、单手举过肩保持半秒的动作。其他检查项最多选取 8 个时间窗口。' : '每段选取最多 8 个时间窗口，每个窗口最多 3 帧。长视频会拉大窗口间隔，短时事件可能未被采到。'}</p>
      {gestureScan && setup?.poseInstalled===false && <p role="alert">姿态模型未安装，请运行 python -m local.setup_vision。</p>}
      <div className="compose-foot"><ActionButton className="primary" disabled={busy || !file || !token || !chosen.length || !setup?.installed || (gestureScan && setup.poseInstalled===false) || interval<1 || interval>120} onClick={submit}>{busy?'正在提交…':'开始云端分析'}</ActionButton>
      <small>{setup ? (setup.installed ? setup.model : '等待视觉 API 配置') : '正在连接巡检服务…'}</small></div></section>}
    {id && !report && !refreshError && <p role="status">正在读取巡检记录…</p>}
    {id && report && <section className="work-card vision-card vision-report"><div className="section-title"><div><h2>{report.filename}</h2><p>{report.hotel||'未分配酒店'} · {report.scene} · {report.kind}　<StateTag value={report.state}/> <StateTag value={report.review}/></p></div>
      <div className="vision-checks"><ActionButton className="secondary small" disabled={busy || !token || !['已完成','失败'].includes(report.state)} onClick={()=>action()}>{report.state==='复测中'?'复测中…':'复测'}</ActionButton>
        {report.state==='已完成' && canExport && <><ActionButton className="secondary small" onClick={()=>downloadServerHtml(base+'/jobs/'+id+'/export','inspection-'+id.slice(0,8)+'.html').catch(e=>setError(e.message))}>导出图文报告</ActionButton><button className="secondary small" onClick={()=>exportReport(report)}>导出 JSON</button></>}</div></div>
      {report.state==='复测中' && <p role="status">已提交复测，完成后自动更新结果。</p>}
      {report.retestError && <p role="alert">{report.retestError}</p>}
      {report.retestedAt && <small>最近复测　{new Date(report.retestedAt).toLocaleString('zh-CN',{hour12:false})}</small>}
      {report.recheckId && <button className="secondary small" onClick={()=>select(report.recheckId!)}>查看全身仪容复检</button>}
      {report.sourceJobId && <button className="secondary small" onClick={()=>select(report.sourceJobId!)}>查看原巡检</button>}
      {report.state==='分析中' && <p role="status">正在调用云端视觉 API，已完成 {report.groups.length} 组画面。</p>}
      {report.state==='已完成' && report.gestureCount===0 && <p>{report.gestureVersion===2?'未检测到完整转身。':'未检测到符合条件的举手。'}</p>}
      {report.state==='已完成' && report.groups.length>0 && <p>{report.groups.some(g=>g.findings.some(f=>f.status==='发现异常')) ?
        '待核实异常：'+[...new Set(report.groups.flatMap(g=>g.findings.filter(f=>f.status==='发现异常').map(f=>f.level+' · '+f.name)))].join('、') :
        report.groups.some(g=>g.findings.some(f=>f.status==='无法判断')) ? '采样画面中未报告异常，部分检查项无法判断。' : '所检查的画面中未见所选异常。'}</p>}
      {report.error && <p role="alert">{report.error}</p>}
      {report.groups.map((group,i)=><details className="vision-group" key={i} open={report.groups.length===1 || undefined}>
        <summary>{group.gesture && `举手者 ${group.gesture.person} · ${group.gesture.style} · `}{stamp(group.frames[0].seconds)}{group.frames.length>1 && ' – '+stamp(group.frames[group.frames.length-1].seconds)} · {group.findings.filter(x=>x.status==='发现异常').length} 项异常{group.findings.some(x=>x.level==='取证缺失') && '（其中 '+group.findings.filter(x=>x.level==='取证缺失').length+' 项取证缺失）'}{group.findings.some(x=>x.status==='无法判断') && ' · '+group.findings.filter(x=>x.status==='无法判断').length+' 项无法判断'}</summary>
        <div className={group.gesture ? 'vision-frames gesture-overview' : 'vision-frames'}>
          {(group.gesture ? group.frames.slice(0, 1) : group.frames).map(f=><figure key={f.file}>
            <a href={base+'/jobs/'+id+'/frames/'+f.file} target="_blank" rel="noreferrer"><img src={base+'/jobs/'+id+'/frames/'+f.file} alt={(f.role || '证据图')+' '+stamp(f.seconds)}/></a>
            <figcaption>{f.role} {stamp(f.seconds)}</figcaption>
          </figure>)}
        </div>
        {group.findings.map(f=><div className="finding" key={f.name}><strong>{f.name}</strong> <span className={'tag '+(f.status==='发现异常'?'amber':f.status==='未见异常'?'green':'neutral')}>{f.status}</span> {f.level}<p>{f.detail}</p></div>)}</details>)}
      {report.state==='已完成' && <div><label>复核与整改记录<textarea placeholder={report.reviewNote || '填写复核意见或整改结果'} value={note} maxLength={1000} onChange={e=>setNote(e.target.value)}/></label>{report.reviewNote && <p>已记录：{report.reviewNote}</p>}<div className="vision-checks">{['已确认','已标误报','待整改','已复查'].map(state=><ActionButton className="secondary small" disabled={busy} key={state} onClick={()=>action(state)}>{state}</ActionButton>)}</div></div>}</section>}
    {!id && !creating && <section className="work-card vision-ledger">
      <header className="work-card-head">{!workspace && <HotelFilter hotels={hotels} value={hotelFilter} onChange={h=>{setOffset(0);setHotelFilter(h);}}/>}
        <div className="work-switch" aria-label="复核状态">{[false,true].map(value=><button key={String(value)} aria-pressed={pending===value}
          onClick={()=>{setOffset(0);setPending(value);}}>{value?'待整改':'全部记录'}</button>)}</div>
      </header>
      {historyOffline && <p className="work-notice" role="status">点位运行状态暂时无法更新。</p>}
      {!pending && offset===0 && withoutReport.length>0 && <details className="patrol-attempts">
        <summary>最近未生成报告的巡检（{withoutReport.length}）</summary>
        <ul>{withoutReport.map((run,i)=><li key={run.started+'-'+i}><strong>{run.hotel||'未分配酒店'} · {run.name}</strong>
          <span>{new Date(run.started*1000).toLocaleString('zh-CN')}</span><span>{run.outcome}</span></li>)}</ul>
      </details>}
      {visibleJobs.length ? <ul className="vision-list">{visibleJobs.map(job=>
        <li key={job.id}><button onClick={()=>select(job.id)}>
          <span className="work-icon"><FileImage size={19}/></span>
          <span className="job-name"><strong>{job.filename}</strong><small>{job.hotel||'未分配酒店'} · {job.scene} · {new Date(job.created).toLocaleString('zh-CN',{month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hour12:false})}{outcomes.has(job.id) && ' · '+outcomes.get(job.id)}</small></span>
          <span className="job-states"><StateTag value={job.state}/><StateTag value={job.review}/></span><ChevronRight size={16}/>
        </button></li>)}</ul> : <EmptyState icon={Video}
          title={result?.query !== listQuery ? (refreshError ? '巡检记录暂不可用' : '正在读取巡检记录…') : pending ? '暂无待整改记录' : '暂无巡检报告'}/>}
      {(offset > 0 || hasNext) && <nav className="work-pager" aria-label="巡检记录分页">
        <button className="secondary small" disabled={!offset} onClick={()=>setOffset(Math.max(0, offset - PAGE_SIZE))}>上一页</button>
        <span aria-live="polite">第 {offset / PAGE_SIZE + 1} 页</span>
        <button className="secondary small" disabled={!hasNext} onClick={()=>setOffset(offset + PAGE_SIZE)}>下一页</button>
      </nav>}
    </section>}
  </section>;
}

