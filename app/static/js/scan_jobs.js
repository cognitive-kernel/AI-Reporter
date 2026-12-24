// Scan job lifecycle, progress rendering and scan result summaries.
import { $, api } from './api.js';
import { updateState } from './state.js';

async function runScanJob(startPath,targetId,body,resumeJobId=null){
 const root=$(targetId);root.replaceChildren();
 const details=document.createElement('details');details.className='scan-live';details.open=true;
 const summary=document.createElement('summary');summary.textContent='پیشرفت زنده اسکن (برای مخفی‌کردن یا نمایش کلیک کنید)';
 const status=document.createElement('p');status.className='status';status.textContent='در حال آماده‌سازی...';
 const progress=document.createElement('progress');progress.max=100;progress.value=0;
 const output=document.createElement('pre');output.textContent='در انتظار شروع...';
 let jobId=null;const cancel=document.createElement('button');cancel.className='secondary';cancel.textContent='لغو اسکن';cancel.disabled=true;
 cancel.onclick=async()=>{if(!jobId)return;cancel.disabled=true;try{await api('/api/scan-jobs/'+encodeURIComponent(jobId)+'/cancel',{});status.textContent='درخواست لغو ثبت شد...'}catch(e){status.textContent=e.message;cancel.disabled=false}};
 details.append(summary,status,progress,cancel,output);root.append(details);
 let lastState=null;
 try{
  const started=resumeJobId?{job_id:resumeJobId,status:'running'}:await api(startPath,body);jobId=started.job_id;try{localStorage.setItem('ai-reporter-active-scan-job',JSON.stringify({jobId,targetId}))}catch{}cancel.disabled=false;updateState({scanJob:jobId,scanProgress:{status:started.status,percent:0}});
  let state;
  while(true){
   await new Promise(resolve=>setTimeout(resolve,900));
   state=await api('/api/scan-jobs/'+encodeURIComponent(started.job_id));lastState=state;
   const checked=state.checked_tables||[],remaining=state.remaining_tables||[];
   const total=Number(state.total_tables)||0,done=Number(state.checked_table_count)||checked.length;
   const pct=total?Math.min(100,Math.round(done*100/total)):0;
   progress.value=pct;updateState({scanProgress:{status:state.status,stage:state.stage,percent:pct}});
   const stages={queued:'در صف اجرا',resuming:'ادامه از آخرین نقطه ذخیره‌شده',starting:'شروع اسکن',catalog_inspection:'بررسی ساختار دیتابیس',constraint_validation:'بررسی قیود',data_profiling:'نمونه‌برداری و پروفایل داده‌ها',module_live_validation:'اعتبارسنجی Viewها',semantic_map_and_concept_inference:'ساخت نقشه شواهد معنایی',concept_inference:'استنتاج هدفمند مفاهیم',independent_hypothesis_validation:'آزمایش مستقل فرضیه‌ها',snapshot_persistence:'ذخیره نتیجه اسکن',business_rule_discovery:'کشف قواعد داده',profile_cache_persistence:'ذخیره پروفایل',semantic_map_cache_persistence:'ذخیره نقشه معنایی',local_index_reused:'استفاده از ایندکس محلی',completed:'اسکن تکمیل شد',failed:'اسکن ناموفق'};
   status.textContent=(stages[state.stage]||state.stage||'در حال اجرا')+(state.current_table?' | شیء در حال بررسی: '+state.current_table:'')+' | بررسی‌شده: '+done.toLocaleString('fa-IR')+' | باقی‌مانده: '+remaining.length.toLocaleString('fa-IR')+' | پیشرفت پروفایل: '+pct.toLocaleString('fa-IR')+'٪';
   const checkedText=checked.slice(-150).map((name,index)=>(Math.max(1,checked.length-149)+index)+'. ✓ '+name).join('\n');
   const remainingText=remaining.slice(0,150).map((name,index)=>(done+index+1)+'. ○ '+name).join('\n');
   const inference=state.total_batches?('\n\nبسته‌های پردازش‌شده: '+(state.completed_batches||0)+' از '+state.total_batches+' بسته | جدول‌های پردازش‌شده: '+(state.completed_tables||0)+' از '+(state.total_tables||0)+' | فرضیه‌ها: '+(state.hypothesis_count||0)):'';
   const events=(state.events||[]).slice(-100).map((item,index)=>(index+1)+'. ['+(item.stage||'اسکن')+'] '+item.message).join('\n');
   const eventLog=events?'\n\nگزارش زنده مراحل استنتاج و اعتبارسنجی:\n'+events:'';
   output.textContent='اشیای پروفایل‌شده ('+checked.length+'):\n'+(checkedText||'هنوز جدولی بررسی نشده است.')+'\n\nاشیای باقی‌مانده برای پروفایل ('+remaining.length+'):\n'+(remainingText||'پروفایل همه اشیای شناسایی‌شده تکمیل شده است.')+inference+eventLog;
   if(state.status==='succeeded'||state.status==='completed'){
    updateState({scanJob:null,scanProgress:null});try{localStorage.removeItem('ai-reporter-active-scan-job')}catch{}root.replaceChildren();renderScanResult(state.result,targetId);
    if(targetId==='scanResult')$('loadBusinessRuleCandidates').click();
    return state.result;
   }
   if(state.status==='failed')throw Error(state.error||'اسکن ناموفق بود.');
    if(state.status==='cancelled')throw Error(state.error||'اسکن لغو شد.');
  }
 }catch(e){updateState({scanJob:null,scanProgress:null});if(!jobId||lastState?.status==='failed'||lastState?.status==='cancelled'||String(e.message||'').includes('HTTP 404')){try{localStorage.removeItem('ai-reporter-active-scan-job')}catch{}}root.replaceChildren();const message=document.createElement('p');message.textContent='خطا در اسکن: '+e.message;root.append(message);if(!resumeJobId&&lastState?.status==='failed'){const retry=document.createElement('button');retry.textContent='تلاش دوباره';retry.onclick=()=>runScanJob(startPath,targetId,body).catch(()=>{});root.append(retry)}throw e}
}
function renderScanResult(r,targetId='scanResult'){
const root=$(targetId);root.innerHTML='';if(r.index_reused){const cached=document.createElement('p');cached.className='status';cached.textContent='ایندکس محلی ذخیره‌شده استفاده شد؛ اتصال به SQL Server و استنتاج مجدد اجرا نشد. نسل ایندکس: '+(r.index_generation||1);root.append(cached)}const wrap=document.createElement('div');wrap.className='scan-summary';
const summary=r.catalog_summary||{};const types=summary.object_type_counts||{};const typeCount=(...codes)=>codes.reduce((total,code)=>total+Number(types[code]?.count||0),0);const overview=document.createElement('div');overview.className='scan-section';
const heading=document.createElement('h3');heading.textContent='خلاصه ساختار دیتابیس';overview.append(heading);
const metrics=[['کل آبجکت‌ها',summary.object_count||r.catalog_counts?.objects||0],['جدول‌های کاربری',summary.user_table_count||r.catalog_counts?.table_details||0],['Viewها',Number(summary.view_count)||typeCount('V')],['رویه‌ها',Number(summary.procedure_count)||typeCount('P','PC','X')],['توابع',Number(summary.function_count)||typeCount('FN','IF','TF','FS','FT')],['Triggerها',Number(summary.trigger_count)||typeCount('TR','TA')],['Schemaها',r.catalog_counts?.schemas??0],['روابط کلید خارجی',r.catalog_counts?.foreign_keys??0]];
const table=document.createElement('table'),body=document.createElement('tbody');metrics.forEach(([label,value])=>{const tr=document.createElement('tr'),a=document.createElement('th'),b=document.createElement('td');a.textContent=label;b.textContent=Number(value).toLocaleString('fa-IR');tr.append(a,b);body.append(tr)});table.append(body);overview.append(table);wrap.append(overview);
if(r.profile_summary){const p=r.profile_summary,sectionProfile=document.createElement('div');sectionProfile.className='scan-section';const ph=document.createElement('h3');ph.textContent='پروفایل و شناخت معنایی';sectionProfile.append(ph);const pt=document.createElement('table'),pb=document.createElement('tbody');const inferenceLabels={completed:'تکمیل شد',partial:'نیمه‌کاره',failed:'ناموفق',deferred:'هنگام پرسش اجرا می‌شود',unavailable:'Ollama در دسترس نیست',not_run:'اجرا نشده'};const validationLabels={completed:'تکمیل شد',partial:'نیمه‌کاره',failed:'ناموفق',deferred:'هنگام پرسش اجرا می‌شود',not_required:'نیازی نبود',not_run:'اجرا نشده'};const truncationLabels={table_scan_limit_or_time_budget:'محدودیت زمان یا تعداد جدول',per_table_column_limit:'محدودیت تعداد ستون در جدول',relationship_sample_limit:'محدودیت نمونه‌برداری روابط',deep_profile_limit_or_failure:'محدودیت یا خطای پروفایل عمیق'};[['جدول‌های نمایه‌شده',p.indexed_table_count],['جدول‌های پروفایل‌شده',p.profiled_table_count],['خطاهای پروفایل',p.failed_table_count],['جدول‌های پردازش‌شده',p.processed_table_count],['جدول‌های دارای محدودیت ستون',p.column_truncated_table_count],['نقشه معنایی',p.semantic_map_version],['فرضیه‌های مفهومی',p.business_concept_hypothesis_count],['وضعیت استنتاج مفاهیم',inferenceLabels[p.business_concept_inference_status]??p.business_concept_inference_status],['جدول‌های بررسی‌شده برای استنتاج',p.business_concept_candidate_table_count],['دسته‌های استنتاج موفق',p.business_concept_successful_batch_count],['وضعیت اعتبارسنجی مستقل',validationLabels[p.business_concept_validation_status]??p.business_concept_validation_status],['فرضیه‌های آزموده‌شده',p.business_concept_validation_candidate_count],['فرضیه‌های ساختاری',p.structural_hypothesis_count],['فرضیه‌های شکل داده',p.data_shape_hypothesis_count],['فرضیه‌های قواعد تجاری',p.business_rule_candidate_count],['بودجه زمانی تمام شد',p.budget_exhausted?'بله':'خیر'],['پروفایل ناقص',p.truncated?'بله':'خیر'],['دلایل ناقص بودن پروفایل',(p.truncation_reasons||[]).map(x=>truncationLabels[x]??x).join('، ')||'—']].forEach(([label,value])=>{const tr=document.createElement('tr'),a=document.createElement('th'),b=document.createElement('td');a.textContent=label;b.textContent=value??'—';tr.append(a,b);pb.append(tr)});pt.append(pb);sectionProfile.append(pt);wrap.append(sectionProfile)}
const section=document.createElement('div');section.className='scan-section';const h=document.createElement('h3');h.textContent='تعداد آبجکت‌ها به تفکیک نوع';section.append(h);const typeTable=document.createElement('table'),thead=document.createElement('thead'),hr=document.createElement('tr');['کد نوع','شرح نوع','تعداد'].forEach(v=>{const th=document.createElement('th');th.textContent=v;hr.append(th)});thead.append(hr);typeTable.append(thead);const tb=document.createElement('tbody');Object.entries(types).sort((a,b)=>b[1].count-a[1].count).forEach(([code,item])=>{const tr=document.createElement('tr');[code,item.type_desc,Number(item.count).toLocaleString('fa-IR')].forEach(v=>{const td=document.createElement('td');td.textContent=v;tr.append(td)});tb.append(tr)});typeTable.append(tb);section.append(typeTable);wrap.append(section);
const areas=document.createElement('div');areas.className='scan-section';const ah=document.createElement('h3');ah.textContent='جزئیات اطلاعات اسکن‌شده';areas.append(ah);const at=document.createElement('table'),ab=document.createElement('tbody');Object.entries(r.catalog_counts||{}).forEach(([name,count])=>{const tr=document.createElement('tr'),a=document.createElement('td'),b=document.createElement('td');a.textContent=name;b.textContent=Number(count).toLocaleString('fa-IR');tr.append(a,b);ab.append(tr)});at.append(ab);areas.append(at);wrap.append(areas);
const coverage=document.createElement('p');coverage.className='muted';coverage.textContent='بخش‌های ناموفق: '+(r.coverage?.unavailable_count??0)+' | شناسه نسخه اسکن: '+r.snapshot_id;wrap.append(coverage);
if(r.coverage?.limitations?.length){const list=document.createElement('ul');r.coverage.limitations.forEach(item=>{const li=document.createElement('li');if(typeof item==='string'){li.textContent=item}else if(item&&typeof item==='object'){const detail=item.detail||item.message||item.description||item.code||'محدودیت نامشخص';const areas=Array.isArray(item.areas)&&item.areas.length?' | '+item.areas.join('، '):'';const count=Number.isFinite(item.count)?' | تعداد: '+item.count:'';li.textContent=(item.code?'['+item.code+'] ':'')+detail+areas+count}else{li.textContent=String(item??'')}list.append(li)});wrap.append(list)}root.append(wrap)}

let resumeAttempted=false,resumeAttempts=0;
function resumeActiveScanJob(){
 if(resumeAttempted)return;
 resumeAttempted=true;
 try{
  const saved=JSON.parse(localStorage.getItem('ai-reporter-active-scan-job')||'null');
  if(saved?.jobId&&saved?.targetId&&$(saved.targetId)){
   runScanJob('',saved.targetId,{},saved.jobId).catch(()=>{
    let stillSaved=false;try{stillSaved=!!localStorage.getItem('ai-reporter-active-scan-job')}catch{}
    if(stillSaved&&resumeAttempts<10){resumeAttempted=false;resumeAttempts++;setTimeout(resumeActiveScanJob,3000)}
   });
  }
 }catch{}
}

export { runScanJob, renderScanResult, resumeActiveScanJob };
