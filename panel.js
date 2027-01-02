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
  const old=age>45000;
  el('checked').textContent=old?'حالة قديمة · حدّث الصفحة للتأكد':'آخر تحقق منذ '+Math.floor(age/1000)+' ث · التحليل على الهاتف';
  if(old){
    el('state').classList.remove('live');
    el('status').textContent='الحالة غير مؤكدة';
    el('clock').textContent='بانتظار المزامنة';
    return;
  }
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
    at=performance.now();wall=Date.now();state=data;dirty=false;
    el('current').textContent=plans[data.plan];
    el('rev').textContent='DO701 · '+data.revision.slice(0,7);
    el('control').elements.plan.value=data.plan;
    clock();
    report(!data.configured?'يلزم إعداد مفتاح الإدارة في Render.':body?(body.paused?'حُفظ الإيقاف. يتلقاه الهاتف عبر البث أو عند المزامنة التالية.':'تم الحفظ. راجع الاستراتيجية على الهاتف.'):'',!data.configured);
  }catch{
    state=null;
    report('تعذّر التحقق من الخادم. حدّث الحالة قبل إعادة المحاولة.',true);
  }finally{
    if(!state){
      el('checked').textContent='تعذر تحديث الحالة';el('state').classList.remove('live');el('status').textContent='الحالة غير مؤكدة';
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
// Refresh only when visible. Never discard an unsaved form or a typed key.
let dirty=false;
el('control').addEventListener('input',()=>{dirty=true});
async function checkState(){
  if(document.hidden||busy||dirty||el('key').value||!state)return;
  if(performance.now()-at>=30000||Date.now()-wall>=30000)await refresh();
}
document.addEventListener('visibilitychange',checkState);
setInterval(()=>{clock();checkState()},1000);
refresh();

const accountActions=Object.freeze({
  card_required:"يطلب المزوّد التحقق من البطاقة من صفحة Credits في حسابك.",
  email_unverified:"أكّد بريدك الإلكتروني لدى المزوّد.",
  org_under_review:"الحساب قيد المراجعة. راجع إشعار المزوّد، فالدفع لا يحل هذه الحالة.",
  insufficient_credits:"الرصيد غير كافٍ. راجع صفحة Credits لدى المزوّد.",
  model_requires_payment:"راجع إتاحة النموذج والتحقق والخطة لدى المزوّد.",
  model_requires_purchase:"هذا النموذج يتطلب شراءً أو خطة مناسبة. لم تُنفّذ أي عملية شراء.",
  free_limit_reached:"بلغت حد الاستخدام المجاني. راجع الحدود في حساب المزوّد.",
  promo_credits_now:"انتهى الاستخدام الترويجي. قد يستهلك الطلب التالي رصيداً، راجع حسابك أولاً.",
  free_tier_requires_payment:"تتطلب الفئة المجانية لدى المزوّد تحققاً من البطاقة.",
  promotion_ended:"انتهى العرض. راجع تسعير النموذج قبل أي طلب آخر."
});
const modelMessages={
  checking:"جارٍ اختبار النموذج",verified:"وصل رد صالح من النموذج",untested:"المفتاح مُعدّ · الاختبار يدوي",disabled:"يلزم إعداد XPL_API_KEY على Render",
  not_configured:"تحقّق من إعداد المفتاح في Render",unauthorized:"أدخل مفتاح الإدارة الصحيح في الحقل أعلاه",
  provider_denied:"رفض المزوّد المفتاح أو صلاحية النموذج",quota:"استُنفد حد المزوّد مؤقتاً",
  busy:"هناك طلب قيد المعالجة",slow_down:"انتظر قليلاً قبل إعادة المحاولة",timeout:"انتهت مهلة الرد",
  request_rejected:"رفض المزوّد صيغة الطلب",plan_limit:"رفض المزوّد الطلب (402). راجع حساب المزوّد قبل إعادة الاختبار.",
  model_unavailable:"تعذّر العثور على مسار النموذج",provider_down:"خدمة النموذج غير متاحة مؤقتاً",
  format:"وصل رد لا يطابق صيغة التحليل",network:"انقطع الاتصال بالمزوّد",provider_error:"تعذّرت استجابة المزوّد"
};
let hideTimer,deadline=0,infoPolls=0,clockTimer;
function countdown(){
 const seconds=Math.max(0,Math.ceil((deadline-Date.now())/1000));
 if(!seconds){hideCode();return}
 const label=el("expires-phone");
 label.hidden=false;
 label.textContent="ينتهي رمز الهاتف خلال "+Math.floor(seconds/60)+":"+String(seconds%60).padStart(2,"0");
}
function hideCode(){
 clearInterval(clockTimer);el("expires-phone").hidden=true;clearTimeout(hideTimer);el('pair-code').hidden=true;el('pair-code').textContent='';deadline=0;
}
window.addEventListener('pagehide',hideCode);
document.addEventListener('visibilitychange',()=>{if(Date.now()>=deadline)hideCode()});
async function modelInfo(){
 try{
   const r=await fetch('/health',{credentials:'omit',cache:'no-store',redirect:'error',signal:AbortSignal.timeout(10000)});
   const {ai}=await r.json();
   if(!r.ok||!ai)throw Error();
   el('model').dataset.verified=String(ai.status==='verified');
   el('model').textContent='DeepSeek Flash · '+(modelMessages[ai.status]||'تعذّر التحقق')+
     (ai.checked?' · '+new Date(ai.checked*1000).toLocaleTimeString('ar'):'');
   if(ai.status==='checking'&&++infoPolls<=4)setTimeout(modelInfo,3000);
 }catch{el('model').dataset.verified='false';el('model').textContent='تعذّرت قراءة حالة الذكاء'}
}
async function manageAI(action){
 if(busy)return;
 const key=el('key').value.trim();
 if(!key){el('key').focus();report('أدخل مفتاح الإدارة أولاً',true);return}
 busy=true;el('key').value='';el('sync').disabled=el('fields').disabled=true;
 if(action!=='test')hideCode();
 report('جارٍ التحقّق…');
 try{
   const response=await fetch('/api/v1/ai/admin',{method:'POST',cache:'no-store',credentials:'omit',
     redirect:'error',signal:AbortSignal.timeout(15000),headers:{'Content-Type':'application/json',Authorization:'Bearer '+key},
     body:JSON.stringify({action})});
   const data=await response.json();
   if(!response.ok||data.ok!==true){
     const specific=data.error==="plan_limit"&&Object.hasOwn(accountActions,data.detail);
     report(specific?"402 · "+accountActions[data.detail]:modelMessages[data.error]||'تعذّر إتمام العملية',true);
     return
   }
   if(action==='issue'){
     if(!/^[A-Z2-9]{12}$/.test(data.code))throw Error();
     el('pair-code').textContent=data.code.match(/.{4}/g).join(' ');
     el('pair-code').hidden=false;deadline=Date.now()+180000;hideTimer=setTimeout(hideCode,180000);countdown();clockTimer=setInterval(countdown,1000);
     report('أدخل الرمز في DO701 مرة واحدة خلال ٣ دقائق.');
   }else report(action==='test'?'نجح اختبار النموذج دون إرسال أسعار.':'أُلغي ربط الذكاء والرمز السابق.');
 }catch{report('تعذّر التحقّق من نتيجة الطلب. حدّث الحالة.',true)}
 finally{el('sync').disabled=false;el('fields').disabled=!state?.configured;busy=false;modelInfo()}
}
for(const op of ['issue','revoke','test'])el(op).onclick=()=>manageAI(op);
el('sync').addEventListener('click',modelInfo);
modelInfo();

let labTimer;
function eraseLabCode(){
 clearTimeout(labTimer);
 el("paper-code").textContent="";
 el("paper-code").hidden=true;
 el("paper-status").textContent="";
}
async function paperControl(action){
 if(busy)return;
 const key=el("key").value.trim();
 if(!key){el("key").focus();report("أدخل مفتاح الإدارة لإدارة المحاكاة",true);return}
 eraseLabCode();
 busy=true;
 el("key").value="";
 el("fields").disabled=el("sync").disabled=true;
 const cancel=new AbortController();
 const timer=setTimeout(()=>cancel.abort(),12000);
 try{
   const r=await fetch("/api/v1/paper/admin",{method:"POST",body:JSON.stringify({action}),
     headers:{"Content-Type":"application/json",Authorization:"Bearer "+key},
     signal:cancel.signal,credentials:"omit",redirect:"error",cache:"no-store"});
   if(!r.ok)throw Error(r.status===401?"تحقّق من مفتاح الإدارة":"لم يؤكّد الخادم الطلب");
   const data=await r.json();
   if(action==="issue"&&data.code){
     el("paper-code").textContent=data.code;
     el("paper-code").hidden=false;
     el("paper-status").textContent="أدخل الرمز في DO701 خلال ثلاث دقائق. لا تشاركه مع أحد.";
     labTimer=setTimeout(eraseLabCode,180000);
   }else el("paper-status").textContent="توقفت المحاكاة وأُلغي ربط الهاتف.";
 }catch(e){el("paper-status").textContent=e.message||"تعذّر الاتصال بالخادم"}
 finally{clearTimeout(timer);busy=false;el("sync").disabled=false;el("fields").disabled=!state?.configured}
}
el("paper-issue").onclick=()=>paperControl("issue");
el("paper-revoke").onclick=()=>paperControl("revoke");
window.addEventListener("pagehide",eraseLabCode);
