'use strict';
const el=id=>document.getElementById(id);
const plans={trend_break_psar:'كسر خط الاتجاه + Parabolic SAR',qmoving:'Qmax متحرك',real_breakout:'الكسر الحقيقي',sum_reasons:'جمع الأسباب'};
const endpoint='/api/v1/strategy';
let state, busy=false, at, wall;
function report(text,error=false){
  el('message').textContent=text;
  el('message').classList.toggle('error',error);
}
function clock(){
  if(!state)return;
  const age=Math.max(0,performance.now()-at,Date.now()-wall);
  const seconds=Math.max(0,Math.floor((state.expiresAt-state.serverMs-age)/1000));
  const continuous=state.expiresAt===-1;
  const active=!state.paused && (continuous || seconds>0);
  el('state').classList.toggle('live',active);
  el('status').textContent=active?'الإشارات متاحة':'الإشارات متوقفة';
  el('clock').textContent=active&&continuous?'مستمر حتى الإيقاف':active?'الوقت المتبقي  '+[Math.floor(seconds/3600),Math.floor(seconds/60)%60,seconds%60].map(x=>String(x).padStart(2,'0')).join(':'):
    state.expiresAt?'انتهت المدة أو توقف التفعيل':'بانتظار التفعيل من لوحة التحكم';
}
async function refresh(body=null){
  if(busy)return;
  busy=true;
  const ctl=new AbortController(),timer=setTimeout(()=>ctl.abort(),body?15000:65000);
  const options={signal:ctl.signal,credentials:'omit',redirect:'error',cache:'no-store'};
  if(body){
    options.method='POST';
    options.headers={'Content-Type':'application/json',Authorization:'Bearer '+el('key').value.trim()};
    options.body=JSON.stringify(body);
  }
  el('key').value='';
  el('sync').disabled=el('fields').disabled=true;
  report(body?'جارٍ الحفظ…':'جارٍ التحديث…');
  try{
    const response=await fetch(endpoint,options);
    if(response.status===401){report('مفتاح الإدارة غير صحيح. لم تتغيّر الإعدادات.',true);return}
    if(response.status===409){report('تغيّر الاختيار من جهاز آخر. حدّث الحالة قبل الحفظ.',true);state=null;return}
    if(!response.ok)throw Error();
    const data=await response.json();
    if(data.ok!==true || data.schema!==1 || !Object.hasOwn(plans,data.plan) || data.cloudExecution!==false)throw Error();
    at=performance.now();wall=Date.now();state=data;
    el('current').textContent=plans[data.plan];
    el('rev').textContent='MX16 · '+data.revision.slice(0,7);
    el('control').elements.plan.value=data.plan;
    clock();
    report(!data.configured?'يلزم إعداد مفتاح الإدارة في Render.':body?(body.paused?'أُرسِل الإيقاف. يتحقق الهاتف عند المزامنة التالية.':'تم الحفظ. راجع الاستراتيجية على الهاتف.'):'',!data.configured);
  }catch{
    state=null;
    report('تعذّر التحقق من الخادم. حدّث الحالة قبل إعادة المحاولة.',true);
  }finally{
    if(!state){
      el('state').classList.remove('live');el('status').textContent='الحالة غير مؤكدة';
      el('current').textContent='—';el('clock').textContent='حدّث الحالة';el('rev').textContent='—';
    }
    clearTimeout(timer);el('sync').disabled=false;el('fields').disabled=!state?.configured;busy=false;
  }
}
el('sync').onclick=()=>refresh();
el('control').onsubmit=event=>{
  event.preventDefault();
  if(!state||busy||!event.submitter)return;
  const paused=event.submitter.id==='stop';
  refresh({revision:state.revision,plan:paused?state.plan:el('control').elements.plan.value,paused,hours:Number(el('hours').value)});
};
el('key').onkeydown=e=>{if(e.key==='Enter')e.preventDefault()};
window.addEventListener('pagehide',()=>{el('key').value=''});
setInterval(clock,1000);
refresh();
