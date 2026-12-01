export default function HotelFilter({hotels, value, onChange}: {
  hotels: string[]; value: string|null; onChange: (hotel: string|null)=>void;
}) {
  return <label>筛选酒店 <select value={value===null?'all':'hotel:'+value}
    onChange={e=>onChange(e.target.value==='all'?null:e.target.value.slice(6))}>
    <option value="all">全部酒店</option>
    {hotels.map(h=><option key={h} value={'hotel:'+h}>{h||'未分配酒店'}</option>)}
  </select></label>;
}
