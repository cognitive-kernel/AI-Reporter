import { $, api, credentials, settingsPayload, loadSettings } from './api.js';
import { runScanJob, renderScanResult, resumeActiveScanJob } from './scan_jobs.js';
import { updateState } from './state.js';
import { prepareChartData } from './chart_data.mjs';
function drawChart(spec,rows){
$('chart').innerHTML='';
const prepared=prepareChartData(spec,rows);
if(!prepared.valid){
 if(prepared.reason!=='no_data')$('chart').textContent='نمودار به‌دلیل نامعتبر بودن مقادیر قابل نمایش نیست.';
 return;
}
const ns='http://www.w3.org/2000/svg',svg=document.createElementNS(ns,'svg');
svg.setAttribute('viewBox','0 0 900 440');svg.setAttribute('role','img');
const title=document.createElementNS(ns,'text');title.setAttribute('x','450');title.setAttribute('y','28');title.setAttribute('text-anchor','middle');title.setAttribute('font-size','20');title.textContent=spec.title;svg.append(title);
const vals=prepared.values,labels=prepared.labels;
const left=65,right=855,top=65,base=370,width=right-left,height=base-top;
const add=(tag,attrs,text)=>{const e=document.createElementNS(ns,tag);Object.entries(attrs).forEach(([k,v])=>e.setAttribute(k,v));if(text!==undefined)e.textContent=text;svg.append(e);return e};
const yMin=Math.min(0,...vals),yMax=Math.max(0,...vals),yRange=(yMax-yMin)||1;
const yScale=v=>base-((v-yMin)/yRange)*height,zeroY=yScale(0);
add('path',{d:`M${left} ${top} V${base} H${right}`,fill:'none',stroke:'#687386','stroke-width':2});
if(spec.type==='pie'||spec.type==='doughnut'){
const total=vals.reduce((a,b)=>a+b,0);let angle=-Math.PI/2;const radius=135,cx=450,cy=225;
vals.forEach((v,i)=>{const next=angle+v/total*Math.PI*2,x1=cx+radius*Math.cos(angle),y1=cy+radius*Math.sin(angle),x2=cx+radius*Math.cos(next),y2=cy+radius*Math.sin(next),large=next-angle>Math.PI?1:0;add('path',{d:`M${cx} ${cy} L${x1} ${y1} A${radius} ${radius} 0 ${large} 1 ${x2} ${y2} Z`,fill:`hsl(${i*53%360} 55% 55%)`,stroke:'#fff'});add('text',{x:cx+(radius+25)*Math.cos((angle+next)/2),y:cy+(radius+25)*Math.sin((angle+next)/2),'font-size':12,'text-anchor':'middle'},labels[i].slice(0,16));angle=next});
if(spec.type==='doughnut')add('circle',{cx,cy,r:68,fill:'#fff'});
}else if(spec.type==='scatter'){
const xs=prepared.xValues,xMin=Math.min(...xs),xMax=Math.max(...xs),xRange=(xMax-xMin)||1;
const xScale=v=>left+((v-xMin)/xRange)*width;
rows.forEach((row,i)=>{const x=xScale(xs[i]),y=yScale(vals[i]);add('circle',{cx:x,cy:y,r:6,fill:'#3978bd'});});
}else{
const points=[];
vals.forEach((v,i)=>{
const x=left+(i+.5)*width/vals.length,y=yScale(v);points.push([x,y]);
if(spec.type==='bar'){const bw=Math.max(4,width/vals.length*.62);add('rect',{x:x-bw/2,y:Math.min(y,zeroY),width:bw,height:Math.max(1,Math.abs(zeroY-y)),fill:'#3978bd',rx:3});}
add('text',{x,y:base+20,'font-size':12,'text-anchor':'middle'},labels[i].slice(0,14));
});
if((spec.type==='line'||spec.type==='area')&&points.length){
if(spec.type==='area')add('polygon',{points:[[points[0][0],zeroY],...points,[points[points.length-1][0],zeroY]].map(p=>p.join(',')).join(' '),fill:'#3978bd','fill-opacity':'.22'});
add('polyline',{points:points.map(p=>p.join(',')).join(' '),fill:'none',stroke:'#3978bd','stroke-width':3});
points.forEach(p=>add('circle',{cx:p[0],cy:p[1],r:4,fill:'#2459a6'}));
}
}
$('chart').append(svg);
}
function showTable(data){$('data').innerHTML='';if(!data?.columns?.length)return;const table=document.createElement('table'),head=document.createElement('tr');data.columns.forEach(c=>{const th=document.createElement('th');th.textContent=c;head.append(th)});const thead=document.createElement('thead');thead.append(head);table.append(thead);const body=document.createElement('tbody');data.rows.forEach(row=>{const tr=document.createElement('tr');data.columns.forEach(c=>{const td=document.createElement('td');td.textContent=row[c]===null?'NULL':String(row[c]);tr.append(td)});body.append(tr)});table.append(body);$('data').append(table);const note=document.createElement('p');note.className='muted';note.textContent='تعداد ردیف: '+data.row_count+(data.truncated?' (خروجی به سقف تعیین‌شده محدود شده است)':'');$('data').append(note)}
function renderEnvironmentStatus(h){
const root=$('healthResult');root.innerHTML='';const sections=[
['سرویس و مدل‌ها',[['وضعیت Ollama',h.ollama?.available?'در دسترس':'قطع'],['مدل انتخاب‌شده',$('model').value||'—'],['مدل پیشنهادی',h.recommended_model||'—'],['مدل‌های نصب‌شده',(h.ollama?.models||[]).map(m=>m.name).join('، ')||'—']]],
['سیستم',[['سیستم‌عامل',h.hardware?.platform||'—'],['معماری',h.hardware?.architecture||'—'],['نسخه Python',h.hardware?.python||'—'],['پردازنده',h.hardware?.cpu_name||'—'],['تعداد هسته CPU',h.hardware?.cpu_count??'—'],['RAM کل (GB)',h.hardware?.ram_total_gb??'—'],['RAM آزاد (GB)',h.hardware?.ram_available_gb??'—'],['GPU',(h.hardware?.gpu||[]).map(g=>g.name||'').filter(Boolean).join('، ')||'شناسایی نشد'],['درایورهای ODBC',(h.hardware?.odbc_drivers||[]).join('، ')||'—']]]
];
sections.forEach(([heading,rows])=>{const section=document.createElement('div');section.className='scan-section';const h3=document.createElement('h3');h3.textContent=heading;section.append(h3);const table=document.createElement('table'),body=document.createElement('tbody');rows.forEach(([k,v])=>{const tr=document.createElement('tr'),th=document.createElement('th'),td=document.createElement('td');th.textContent=k;td.textContent=String(v);tr.append(th,td);body.append(tr)});table.append(body);section.append(table);root.append(section)})}
async function loadSavedScan(){
 const source=selectedSource(),target=source?'sourceScanResult':'scanResult';
 try{
  let snapshot,profile_summary=null;
  if(source){
   snapshot=await api('/api/sources/'+encodeURIComponent(source.source_id)+'/knowledge');
   profile_summary=snapshot.profile_summary||null;
  }else{
   snapshot=await api('/api/database/knowledge');
   try{profile_summary=(await api('/api/database/profile')).profile_summary}catch{}
  }
  const catalog=snapshot.catalog||{},counts={};
  Object.entries(catalog).forEach(([key,value])=>counts[key]=Array.isArray(value)?value.length:0);
  renderScanResult({source:snapshot.source,catalog_summary:snapshot.catalog_summary||{},catalog_counts:counts,coverage:snapshot.coverage||{unavailable_count:(snapshot.unavailable||[]).length,limitations:[]},profile_summary,snapshot_id:snapshot.snapshot_id||'ذخیره‌شده'},target);
  const p=document.createElement('p');p.className='status';
  p.textContent='ساختار و پروفایل ذخیره‌شده همین منبع بارگذاری شد؛ برای استفاده نیازی به اسکن مجدد نیست.';
  $(target).prepend(p);
 }catch(e){
  if(source||!String(e.message).includes('404'))$(target).textContent='بارگذاری ساختار ذخیره‌شده ناموفق بود: '+e.message;
 }
}
async function refreshHealth(){try{const h=await api('/api/health'),models=h.ollama.models||[],selected=h.selected_model||h.recommended_model;$('model').innerHTML='';if(models.length){$('model').add(new Option('مدل را انتخاب کنید',''));models.forEach(m=>{const o=document.createElement('option');o.value=m.name;o.textContent=m.name;$('model').append(o)});if(selected&&models.some(m=>m.name===selected))$('model').value=selected;else $('model').selectedIndex=0}else{$('model').add(new Option('هیچ مدلی در Ollama پیدا نشد',''))}updateState({selectedModel:$('model').value||null});renderEnvironmentStatus(h)}catch(e){$('healthResult').textContent=e.message}}
$('health').onclick=refreshHealth;
let registeredSources=[];
let hasDefaultSource=false;
async function refreshSources(){
 try{
  const [result,saved]=await Promise.all([api('/api/sources'),api('/api/settings')]);
  registeredSources=result.sources||[];
  hasDefaultSource=!!(saved.host&&saved.database&&saved.username);
  const select=$('source_select'),previous=select.value,active=result.active_source?.source_id;
  select.innerHTML='';
  if(hasDefaultSource){
   select.add(new Option(
    'اتصال اصلی (تنظیمات ذخیره‌شونده) — '+saved.host+'/'+saved.database,
    '__default__'
   ));
  }
  if(!registeredSources.length&&!hasDefaultSource)select.add(new Option('منبعی ثبت نشده است',''));
  registeredSources.forEach(source=>{
   const option=new Option(source.display_name+' — '+source.host+'/'+source.database,source.source_id);
   if(source.is_active)option.textContent+=' (فعال)';
   select.add(option);
  });
  const previousExists=previous==='__default__'?hasDefaultSource:registeredSources.some(x=>x.source_id===previous);
  select.value=previousExists?previous:(active|| (hasDefaultSource?'__default__':registeredSources[0]?.source_id||''));
  updateState({activeSource:select.value||null});
  const selected=selectedSource();
  $('activateSource').disabled=!selected;
  $('deleteSource').disabled=!selected;
  $('scanSource').disabled=!selected&&!hasDefaultSource;
  $('rebuildSourceIndex').disabled=!selected&&!hasDefaultSource;
  const reportSelect=$('report_sources');
  const chosen=new Set(Array.from(reportSelect.selectedOptions).map(option=>option.value));
  reportSelect.innerHTML='';
  registeredSources.forEach(source=>{
   const option=new Option(source.display_name+' — '+source.host+'/'+source.database,source.source_id);
   option.selected=chosen.has(source.source_id);
   reportSelect.add(option);
  });
  const available=registeredSources.length+(hasDefaultSource?1:0);
  $('sourcesResult').textContent=
   (hasDefaultSource?'اتصال اصلی آماده استفاده است؛ ':'')+
   registeredSources.length+' منبع ثبت‌شده؛ '+available+' منبع در دسترس؛ منبع فعال: '+
   (selected?.display_name||(hasDefaultSource?'اتصال اصلی':'ندارد'));
 }catch(e){$('sourcesResult').textContent=e.message}
}
function selectedSource(){
 const id=$('source_select').value;
 if(!id||id==='__default__')return null;
 return registeredSources.find(x=>x.source_id===id)||null;
}
$('registerSource').onclick=async()=>{
 try{
  const source={
   display_name:$('source_display_name').value,host:$('source_host').value,
   port:Number($('source_port').value),database:$('source_database').value,
   username:$('source_username').value,password:$('source_password').value,
   driver:$('source_driver').value,encrypt:$('source_encrypt').checked,
   trust_server_certificate:$('source_trust_certificate').checked
  };
  await api('/api/sources',source);
  $('source_password').value='';
  $('sourcesResult').textContent='منبع ثبت شد؛ رمز عبور در مخزن امن سیستم‌عامل ذخیره شد.';
  await refreshSources();
 }catch(e){$('sourcesResult').textContent=e.message}
};
$('refreshSources').onclick=refreshSources;
$('activateSource').onclick=async()=>{
 try{const source=selectedSource();if(!source)throw Error('ابتدا یک منبع انتخاب کنید.');
  await api('/api/sources/'+encodeURIComponent(source.source_id)+'/activate',{});
  await refreshSources();
 }catch(e){$('sourcesResult').textContent=e.message}
};
$('deleteSource').onclick=async()=>{
 try{const source=selectedSource();if(!source)throw Error('ابتدا یک منبع انتخاب کنید.');
  if(!confirm('منبع انتخاب‌شده و رمز آن از مخزن امن حذف شود؟'))return;
  await api('/api/sources/'+encodeURIComponent(source.source_id),null,'DELETE');
  $('sourceScanResult').innerHTML='';await refreshSources();
 }catch(e){$('sourcesResult').textContent=e.message}
};
function appendMultiReportTable(root,data){
 if(!data?.columns?.length)return;
 const table=document.createElement('table'),head=document.createElement('tr');
 data.columns.forEach(column=>{const th=document.createElement('th');th.textContent=column;head.append(th)});
 const thead=document.createElement('thead');thead.append(head);table.append(thead);
 const body=document.createElement('tbody');
 (data.rows||[]).forEach(row=>{
  const tr=document.createElement('tr');
  data.columns.forEach(column=>{const td=document.createElement('td');td.textContent=row[column]===null?'NULL':String(row[column]);tr.append(td)});
  body.append(tr);
 });
 table.append(body);root.append(table);
 const note=document.createElement('p');note.className='muted';
 note.textContent='تعداد ردیف: '+(data.row_count??0)+(data.truncated?'؛ خروجی محدود شده است.':'');
 root.append(note);
}
function appendMultiSourceResult(root,report,requestData,showContract){
 root.innerHTML='';
 const aggregated=report.aggregation?.status==='aggregated';
 const note=document.createElement('p');
 note.textContent='منابع موفق: '+report.successful_source_count+
  '؛ منابع ناموفق: '+report.failed_source_count+
  (aggregated?'؛ گزارش ترکیبی با قرارداد تأییدشده ساخته شد.':'؛ نتایج منابع جداگانه هستند.');
 root.append(note);
 if(aggregated){
  const summary=document.createElement('section');summary.className='scan-section';
  const heading=document.createElement('h3');heading.textContent='نتیجه تجمیع‌شده';summary.append(heading);
  const total=document.createElement('p');
  total.textContent='مجموع '+report.aggregation.measure_label+': '+
   report.aggregation.total+'؛ تعداد گروه‌ها: '+report.aggregation.row_count;
  summary.append(total);
  const tableData={
   columns:[...(report.aggregation.dimensions||[]),report.aggregation.measure_label,'source_count'],
   rows:report.aggregation.rows||[],row_count:report.aggregation.row_count,truncated:false
  };
  appendMultiReportTable(summary,tableData);
  const provenance=document.createElement('details'),summaryTitle=document.createElement('summary');
  summaryTitle.textContent='منشأ و سهم هر منبع';provenance.append(summaryTitle);
  (report.aggregation.source_summaries||[]).forEach(item=>{
   const p=document.createElement('p');
   p.textContent=(item.display_name||item.source_id)+': '+item.total+
    '؛ ردیف‌های تجمیعی: '+item.row_count+'؛ snapshot: '+(item.snapshot_id??'—');
   provenance.append(p);
   if(item.sql){const pre=document.createElement('pre');pre.textContent=item.sql;provenance.append(pre)}
  });
  (report.aggregation.rows||[]).forEach(row=>{
   if(!row.source_contributions?.length)return;
   const details=document.createElement('details'),title=document.createElement('summary');
   title.textContent='سهم منابع برای '+(report.aggregation.dimensions||[])
    .map(key=>key+': '+row[key]).join('، ');
   details.append(title);
   row.source_contributions.forEach(item=>{
    const p=document.createElement('p');p.textContent=item.source_id+': '+item.value;details.append(p);
   });
   provenance.append(details);
  });
  summary.append(provenance);root.append(summary);
 }else{
  (report.results||[]).forEach(item=>{
   const section=document.createElement('section');section.className='scan-section';
   const heading=document.createElement('h3');heading.textContent=item.display_name||item.source_id;section.append(heading);
   const status=document.createElement('p');status.textContent='وضعیت: '+item.status+(item.error?'؛ '+item.error:'');section.append(status);
   if(item.result?.answer){const answer=document.createElement('p');answer.style.whiteSpace='pre-wrap';answer.textContent=item.result.answer;section.append(answer)}
   if(item.result?.sql){const details=document.createElement('details'),summary=document.createElement('summary'),sql=document.createElement('pre');summary.textContent='SQL اجراشده';sql.textContent=item.result.sql;details.append(summary,sql);section.append(details)}
   appendMultiReportTable(section,item.result?.data);
   root.append(section);
  });
 }
 const limitation=document.createElement('p');limitation.className='muted';
 limitation.textContent=report.aggregation?.reason||'نتایج هر منبع جداگانه ارائه شده‌اند.';
 root.append(limitation);
 if(showContract&&!aggregated){
  const successful=(report.results||[]).filter(item=>item.status==='success');
  const hasAllResults=successful.length===requestData.source_ids.length;
  const missingSum=successful.filter(item=>
   !(item.result?.aggregation_candidates?.sum_aliases||[]).length
  );
  if(hasAllResults&&missingSum.length){
   const explanation=document.createElement('p');explanation.className='muted';
   explanation.textContent='برای تجمیع امن، هر منبع باید در SQL خود یک خروجی مستقیم SUM داشته باشد. برای منابع زیر چنین alias معتبری در AST کوئری پیدا نشد: '+
    missingSum.map(item=>item.display_name||item.source_id).join('، ')+
    '. نتیجه‌ها مستقل باقی مانده‌اند؛ پرسش باید به شکل گزارش SUM در SQL اجرا شود.';
   root.append(explanation);
  }
  appendMultiSourceAggregationForm(root,report,requestData);
 }
}
function appendMultiSourceAggregationForm(root,report,requestData){
 const successful=(report.results||[]).filter(item=>
  item.status==='success'&&item.result?.sql&&item.result?.data?.truncated===false&&
  (item.result?.aggregation_candidates?.sum_aliases||[]).length>0
 );
 if(successful.length!==requestData.source_ids.length)return;
 const section=document.createElement('section');section.className='scan-section';
 const heading=document.createElement('h3');heading.textContent='ساخت گزارش ترکیبی با تأیید معنایی';section.append(heading);
 const help=document.createElement('p');help.className='muted';
 help.textContent='برای هر منبع، ستون خروجی SUM و ستون بُعد را انتخاب کنید. واحد، ارز، مقیاس و دانه‌بندی باید واقعاً یکسان باشند. تجمیع فقط پس از تأیید غیرهم‌پوشانی داده‌ها انجام می‌شود.';
 section.append(help);
 function addField(parent,labelText,type,placeholder){
  const wrap=document.createElement('div'),label=document.createElement('label');
  label.textContent=labelText;
  const input=document.createElement('input');input.type=type||'text';input.placeholder=placeholder||'';
  wrap.append(label,input);parent.append(wrap);return input;
 }
 const shared=document.createElement('div');shared.className='grid';section.append(shared);
 const measureLabel=addField(shared,'نام معیار مشترک','text','مثلاً مبلغ خالص');
 const unit=addField(shared,'واحد اندازه‌گیری','text','مثلاً currency_amount');
 const currency=addField(shared,'واحد پول','text','مثلاً USD یا not_applicable');
 const scale=addField(shared,'مقیاس','text','مثلاً 1 یا 1000');
 const timeGrain=addField(shared,'دانه‌بندی زمانی','text','مثلاً month یا not_applicable');
 const measureGrain=addField(shared,'سطح دانه‌بندی معیار','text','مثلاً invoice_line');
 const dimension=addField(shared,'نام بُعد مشترک (اختیاری)','text','مثلاً month؛ خالی = جمع کل');
 const sourceControls=[];
 successful.forEach(item=>{
  const card=document.createElement('div');card.className='scan-section';
  const title=document.createElement('h4');title.textContent=item.display_name||item.source_id;card.append(title);
  const controls=document.createElement('div');controls.className='grid';card.append(controls);
  const measureWrap=document.createElement('div'),measureText=document.createElement('label');
  measureText.textContent='ستون معیار (باید در SQL با SUM محاسبه شده باشد)';
  const measureSelect=document.createElement('select');
  measureSelect.add(new Option('انتخاب خروجی SUM',''));
  (item.result.aggregation_candidates.sum_aliases||[]).forEach(column=>
   measureSelect.add(new Option(column,column))
  );
  measureWrap.append(measureText,measureSelect);controls.append(measureWrap);
  const dimensionWrap=document.createElement('div'),dimensionText=document.createElement('label');
  dimensionText.textContent='ستون بُعد متناظر';
  const dimensionSelect=document.createElement('select');
  dimensionSelect.add(new Option('بدون بُعد',''));
  (item.result.aggregation_candidates.dimension_aliases||[]).forEach(column=>
   dimensionSelect.add(new Option(column,column))
  );
  dimensionWrap.append(dimensionText,dimensionSelect);controls.append(dimensionWrap);
  const confirmation=addField(card,'تأیید معنای معیار و بُعد در این منبع','text','تعریف واقعی این منبع را تأیید می‌کنم');
  sourceControls.push({item,measureSelect,dimensionSelect,confirmation});
  section.append(card);
 });
 const disjointLabel=document.createElement('label');
 const disjoint=document.createElement('input');disjoint.type='checkbox';
 disjointLabel.append(disjoint,document.createTextNode(' تأیید می‌کنم داده‌های منابع انتخاب‌شده هم‌پوشانی ندارند و یک رکورد در چند منبع تکرار نشده است.'));
 section.append(disjointLabel);
 const disjointNote=addField(section,'مبنای تأیید عدم هم‌پوشانی منابع','text','توضیح دهید چرا دامنه داده منابع مستقل است');
 const submit=document.createElement('button');submit.textContent='اعتبارسنجی و اجرای گزارش ترکیبی';
 submit.onclick=async()=>{
  try{
   if(!measureLabel.value.trim()||!unit.value.trim()||!currency.value.trim()||
      !scale.value.trim()||!timeGrain.value.trim()||!measureGrain.value.trim()){
    throw Error('تمام مشخصات معیار مشترک باید تکمیل شوند.');
   }
   if(dimension.value.trim()&&sourceControls.some(x=>!x.dimensionSelect.value)){
    throw Error('برای بُعد مشترک باید ستون متناظر هر منبع انتخاب شود.');
   }
   const mappings=sourceControls.map(({item,measureSelect,dimensionSelect,confirmation})=>({
    source_id:item.source_id,measure_column:measureSelect.value,
    dimension_columns:dimension.value.trim()?{[dimension.value.trim()]:dimensionSelect.value}:{},
    unit:unit.value.trim(),currency:currency.value.trim(),scale:scale.value.trim(),
    time_grain:timeGrain.value.trim(),measure_grain:measureGrain.value.trim(),
    confirmation_note:confirmation.value.trim()
   }));
   if(mappings.some(x=>x.confirmation_note.length<5)){
    throw Error('برای هر منبع، تأیید معنای معیار را توضیح دهید.');
   }
   if(disjoint.checked&&disjointNote.value.trim().length<10){
    throw Error('برای تأیید عدم هم‌پوشانی، توضیح کافی وارد کنید.');
   }
   submit.disabled=true;submit.textContent='در حال اعتبارسنجی و اجرای دوباره پرسش...';
   const aggregateReport=await api('/api/reports/multi-source',{
    ...requestData,
    aggregation_contract:{
     measure_label:measureLabel.value.trim(),source_mappings:mappings,
     disjoint_sources_confirmed:disjoint.checked,disjointness_note:disjointNote.value.trim()
    }
   });
   appendMultiSourceResult(root,aggregateReport,requestData,aggregateReport.aggregation?.status!=='aggregated');
  }catch(error){
   const message=document.createElement('p');message.textContent=error.message;message.className='muted';section.append(message);
  }finally{
   submit.disabled=false;submit.textContent='اعتبارسنجی و اجرای گزارش ترکیبی';
  }
 };
 section.append(submit);root.append(section);
}
$('multiSourceReport').onclick=async()=>{
 const sourceIds=Array.from($('report_sources').selectedOptions).map(option=>option.value);
 if(sourceIds.length<2){$('multiReportResult').textContent='حداقل دو منبع را انتخاب کنید.';return}
 try{
  const requestData={source_ids:sourceIds,model:$('model').value,question:$('question').value};
  $('multiReportResult').textContent='در حال اجرای مستقل پرسش روی منابع انتخاب‌شده...';
  const report=await api('/api/reports/multi-source',requestData);
  appendMultiSourceResult($('multiReportResult'),report,requestData,true);
 }catch(e){$('multiReportResult').textContent=e.message}
};
$('scanSource').onclick=async()=>{
 try{
  const source=selectedSource();
  if(source){
   await runScanJob('/api/sources/'+encodeURIComponent(source.source_id)+'/scan-jobs','sourceScanResult',{});
  }else if(hasDefaultSource){
   await runScanJob('/api/database/scan-jobs','scanResult',credentials());
  }else throw Error('ابتدا تنظیمات اتصال اصلی را ذخیره کنید یا یک منبع ثبت کنید.');
 }catch(e){$('sourcesResult').textContent=e.message}
};
$('rebuildSourceIndex').onclick=async()=>{
 try{
  const source=selectedSource();
  if(!confirm('ایندکس منبع انتخاب‌شده با اسکن کامل و استنتاج مجدد جایگزین شود؟'))return;
  if(source){
   await runScanJob('/api/sources/'+encodeURIComponent(source.source_id)+'/scan-jobs?force_rebuild=true','sourceScanResult',{});
  }else if(hasDefaultSource){
   await runScanJob('/api/database/scan-jobs','scanResult',{...credentials(),force_rebuild:true});
  }else throw Error('ابتدا تنظیمات اتصال اصلی را ذخیره کنید یا یک منبع ثبت کنید.');
 }catch(e){$('sourcesResult').textContent=e.message}
};
$('loadSettings').onclick=async()=>{await loadSettings();await refreshSources()};
$('saveSettings').onclick=async()=>{try{const r=await api('/api/settings',settingsPayload(),'PUT');$('password').value='';$('settingsResult').textContent=r.saved?'تنظیمات ذخیره شد؛ رمز عبور فقط در مخزن امن سیستم‌عامل نگهداری می‌شود.':'';await refreshSources()}catch(e){$('settingsResult').textContent=e.message}};
$('deleteSettings').onclick=async()=>{if(!confirm('تمام تنظیمات ذخیره‌شده و رمز عبور حذف شود؟'))return;try{await api('/api/settings',null,'DELETE');$('password').value='';$('settingsResult').textContent='تنظیمات حذف شد.';await refreshSources()}catch(e){$('settingsResult').textContent=e.message}};
$('scan').onclick=async()=>{try{await runScanJob('/api/database/scan-jobs','scanResult',credentials())}catch(e){}};
$('rebuildIndex').onclick=async()=>{if(!confirm('ایندکس فعلی با اسکن کامل و استنتاج مجدد جایگزین شود؟'))return;try{await runScanJob('/api/database/scan-jobs','scanResult',{...credentials(),force_rebuild:true})}catch(e){}};
$('ask').onclick=async()=>{try{
 $('answer').textContent='در حال تهیه گزارش...';$('chart').innerHTML='';$('data').innerHTML='';
 const source=selectedSource();
 const r=source
  ?await api('/api/sources/'+encodeURIComponent(source.source_id)+'/ask',{model:$('model').value,question:$('question').value})
  :await api('/api/assistant/ask',{...credentials(),model:$('model').value,question:$('question').value});
 $('answer').textContent=r.answer||'';
 if(r.sql){const pre=document.createElement('pre');pre.textContent=r.sql;$('answer').append(pre)}
 showTable(r.data);drawChart(r.chart,r.data?.rows)
 }catch(e){$('answer').textContent=e.message}};
function semanticSourceIdentity(){const source=selectedSource();return source?{host:source.host,port:source.port,database:source.database}:{host:credentials().host,port:credentials().port,database:credentials().database}}
$('saveSemanticCorrection').onclick=async()=>{try{const identity=semanticSourceIdentity();const r=await api('/api/database/semantic-memory',{...identity,object_type:$('semantic_object_type').value,object_key:$('semantic_object_key').value,confirmed_role:$('semantic_confirmed_role').value,note:$('semantic_note').value});$('semanticMemoryResult').textContent='اصلاح ذخیره شد؛ تعداد اصلاحات فعال: '+r.corrections.length;$('loadSemanticCorrections').click()}catch(e){$('semanticMemoryResult').textContent=e.message}};
$('loadSemanticCorrections').onclick=async()=>{try{const identity=semanticSourceIdentity(),q=new URLSearchParams({host:identity.host,port:String(identity.port),database:identity.database});const r=await api('/api/database/semantic-memory?'+q.toString());const lines=r.corrections.map(x=>x.object_type+' | '+x.object_key+' → '+x.confirmed_role+(x.note?' ('+x.note+')':''));$('semanticMemoryResult').textContent=lines.length?lines.join('\n'):'اصلاح ذخیره‌شده‌ای برای این دیتابیس وجود ندارد.'}catch(e){$('semanticMemoryResult').textContent=e.message}};
$('saveBusinessFormula').onclick=async()=>{try{const identity=semanticSourceIdentity();const r=await api('/api/database/business-formulas',{...identity,schema_name:$('formula_schema').value,table_name:$('formula_table').value,formula_name:$('formula_name').value,expression:$('formula_expression').value,note:$('formula_note').value});$('businessFormulaResult').textContent='فرمول با نسخه '+r.formula.version+' ثبت شد و فقط برای همین جدول و ساختار دیتابیس معتبر است.';$('loadBusinessFormulas').click()}catch(e){$('businessFormulaResult').textContent=e.message}};
$('loadBusinessFormulas').onclick=async()=>{try{const identity=semanticSourceIdentity(),q=new URLSearchParams({host:identity.host,port:String(identity.port),database:identity.database});const r=await api('/api/database/business-formulas?'+q.toString());const lines=r.formulas.map(x=>x.schema_name+'.'+x.table_name+' | '+x.formula_name+' = '+x.expression+' | v'+x.version);$('businessFormulaResult').textContent=lines.length?lines.join('\n'):'فرمول تأییدشده‌ای برای ساختار فعلی وجود ندارد.'}catch(e){$('businessFormulaResult').textContent=e.message}};
$('loadBusinessRuleCandidates').onclick=async()=>{const out=$('businessRuleCandidateResult');out.textContent='در حال دریافت فرضیه‌ها...';try{const identity=semanticSourceIdentity(),q=new URLSearchParams({host:identity.host,port:String(identity.port),database:identity.database});const r=await api('/api/database/business-rules/candidates?'+q.toString());out.replaceChildren();if(!r.candidates.length){out.textContent='فرضیه تأییدنشده یا قاعده تأییدشده‌ای برای ساختار فعلی وجود ندارد.';return}for(const item of r.candidates){const card=document.createElement('div'),title=document.createElement('strong'),pre=document.createElement('pre'),meta=document.createElement('p');card.className='scan-section';title.textContent=item.candidate_name+' | '+item.schema_name+'.'+item.table_name+' | نسخه '+item.version+' | '+item.status;pre.textContent=JSON.stringify({definition:item.definition,evidence:item.evidence},null,2);meta.textContent='وضعیت: '+item.status+' — این قاعده به‌تنهایی قابل اجرا نیست.';card.append(title,meta,pre);if(item.status==='candidate'){const approve=document.createElement('button');approve.textContent='تأیید قاعده';approve.onclick=async()=>{try{await api('/api/database/business-rules/candidates/'+item.id+'/approve',{...identity,approved_by:'user'});meta.textContent='قاعده تأیید شد؛ وضعیت اجرا همچنان نیازمند اعتبارسنجی SQL است.';approve.disabled=true;await $('loadBusinessRuleCandidates').click()}catch(e){meta.textContent=e.message}};card.append(approve)}out.append(card)}}catch(e){out.textContent=e.message}};
$('source_select').addEventListener('change',()=>{const source=selectedSource();$('activateSource').disabled=!source;$('deleteSource').disabled=!source;$('scanSource').disabled=!source&&!hasDefaultSource;$('rebuildSourceIndex').disabled=!source&&!hasDefaultSource;$('loadSemanticCorrections').click();$('loadBusinessFormulas').click();$('loadBusinessRuleCandidates').click();loadSavedScan()});
async function initialize(){await loadSettings();await refreshHealth();await refreshSources();await loadSavedScan();resumeActiveScanJob()}
$('model').addEventListener('change',async()=>{if(!$('model').value)return;try{await api('/api/settings',settingsPayload(),'PUT');$('settingsResult').textContent='مدل انتخاب‌شده ذخیره شد.'}catch(e){$('settingsResult').textContent=e.message}});
$('connectService').onclick=initialize;
$('api_token').addEventListener('change',initialize);
initialize();
