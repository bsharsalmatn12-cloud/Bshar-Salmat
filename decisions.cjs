"use strict";
// DO701 18.1 pure calculations. Time in seconds, last row is still open.
function zoneEngine103(plan,pair,rows,period){
 const blank=(reason,info={})=>({pair,plan,decision:"WAIT",callScore:0,putScore:0,confidence:0,reason,...info});
 if(period!==60)return blank("اختر فريم الدقيقة لبناء شموع ٥ دقائق");
 const last=rows.at(-1);
 if(!last||rows.length<26)return blank("نحتاج ٥ شموع مكتملة من فريم ٥ دقائق وسعرًا حيًا");
 const end=last.time-last.time%300;
 const bars=[];
 let j=rows.length-1-last.time%300/60;
 if(!Number.isInteger(j)||j<25)return blank("بانتظار اكتمال خمس فترات متصلة");
 const start=j%5;
 for(let i=start;i<rows.length;i++){
   const r=rows[i];
   if(!r||r.partial6||r.synthetic10||(i<rows.length-1&&r.closed===false)||r.time!==last.time-60*(rows.length-1-i)||
      ![r.open,r.high,r.low,r.close].every(v=>Number.isFinite(v)&&v>0)||
      r.low>Math.min(r.open,r.close)||r.high<Math.max(r.open,r.close))
      return blank("نقص في بيانات الشموع");
 }
 for(let i=start;i<j;i+=5){
   const group=rows.slice(i,i+5);
   bars.push({time:group[0].time,open:group[0].open,close:group[4].close,
      high:Math.max(...group.map(x=>x.high)),low:Math.min(...group.map(x=>x.low))});
 }
 if(bars.at(-1).time!==end-300)return blank("بانتظار إغلاق فريم ٥ دقائق");
 const closes=bars.map(b=>b.close),mean=a=>a.reduce((s,x)=>s+x,0)/a.length;
 const ema=n=>closes.slice(1).reduce((a,p)=>a+2*(p-a)/(n+1),closes[0]);
 const ema9=ema(9),ema21=ema(21),ema3=ema(3),sma5=mean(closes.slice(-5));
 const n=bars.length,atr=mean(bars.slice(-8).map((b,k)=>{
    const prev=bars[Math.max(0,n-8)+k-1]?.close??b.open;
    return Math.max(b.high-b.low,Math.abs(prev-b.high),Math.abs(prev-b.low));
 }));
 if(!(atr>0))return blank("لا توجد حركة سعرية كافية");
 let up=0,down=0,plus=0,minus=0;
 for(let i=Math.max(1,n-7);i<n;i++){
   const delta=closes[i]-closes[i-1],a=bars[i].high-bars[i-1].high,b=bars[i-1].low-bars[i].low;
   up+=Math.max(0,delta);down+=Math.max(0,-delta);
   plus+=a>b&&a>0?a:0;minus+=b>a&&b>0?b:0;
 }
 const rsi=up+down?100*up/(up+down):50,diBias=plus+minus?(plus-minus)/(plus+minus):0;
 const b=bars.at(-1),width=last.high-last.low;
 const info={ema9,ema21,rsi,diBias,atr,closed5:n};
 const outcome=(d,score,reason,zone={})=>({...info,...zone,plan,pair,decision:d>0?"CALL":"PUT",confidence:score,
   callScore:d>0?score:0,putScore:d<0?score:0,reason});
 if(plan==="sum_reasons"){
   const score=d=>[
    d*(ema3-sma5)>0,d*(ema9-ema21)>0,d*diBias>0.1,d*(rsi-50)>5,
    d*(b.close-b.open)>0.18*atr,d*(last.close-last.open)>0&&d*(last.close-b.close)>=0
   ].filter(Boolean).length;
   const buy=score(1),sell=score(-1),best=Math.max(buy,sell),dir=buy>sell?1:-1;
   const detail="توافق "+best+" من ٦ عوامل";
   if(best<5||dir*(last.close-last.open)<=0)return blank(detail+" · ننتظر تأكيد الدقيقة",info);
   return outcome(dir,Math.round(100*best/6),detail);
 }
 if(!["qmoving","real_breakout"].includes(plan))return blank("اختر استراتيجية معروفة");
 const strict=plan==="real_breakout";
 let reason="بانتظار كسر قمة أو قاع بإغلاق ٥ دقائق";
 // The pivot and its two neighbours must predate the breakout.
 for(let k=n-1;k>=Math.max(3,n-2);k--){
   const br=bars[k];
   for(let p=k-2;p>=Math.max(1,k-12);p--){
    for(const d of [1,-1]){
     const edge=x=>d>0?x.high:x.low;
     const level=edge(bars[p]),side=x=>d*(x-level),zone=0.12*atr;
     if(side(edge(bars[p-1]))>=0||side(edge(bars[p+1]))>=0)continue;
     if(bars.slice(p+1,k).some(r=>side(r.close)>0))continue;
     if(side(br.close)<(strict?0.24:0.08)*atr||d*(br.close-br.open)<=0)continue;
     const after=rows.filter(r=>r.time>=br.time+300&&r.time<last.time);
     if(after.some(r=>side(r.close)<-zone))continue;
     const wick=d>0?Math.min(last.open,last.close)-last.low:last.high-Math.max(last.open,last.close);
     const touch=side(d>0?last.low:last.high),aligned=d*(ema3-sma5)>0;
     const detail={level,breakTime:br.time,zoneWidth:zone};
     if(strict){
        const range=br.high-br.low;
        reason="بانتظار تأكيد جسم الكسر والزخم";
        if(k!==n-1||!aligned||d*diBias<=0.15||d*(rsi-50)<8||Math.abs(br.close-br.open)<0.6*range||
           side(last.close)<zone||d*(last.close-last.open)<=0||touch< -zone)continue;
        return outcome(d,88,"إغلاق قوي مع تأكيد الاتجاه والزخم",detail);
     }
     reason="تم الكسر · ننتظر ملامسة المنطقة بذيل الدقيقة";
     if(width<=0||touch>zone||touch< -zone||side(last.close)<=zone||
        d*(last.close-last.open)<=0||wick<width*0.25)continue;
     if(after.some(r=>Math.abs(side(d>0?r.low:r.high))<=zone&&side(r.close)>zone))continue;
     const score=64+(aligned?10:0)+(d*diBias>0?10:0)+(wick>width*0.4?8:0);
     return outcome(d,score,"كسر مؤكد بإغلاق ٥ دقائق وعودة ذيل الدقيقة",detail);
    }
   }
 }
 return blank(reason,info);
}


// MX14 strategy: Trendline Break + Parabolic SAR. It is intentionally strict:
// a missing confirmation produces WAIT with a visible reason, never a forced trade.
function trendBreakPsar14(pair,rows,period){
 const plan="trend_break_psar";
 const blank=(reason,extra={})=>({pair,plan,decision:"WAIT",callScore:0,putScore:0,confidence:0,durationSec:null,reason,...extra});
 if(period!==60)return blank("اختر فريم الدقيقة لاستراتيجية SAR");
 // The price in the final row is still live. Never substitute an earlier row for a bad one.
 if(!Array.isArray(rows)||rows.length<51)return blank("بانتظار 50 شمعة مغلقة لحساب EMA 50 · "+Math.max(0,(rows?.length||0)-1)+" / 50");
 const data=rows.slice(-121),end=data.at(-1)?.time;
 if(data.some((r,i)=>!r||r.synthetic10||r.partial6||(i<data.length-1&&r.closed===false)||!Number.isSafeInteger(r.time)||r.time<=0||r.time%60||
    r.time!==end-60*(data.length-1-i)||![r.open,r.high,r.low,r.close].every(x=>Number.isFinite(x)&&x>0)||
    r.low>Math.min(r.open,r.close)||r.high<Math.max(r.open,r.close)))return blank("بانتظار استكمال سجل الدقيقة دون فجوات");
 const bars=data.slice(0,-1),n=bars.length,last=bars.at(-1),prev=bars.at(-2);
 const mean=a=>a.reduce((sum,v)=>sum+v,0)/a.length;
 const range=last.high-last.low;
 const spans=bars.map((r,i)=>Math.max(r.high-r.low,Math.abs(r.high-(bars[i-1]?.close??r.open)),Math.abs(r.low-(bars[i-1]?.close??r.open))));
 const atr=mean(spans.slice(-15,-1)),prior=mean(spans.slice(-11,-1));
 if(!(atr>0&&prior>0&&range>0))return blank("التذبذب غير كافٍ");
 const closes=bars.map(r=>r.close);
 function ema(length){
   const out=Array(length-1).fill(null);
   let v=mean(closes.slice(0,length));out.push(v);
   for(let i=length;i<n;i++){v+=2*(closes[i]-v)/(length+1);out.push(v)}
   return out;
 }
 function rsi(length){
   let up=0,down=0,prior=50,value=50;
   for(let i=1;i<n;i++){
     const d=closes[i]-closes[i-1];
     up+=(Math.max(0,d)-up)/Math.min(i,length);
     down+=(Math.max(0,-d)-down)/Math.min(i,length);
     prior=value;value=up+down?100*up/(up+down):50;
   }
   return {prior,value};
 }
 function parabolic(){
   const step=.03,maximum=.20;
   let up=closes[1]>=closes[0],point=up?bars[0].low:bars[0].high,extreme=up?bars[0].high:bars[0].low,af=step;
   const points=[point],signs=[up?1:-1];let streak=1;
   for(let i=1;i<n;i++){
     const r=bars[i],p=bars[i-1],q=bars[Math.max(0,i-2)];
     const v=point+af*(extreme-point);
     point=up?Math.min(v,p.low,q.low):Math.max(v,p.high,q.high);
     if(up?r.low<point:r.high>point){
       up=!up;point=up?Math.min(extreme,r.low):Math.max(extreme,r.high);
       extreme=up?r.high:r.low;af=step;streak=1;
     }else{
       streak++;
       if(up?r.high>extreme:r.low<extreme){
         extreme=up?r.high:r.low;af=Math.min(maximum,af+step);
       }
     }
     points.push(point);signs.push(up?1:-1);
   }
   return {points,signs,streak};
 }
 const fast=ema(20),slow=ema(50),r7=rsi(7),r14=rsi(14),ps=parabolic();
 const sign=last.close>last.open?1:-1,up=sign===1;
 const body=Math.abs(last.close-last.open),ratio=body/range;
 const wick=(up?last.high-last.close:last.close-last.low)/range;
 const sar=ps.points.at(-1),distance=Math.abs(last.close-sar);
 // Use only pivots confirmed BEFORE the breakout. No future bars.
 const field=up?"high":"low",pivots=[];
 for(let i=n-30;i<n-2;i++){
    const v=bars[i][field];
    if(sign*(v-bars[i-1][field])>0&&sign*(v-bars[i+1][field])>=0)pivots.push({i,v});
 }
 // Keep the newest three consecutive turning points. If one-bar noise
 // obscures them, try a second, two-bar scale, also confirmed before the break.
 const significant=pivots.filter(({i,v})=>i<n-3&&sign*(v-bars[i-2][field])>0&&sign*(v-bars[i+2][field])>=0);
 let line=null;
 for(const points of [pivots,significant]){
   const p=points.slice(-3);
   if(p.length!==3||sign*(p[0].v-p[1].v)<=0||sign*(p[1].v-p[2].v)<=0)continue;
   const slope=(p[2].v-p[0].v)/(p[2].i-p[0].i);
   const projected=i=>p[0].v+slope*(i-p[0].i);
   if(sign*(prev.close-projected(n-2))>0||sign*(last.close-projected(n-1))<=0)continue;
   if(Math.abs(slope)>=atr*.02&&Math.abs(projected(p[1].i)-p[1].v)<=.30*atr&&
      bars.slice(p[0].i,n-1).every((r,k)=>sign*(r.close-projected(p[0].i+k))<=atr*.05))
     line={slope,level:projected(n-1),from:bars[p[0].i].time,first:p[0].v,to:last.time,
       pivots:p.map(({i,v})=>({time:bars[i].time,value:v}))};
   if(line)break;
 }
 const indicators={ema20:fast.at(-1),ema50:slow.at(-1),rsi7:r7.value,rsi14:r14.value,previousRsi7:r7.prior,
   sar,sarStep:.03,sarMaximum:.20,sarAge:ps.streak,bodyRatio:ratio};
 const info={indicators,trendline:line,closedAt:last.time+60,close:last.close,atr,
   overlay:bars.slice(-34).map((r,k)=>{const i=n-34+k;return [r.time,fast[i],slow[i],ps.points[i]]})};
 const reject=(reason,trap=true)=>blank(reason,{...info,strategyTrap:trap});
 if(spans.at(-1)>=3*prior)return reject("شمعة عملاقة · تجاوزت حدّ الحركة المعتاد");
 if(ratio<.70||wick>.25)return reject("جسم أقل من 70% أو ذيل طويل باتجاه الكسر");
 let flips=0;
 for(let i=n-8;i<n-1;i++)if(ps.signs[i]!==ps.signs[i-1])flips++;
 const flat=Math.abs(fast.at(-2)-(slow.at(-2)??slow.at(-1)))<atr*.12&&Math.abs(fast.at(-2)-fast.at(-6))<atr*.10;
 if(flat||flips>=2)return reject("سوق عرضي · تداخل المتوسطات أو تكرار انعكاس SAR");
 if(!line||sign*(prev.close-(line.level-line.slope))>0||sign*(last.close-line.level)<=0)
   return reject("بانتظار كسر خط متّصل بثلاث نقاط بإغلاق واضح",false);
 const outside=Math.min(1,sign*(last.close-line.level)/body);
 if(outside<=.5)return reject("أقل من نصف الجسم خارج خط الاتجاه أو يساويه");
 const exhausted=bars.slice(-4,-1).every((r,i)=>sign*(r.close-r.open)>0&&spans[n-4+i]>=prior*1.25);
 if(exhausted||distance>2.7*atr)return reject("الكسر متأخّر أو السعر بعيد عن SAR");
 const coil=bars.slice(-5,-1);
 if(!spans.slice(-5,-1).every(x=>x<=prior*1.05)||Math.max(...coil.map(r=>r.high))-Math.min(...coil.map(r=>r.low))>1.85*atr)
   return reject("لا يوجد انضغاط سعري قبل الكسر");
 if(ps.streak>2||ps.signs.at(-1)!==sign||sign*(last.close-sar)<=0)return reject("بانتظار النقطة الأولى أو الثانية من SAR");
 // Obstacles must actually lie ahead. Use two ordinary ranges as the proximity threshold.
 // A sloping line's three anchors describe one structure, not three
 // independent horizontal barriers. Other nearby pivots still veto entry.
 const anchors=new Set(line.pivots.map(p=>p.time));
 const ahead=pivots.filter(p=>!anchors.has(bars[p.i].time)).map(pt=>sign*(pt.v-last.close)).filter(d=>d>=0);
 if(ahead.some(d=>d<=2*atr))return reject(up?"مقاومة قريبة أمام الكسر":"دعم قريب أمام الكسر");
 const crosses=r=>up?r.prior<=50&&r.value>=52&&r.value<75:r.prior>=50&&r.value<=48&&r.value>25;
 indicators.rsiPeriod=crosses(r7)?7:crosses(r14)?14:0;
 const aligned=sign*(fast.at(-1)-slow.at(-1))>0;
 if(!aligned||sign*(last.close-fast.at(-1))<=0)return reject("بانتظار توافق EMA 20 و EMA 50",false);
 if(!indicators.rsiPeriod|| (up?r7.value>=75:r7.value<=25))return reject("بانتظار عبور RSI 7 أو 14 لمستوى 50 مع هامش نقطتين",false);
 const strong=ps.streak===1&&aligned&&ratio>=.82&&range<=1.55*prior&&Math.abs(last.close-fast.at(-1))<=atr&&
   (up?r7.value>=60:r7.value<=40)&&!ahead.some(d=>d<=3*atr);
 const confidence=76+(aligned?5:0)+(ratio>=.82?7:0)+(strong?5:0);
 return {...info,pair,plan,decision:up?"CALL":"PUT",callScore:up?confidence:0,putScore:up?0:confidence,confidence,
   durationSec:strong?60:120,reason:strong?"كسر مؤكّد · 60 ثانية":"كسر مؤكّد · 120 ثانية",strategyTrap:false};
}
function decide(plan,pair,rows){
 if(!Array.isArray(rows)||!rows.length||!rows.at(-1)||
    rows.some((r,i)=>!r||!Number.isSafeInteger(r.time)||r.time<=0||r.time%60||
      r.time!==rows.at(-1).time-(rows.length-1-i)*60||r.partial6||r.synthetic10||
      (i+1<rows.length&&r.closed===false)||![r.open,r.high,r.low,r.close].every(x=>Number.isFinite(x)&&x>0)||
      r.low>Math.min(r.open,r.close)||r.high<Math.max(r.open,r.close)))
   return {decision:'WAIT',confidence:0,reason:'السجل ناقص أو الشمعة غير صالحة'};
 const result=plan==='trend_break_psar'?trendBreakPsar14(pair,rows,60):zoneEngine103(plan,pair,rows,60);
 const {decision,confidence,reason,durationSec}=result;
 const {indicators,trendline,closedAt,overlay} = result;
 return {decision,confidence,reason,durationSec,indicators,trendline,closedAt,overlay};
}
module.exports={decide};
if(require.main===module){
 const {plan,markets}=JSON.parse(require('node:fs').readFileSync(0,'utf8'));
 process.stdout.write(JSON.stringify(Object.fromEntries(
    Object.entries(markets).map(([pair,rows])=>[pair,decide(plan,pair,rows)]))));
}
