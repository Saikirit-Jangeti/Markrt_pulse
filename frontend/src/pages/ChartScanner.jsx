import { useState, useRef, useEffect, useCallback } from 'react';
import api from '../services/api';

// ── Colours ───────────────────────────────────────────────────
const C = {
  support:'#00d09c', resistance:'#ef4444', trendUp:'#3b82f6',
  trendDn:'#f59e0b', entry:'#a78bfa', target:'#10b981',
  sl:'#ef4444', triangle:'#fbbf24', hs:'#ec4899',
  channel:'#06b6d4', smc:'#f97316', fvg:'rgba(251,146,60,0.15)',
};

// ── Canvas drawing helpers ────────────────────────────────────
function hLine(ctx,price,mn,mx,H,W,color,label,dash=[6,4]){
  const y=H-((price-mn)/(mx-mn))*H;
  if(y<-10||y>H+10)return;
  ctx.save();ctx.setLineDash(dash);ctx.strokeStyle=color;
  ctx.lineWidth=1.5;ctx.globalAlpha=0.9;
  ctx.beginPath();ctx.moveTo(0,y);ctx.lineTo(W,y);ctx.stroke();
  if(label){
    ctx.setLineDash([]);ctx.fillStyle=color;ctx.globalAlpha=1;
    ctx.font='bold 11px monospace';
    ctx.fillRect(4,y-14,ctx.measureText(label).width+8,16);
    ctx.fillStyle='#000';ctx.fillText(label,8,y-3);
  }
  ctx.restore();
}

function trendLine(ctx,p1,p2,mn,mx,H,W,color,label){
  const x1=W*0.08,x2=W*0.92;
  const y1=H-((p1-mn)/(mx-mn))*H;
  const y2=H-((p2-mn)/(mx-mn))*H;
  ctx.save();ctx.strokeStyle=color;ctx.lineWidth=2;
  ctx.setLineDash([6,3]);ctx.globalAlpha=0.85;
  ctx.beginPath();ctx.moveTo(x1,y1);ctx.lineTo(x2,y2);ctx.stroke();
  if(label){
    ctx.fillStyle=color;ctx.globalAlpha=1;
    ctx.font='bold 10px monospace';ctx.setLineDash([]);
    ctx.fillText(label,x2+3,(y1+y2)/2);
  }
  ctx.restore();
}

function zone(ctx,p1,p2,mn,mx,H,W,color,label){
  const y1=H-((p1-mn)/(mx-mn))*H;
  const y2=H-((p2-mn)/(mx-mn))*H;
  const top=Math.min(y1,y2),h=Math.abs(y2-y1);
  ctx.save();ctx.fillStyle=color;ctx.globalAlpha=0.15;
  ctx.fillRect(0,top,W,Math.max(h,4));
  if(label){
    ctx.globalAlpha=0.9;ctx.fillStyle=color;
    ctx.font='bold 10px monospace';ctx.setLineDash([]);
    ctx.fillText(label,6,top+12);
  }
  ctx.restore();
}

function labelBox(ctx,text,x,y,bg,fg='#fff'){
  ctx.save();ctx.font='bold 12px monospace';
  const w=ctx.measureText(text).width+12;
  ctx.fillStyle=bg;ctx.globalAlpha=0.85;
  ctx.beginPath();
  if(ctx.roundRect) ctx.roundRect(x,y,w,20,4);
  else ctx.rect(x,y,w,20);
  ctx.fill();
  ctx.globalAlpha=1;ctx.fillStyle=fg;
  ctx.fillText(text,x+6,y+14);
  ctx.restore();
}

// ── Main drawing on canvas ────────────────────────────────────
function drawAll(canvas,img,result,show){
  canvas.width =img.naturalWidth ||img.width;
  canvas.height=img.naturalHeight||img.height;
  const ctx=canvas.getContext('2d');
  ctx.clearRect(0,0,canvas.width,canvas.height);
  if(!show||!result)return;
  const W=canvas.width,H=canvas.height;

  const sup=result.supportLevels||[];
  const res=result.resistanceLevels||[];
  const smc=result.smartMoneyConcepts||{};
  const allP=[...sup,...res,
    ...(smc.demandZones||[]).map(Number).filter(Boolean),
    ...(smc.supplyZones||[]).map(Number).filter(Boolean),
  ].filter(n=>typeof n==='number'&&!isNaN(n)&&n>0);

  if(!allP.length)return;
  const mn=Math.min(...allP)*0.993;
  const mx=Math.max(...allP)*1.007;

  // Support lines
  sup.forEach((p,i)=>hLine(ctx,p,mn,mx,H,W,C.support,`S${i+1} ₹${p}`,[8,4]));
  // Resistance lines
  res.forEach((p,i)=>hLine(ctx,p,mn,mx,H,W,C.resistance,`R${i+1} ₹${p}`,[8,4]));

  // Smart Money — Demand zones (green fill)
  (smc.demandZones||[]).forEach((z,i)=>{
    const p=Number(z);
    if(!isNaN(p)&&p>0) zone(ctx,p*0.997,p*1.003,mn,mx,H,W,C.support,`Demand Z${i+1}`);
  });
  // Smart Money — Supply zones (red fill)
  (smc.supplyZones||[]).forEach((z,i)=>{
    const p=Number(z);
    if(!isNaN(p)&&p>0) zone(ctx,p*0.997,p*1.003,mn,mx,H,W,C.resistance,`Supply Z${i+1}`);
  });

  // Patterns — draw trendlines based on pattern name
  (result.patterns||[]).forEach((pat,i)=>{
    const name=(pat.name||'').toLowerCase();
    const isB=pat.signal==='Bullish';
    const color=isB?C.trendUp:C.trendDn;
    const entry=Number(String(pat.entry).replace(/[^\d.]/g,''));
    const sl   =Number(String(pat.stopLoss).replace(/[^\d.]/g,''));
    const t1   =Number(String(pat.target1).replace(/[^\d.]/g,''));
    if(entry>0&&!isNaN(entry)){
      hLine(ctx,entry,mn,mx,H,W,C.entry,`ENTRY ₹${entry}`,[4,4]);
    }
    if(sl>0&&!isNaN(sl)){
      hLine(ctx,sl,mn,mx,H,W,C.sl,`SL ₹${sl}`,[4,4]);
    }
    if(t1>0&&!isNaN(t1)){
      hLine(ctx,t1,mn,mx,H,W,C.target,`T${i+1} ₹${t1}`,[4,4]);
    }
    // Triangle trendlines
    if(name.includes('triangle')||name.includes('wedge')||name.includes('pennant')){
      if(allP.length>=2){
        const high1=Math.max(...allP);
        const high2=high1*(name.includes('ascending')?1:0.995);
        const low1 =Math.min(...allP);
        const low2 =low1*(name.includes('descending')?1:1.005);
        trendLine(ctx,high1,high2,mn,mx,H,W,color,'upper');
        trendLine(ctx,low1, low2, mn,mx,H,W,color,'lower');
      }
    }
    // Channel
    if(name.includes('channel')){
      if(res[0]) hLine(ctx,res[0],mn,mx,H,W,C.channel,`Channel Upper`,[8,4]);
      if(sup[0]) hLine(ctx,sup[0],mn,mx,H,W,C.channel,`Channel Lower`,[8,4]);
    }
  });

  // Top overlay box
  const rec  =result.recommendation||'Hold';
  const recC =rec.includes('Buy')?C.support:rec.includes('Sell')?C.resistance:'#f59e0b';
  const sent =result.marketSentiment||50;
  const pUp  =result.probabilityUp||0;
  const pDn  =result.probabilityDown||0;
  ctx.save();
  ctx.fillStyle='rgba(0,0,0,0.78)';ctx.globalAlpha=1;
  if(ctx.roundRect) ctx.roundRect(8,8,300,80,10);
  else ctx.rect(8,8,300,80);
  ctx.fill();
  ctx.globalAlpha=1;
  ctx.fillStyle=recC;ctx.font='bold 15px monospace';
  ctx.fillText(`${rec}  |  Sentiment: ${sent}`,16,30);
  ctx.fillStyle='#e2e8f0';ctx.font='12px monospace';
  ctx.fillText(`Trend: ${result.trend||''}  (${result.trendStrength||0}%)`,16,50);
  ctx.fillStyle='#00d09c';ctx.fillText(`↑ ${pUp}%`,16,70);
  ctx.fillStyle='#ef4444';ctx.fillText(`↓ ${pDn}%`,80,70);
  ctx.fillStyle='#64748b';
  ctx.fillText(`Patterns: ${(result.patterns||[]).length}`,150,70);
  ctx.restore();
}

// ── Signal colour helper ──────────────────────────────────────
function recColor(r){
  if(!r)return'#64748b';
  if(r.includes('Strong Buy'))return'#00d09c';
  if(r.includes('Buy'))       return'#10b981';
  if(r.includes('Strong Sell'))return'#ef4444';
  if(r.includes('Sell'))      return'#f87171';
  return'#f59e0b';
}
function sigBg(s){
  if(s==='Bullish')return'rgba(0,208,156,0.12)';
  if(s==='Bearish')return'rgba(239,68,68,0.12)';
  return'rgba(245,158,11,0.12)';
}
function sigBorder(s){
  if(s==='Bullish')return'rgba(0,208,156,0.35)';
  if(s==='Bearish')return'rgba(239,68,68,0.35)';
  return'rgba(245,158,11,0.35)';
}
function sigText(s){
  if(s==='Bullish')return'#00d09c';
  if(s==='Bearish')return'#ef4444';
  return'#f59e0b';
}

// ═══════════════════════════════════════════════════════════════
// MAIN COMPONENT
// ═══════════════════════════════════════════════════════════════
export default function ChartScanner() {
  const [image,   setImage]   = useState(null);
  const [imgFile, setImgFile] = useState(null);
  const [result,  setResult]  = useState(null);
  const [loading, setLoading] = useState(false);
  const [error,   setError]   = useState(null);
  const [show,    setShow]    = useState(true);
  const [tab,     setTab]     = useState('patterns');

  const fileRef  = useRef();
  const canvasRef= useRef();
  const imgRef   = useRef();

  const onFile = (f) => {
    if(!f)return;
    setImgFile(f);setResult(null);setError(null);
    const r=new FileReader();
    r.onload=ev=>setImage(ev.target.result);
    r.readAsDataURL(f);
  };

  const redraw = useCallback(()=>{
    if(canvasRef.current&&imgRef.current&&result)
      drawAll(canvasRef.current,imgRef.current,result,show);
  },[result,show]);

  useEffect(()=>{if(result&&image)setTimeout(redraw,120);},[result,image,show,redraw]);

  const analyze = async()=>{
    if(!imgFile)return;
    setLoading(true);setError(null);setResult(null);
    try{
      const fd=new FormData();fd.append('file',imgFile);
      const res=await api.post(`/analyze-chart`,fd,{
        headers:{'Content-Type':'multipart/form-data'},timeout:90000});
      setResult(res.data);setTab('patterns');
    }catch(e){
      const detail = e.response?.data?.detail || e.response?.data?.message || e.message || 'Unknown error';
      const status = e.response?.status || 'No response';
      setError(`Error ${status}: ${detail}`);
    }finally{setLoading(false);}
  };

  const rec   =result?.recommendation||'';
  const rColor=recColor(rec);

  return(
    <div style={{padding:'20px',maxWidth:'1200px',margin:'0 auto',fontFamily:'Sora,sans-serif',color:'#e2e8f0'}}>

      {/* Header */}
      <div style={{marginBottom:20}}>
        <h1 style={{fontSize:22,fontWeight:700,margin:0}}>📊 AI Chart Pattern Scanner</h1>
        <p style={{color:'#64748b',marginTop:4,fontSize:13}}>
          Upload any stock chart — AI detects 18 chart patterns, candlesticks, Smart Money Concepts & more
        </p>
      </div>

      {/* Upload */}
      <div
        onDrop={e=>{e.preventDefault();onFile(e.dataTransfer.files?.[0]);}}
        onDragOver={e=>e.preventDefault()}
        onClick={()=>fileRef.current?.click()}
        style={{
          border:'2px dashed #1e2d45',borderRadius:14,padding:'28px 20px',
          textAlign:'center',cursor:'pointer',marginBottom:16,
          background:image?'transparent':'#111827',transition:'border-color 0.2s',
        }}
        onMouseEnter={e=>e.currentTarget.style.borderColor='#00d09c'}
        onMouseLeave={e=>e.currentTarget.style.borderColor='#1e2d45'}
      >
        {!image
          ?<><div style={{fontSize:40,marginBottom:8}}>📈</div>
            <p style={{fontWeight:600,margin:0}}>Drop chart image here or click to upload</p>
            <p style={{color:'#64748b',fontSize:12,margin:'4px 0 0'}}>PNG, JPG, WebP · Any timeframe · Any stock</p></>
          :<p style={{color:'#00d09c',margin:0,fontSize:13}}>✅ {imgFile?.name} · click to change</p>
        }
        <input ref={fileRef} type="file" accept="image/*" style={{display:'none'}}
          onChange={e=>onFile(e.target.files?.[0])}/>
      </div>

      {/* Chart + Canvas */}
      {image&&(
        <div style={{position:'relative',marginBottom:14,borderRadius:12,overflow:'hidden',border:'1px solid #1e2d45'}}>
          <img ref={imgRef} src={image} alt="chart"
            style={{width:'100%',display:'block'}} onLoad={redraw}/>
          <canvas ref={canvasRef} style={{
            position:'absolute',top:0,left:0,width:'100%',height:'100%',
            pointerEvents:'none',display:show?'block':'none'}}/>
          {result&&(
            <button onClick={()=>setShow(p=>!p)} style={{
              position:'absolute',top:10,right:10,
              background:'rgba(0,0,0,0.7)',border:'1px solid #1e2d45',
              color:'#e2e8f0',padding:'5px 12px',borderRadius:8,
              cursor:'pointer',fontSize:12,fontWeight:600}}>
              {show?'🙈 Hide Overlays':'👁 Show Overlays'}
            </button>
          )}
        </div>
      )}

      {/* Analyse button */}
      {image&&(
        <button onClick={analyze} disabled={loading} style={{
          width:'100%',padding:14,borderRadius:12,border:'none',
          background:loading?'#1e2d45':'linear-gradient(135deg,#00d09c,#3b82f6)',
          color:'#fff',fontWeight:700,fontSize:15,cursor:loading?'not-allowed':'pointer',
          marginBottom:20}}>
          {loading?'🔍 Deep Analysis Running — Please wait (~20s)...':'🚀 Analyze Chart with AI'}
        </button>
      )}

      {error&&(
        <div style={{background:'#450a0a',border:'1px solid #ef4444',borderRadius:12,
          padding:16,marginBottom:16,color:'#fca5a5',fontSize:13}}>❌ {error}</div>
      )}

      {/* Results */}
      {result&&(<div style={{display:'grid',gap:14}}>

        {/* Hero row */}
        <div style={{display:'grid',gridTemplateColumns:'repeat(auto-fit,minmax(140px,1fr))',gap:12}}>
          {[
            {label:'Recommendation', val:rec,         color:rColor,        big:true},
            {label:'Trend',          val:result.trend, color:'#e2e8f0'},
            {label:'Trend Strength', val:`${result.trendStrength||0}%`, color:'#3b82f6'},
            {label:'Sentiment',      val:`${result.marketSentiment||0}/100`, color:'#f59e0b'},
            {label:'Prob ↑',         val:`${result.probabilityUp||0}%`, color:'#00d09c'},
            {label:'Prob ↓',         val:`${result.probabilityDown||0}%`, color:'#ef4444'},
          ].map(({label,val,color,big})=>(
            <div key={label} style={{background:'#111827',border:'1px solid #1e2d45',
              borderRadius:12,padding:14,textAlign:'center'}}>
              <div style={{fontSize:10,color:'#64748b',textTransform:'uppercase',
                letterSpacing:'0.8px',marginBottom:4}}>{label}</div>
              <div style={{fontSize:big?20:16,fontWeight:800,color}}>{val||'—'}</div>
            </div>
          ))}
        </div>

        {/* Tabs */}
        <div style={{display:'flex',gap:6,flexWrap:'wrap'}}>
          {['patterns','candles','smart','indicators','levels','volume','summary'].map(t=>(
            <button key={t} onClick={()=>setTab(t)} style={{
              padding:'6px 14px',borderRadius:8,border:'1px solid',fontSize:12,fontWeight:600,
              cursor:'pointer',transition:'all 0.15s',
              background:tab===t?'#00d09c':'transparent',
              borderColor:tab===t?'#00d09c':'#1e2d45',
              color:tab===t?'#000':'#94a3b8',
            }}>
              {t==='patterns'?`📐 Patterns (${(result.patterns||[]).length})`
               :t==='candles'?`🕯 Candles (${(result.candlestickPatterns||[]).length})`
               :t==='smart'?'🧠 Smart Money'
               :t==='indicators'?'📊 Indicators'
               :t==='levels'?'📏 S&R Levels'
               :t==='volume'?'📦 Volume'
               :'💡 Summary'}
            </button>
          ))}
        </div>

        {/* ── PATTERNS TAB ── */}
        {tab==='patterns'&&(
          <div>
            {(result.patterns||[]).length===0
              ?<div style={{background:'#111827',border:'1px solid #1e2d45',borderRadius:12,
                  padding:24,textAlign:'center',color:'#64748b'}}>
                  No significant chart patterns detected
                </div>
              :(result.patterns||[]).map((pat,i)=>(
                <div key={i} style={{background:'#111827',border:`1px solid ${sigBorder(pat.signal)}`,
                  borderRadius:12,padding:16,marginBottom:10,background:sigBg(pat.signal)}}>
                  <div style={{display:'flex',justifyContent:'space-between',alignItems:'flex-start',flexWrap:'wrap',gap:8}}>
                    <div>
                      <span style={{fontSize:16,fontWeight:700,color:sigText(pat.signal)}}>{pat.name}</span>
                      <span style={{marginLeft:10,fontSize:11,padding:'2px 8px',borderRadius:99,
                        background:sigBg(pat.signal),color:sigText(pat.signal),
                        border:`1px solid ${sigBorder(pat.signal)}`}}>{pat.signal}</span>
                    </div>
                    <div style={{fontSize:22,fontWeight:800,color:sigText(pat.signal),fontFamily:'monospace'}}>
                      {pat.confidence}%
                    </div>
                  </div>
                  {/* Confidence bar */}
                  <div style={{margin:'10px 0 12px',background:'rgba(0,0,0,0.3)',borderRadius:99,height:6,overflow:'hidden'}}>
                    <div style={{width:`${pat.confidence}%`,height:'100%',
                      background:sigText(pat.signal),borderRadius:99,transition:'width 1s ease'}}/>
                  </div>
                  <div style={{display:'grid',gridTemplateColumns:'repeat(auto-fit,minmax(100px,1fr))',gap:8}}>
                    {[
                      {l:'Entry',   v:pat.entry,    c:'#a78bfa'},
                      {l:'Stop Loss',v:pat.stopLoss, c:'#ef4444'},
                      {l:'Target 1', v:pat.target1,  c:'#10b981'},
                      {l:'Target 2', v:pat.target2,  c:'#10b981'},
                      {l:'R:R',      v:pat.riskReward,c:'#3b82f6'},
                    ].map(({l,v,c})=>(
                      <div key={l} style={{textAlign:'center',padding:'8px 4px',
                        background:'rgba(0,0,0,0.2)',borderRadius:8}}>
                        <div style={{fontSize:10,color:'#64748b',marginBottom:2}}>{l}</div>
                        <div style={{fontFamily:'monospace',fontWeight:700,color:c,fontSize:13}}>{v||'—'}</div>
                      </div>
                    ))}
                  </div>
                </div>
              ))
            }
          </div>
        )}

        {/* ── CANDLES TAB ── */}
        {tab==='candles'&&(
          <div style={{display:'grid',gridTemplateColumns:'repeat(auto-fill,minmax(220px,1fr))',gap:10}}>
            {(result.candlestickPatterns||[]).length===0
              ?<div style={{background:'#111827',border:'1px solid #1e2d45',borderRadius:12,
                  padding:24,color:'#64748b',gridColumn:'1/-1',textAlign:'center'}}>
                  No candlestick patterns detected
                </div>
              :(result.candlestickPatterns||[]).map((c,i)=>(
                <div key={i} style={{background:'#111827',border:`1px solid ${sigBorder(c.signal)}`,
                  borderRadius:12,padding:14}}>
                  <div style={{fontWeight:700,color:sigText(c.signal),marginBottom:4}}>{c.name}</div>
                  <span style={{fontSize:11,padding:'2px 8px',borderRadius:99,
                    background:sigBg(c.signal),color:sigText(c.signal),
                    border:`1px solid ${sigBorder(c.signal)}`}}>{c.signal}</span>
                  {c.confidence&&(
                    <div style={{marginTop:8,background:'rgba(0,0,0,0.3)',borderRadius:99,height:4,overflow:'hidden'}}>
                      <div style={{width:`${c.confidence}%`,height:'100%',
                        background:sigText(c.signal),borderRadius:99}}/>
                    </div>
                  )}
                  {c.description&&(
                    <p style={{fontSize:12,color:'#94a3b8',margin:'8px 0 0',lineHeight:1.5}}>{c.description}</p>
                  )}
                </div>
              ))
            }
          </div>
        )}

        {/* ── SMART MONEY TAB ── */}
        {tab==='smart'&&(()=>{
          const smc=result.smartMoneyConcepts||{};
          return(
            <div style={{display:'grid',gap:12}}>
              {/* BOS / CHOCH flags */}
              <div style={{display:'flex',gap:10,flexWrap:'wrap'}}>
                {[
                  {label:'Break of Structure',val:smc.breakOfStructure,color:'#ef4444'},
                  {label:'Change of Character',val:smc.changeOfCharacter,color:'#f59e0b'},
                ].map(({label,val,color})=>(
                  <div key={label} style={{background:'#111827',border:`1px solid ${val?color:'#1e2d45'}`,
                    borderRadius:10,padding:'10px 16px',display:'flex',alignItems:'center',gap:10}}>
                    <div style={{width:10,height:10,borderRadius:'50%',background:val?color:'#374151'}}/>
                    <span style={{fontSize:13,color:val?color:'#64748b',fontWeight:600}}>{label}</span>
                    <span style={{fontSize:12,color:val?color:'#475569'}}>{val?'Detected':'Not Found'}</span>
                  </div>
                ))}
              </div>
              {/* Zones grid */}
              {[
                {title:'🟢 Demand Zones',   data:smc.demandZones,   color:'#00d09c'},
                {title:'🔴 Supply Zones',   data:smc.supplyZones,   color:'#ef4444'},
                {title:'💧 Liquidity Zones',data:smc.liquidityZones,color:'#3b82f6'},
                {title:'📦 Order Blocks',   data:smc.orderBlocks,   color:'#f97316'},
                {title:'⬜ Fair Value Gaps', data:smc.fairValueGaps, color:'#a78bfa'},
              ].map(({title,data,color})=>(
                data&&data.length>0&&(
                  <div key={title} style={{background:'#111827',border:'1px solid #1e2d45',
                    borderRadius:12,padding:14}}>
                    <h4 style={{margin:'0 0 10px',fontSize:13,color}}>{title}</h4>
                    {data.map((z,i)=>(
                      <div key={i} style={{display:'flex',gap:10,padding:'6px 0',
                        borderBottom:'1px solid rgba(255,255,255,0.04)',fontSize:13}}>
                        <span style={{color:'#475569',flexShrink:0}}>{i+1}.</span>
                        <span style={{color:'#94a3b8'}}>{z}</span>
                      </div>
                    ))}
                  </div>
                )
              ))}
            </div>
          );
        })()}

        {/* ── INDICATORS TAB ── */}
        {tab==='indicators'&&(()=>{
          const ind=result.indicators||{};
          const items=[
            {key:'rsi',       label:'RSI',            icon:'📈'},
            {key:'macd',      label:'MACD',           icon:'📊'},
            {key:'movingAverages',label:'Moving Averages',icon:'〰️'},
            {key:'bollingerBands',label:'Bollinger Bands',icon:'〿'},
            {key:'vwap',      label:'VWAP',           icon:'💧'},
            {key:'adx',       label:'ADX',            icon:'💪'},
          ];
          return(
            <div style={{display:'grid',gridTemplateColumns:'repeat(auto-fit,minmax(260px,1fr))',gap:12}}>
              {items.map(({key,label,icon})=>{
                const d=ind[key];if(!d)return null;
                const sig=d.signal||d.priceRelation||d.trend||'';
                const c=sig.includes('Bull')||sig.includes('Above')||sig.includes('Strong')?'#00d09c'
                  :sig.includes('Bear')||sig.includes('Below')||sig.includes('Weak')?'#ef4444':'#f59e0b';
                return(
                  <div key={key} style={{background:'#111827',border:'1px solid #1e2d45',borderRadius:12,padding:14}}>
                    <div style={{display:'flex',justifyContent:'space-between',marginBottom:8}}>
                      <span style={{fontSize:13,fontWeight:600}}>{icon} {label}</span>
                      {d.value!=null&&<span style={{fontFamily:'monospace',color:'#3b82f6',fontWeight:700}}>{d.value}</span>}
                    </div>
                    {sig&&<span style={{fontSize:11,padding:'2px 8px',borderRadius:99,
                      background:`${c}18`,color:c,border:`1px solid ${c}30`}}>{sig}</span>}
                    {d.description&&<p style={{fontSize:12,color:'#64748b',margin:'8px 0 0',lineHeight:1.5}}>{d.description}</p>}
                  </div>
                );
              })}
            </div>
          );
        })()}

        {/* ── LEVELS TAB ── */}
        {tab==='levels'&&(
          <div style={{display:'grid',gridTemplateColumns:'1fr 1fr',gap:12}}>
            <div style={{background:'#111827',border:'1px solid #1e2d45',borderRadius:12,padding:14}}>
              <h4 style={{margin:'0 0 10px',color:'#00d09c',fontSize:13}}>🟢 Support Levels</h4>
              {(result.supportLevels||[]).map((p,i)=>(
                <div key={i} style={{display:'flex',justifyContent:'space-between',
                  padding:'8px 0',borderBottom:'1px solid #1a2235',fontSize:13}}>
                  <span style={{color:'#64748b'}}>S{i+1}</span>
                  <span style={{fontFamily:'monospace',fontWeight:700,color:'#00d09c'}}>₹{p}</span>
                </div>
              ))}
            </div>
            <div style={{background:'#111827',border:'1px solid #1e2d45',borderRadius:12,padding:14}}>
              <h4 style={{margin:'0 0 10px',color:'#ef4444',fontSize:13}}>🔴 Resistance Levels</h4>
              {(result.resistanceLevels||[]).map((p,i)=>(
                <div key={i} style={{display:'flex',justifyContent:'space-between',
                  padding:'8px 0',borderBottom:'1px solid #1a2235',fontSize:13}}>
                  <span style={{color:'#64748b'}}>R{i+1}</span>
                  <span style={{fontFamily:'monospace',fontWeight:700,color:'#ef4444'}}>₹{p}</span>
                </div>
              ))}
            </div>
            {(result.breakoutZones||[]).length>0&&(
              <div style={{background:'#111827',border:'1px solid #3b82f6',borderRadius:12,
                padding:14,gridColumn:'1/-1'}}>
                <h4 style={{margin:'0 0 10px',color:'#3b82f6',fontSize:13}}>⚡ Breakout Zones</h4>
                {result.breakoutZones.map((z,i)=>(
                  <div key={i} style={{fontSize:13,color:'#94a3b8',padding:'5px 0',
                    borderBottom:'1px solid #1a2235'}}>→ {z}</div>
                ))}
              </div>
            )}
          </div>
        )}

        {/* ── VOLUME TAB ── */}
        {tab==='volume'&&(()=>{
          const v=result.volumeAnalysis||{};
          const vc=v.confirmation?'#00d09c':'#ef4444';
          return(
            <div style={{background:'#111827',border:'1px solid #1e2d45',borderRadius:12,padding:20}}>
              <div style={{display:'grid',gridTemplateColumns:'repeat(auto-fit,minmax(130px,1fr))',gap:12,marginBottom:16}}>
                {[
                  {l:'Trend',       v:v.trend||'—',        c:'#3b82f6'},
                  {l:'Signal',      v:v.signal||'—',       c:'#f59e0b'},
                  {l:'Confirmation',v:v.confirmation?'Yes':'No', c:vc},
                  {l:'Divergence',  v:v.divergence?'Yes':'No',   c:v.divergence?'#ef4444':'#00d09c'},
                  {l:'Volume Spike',v:v.unusualSpikes?'Yes':'No',c:v.unusualSpikes?'#f59e0b':'#64748b'},
                ].map(({l,v:val,c})=>(
                  <div key={l} style={{textAlign:'center',padding:12,background:'rgba(0,0,0,0.2)',borderRadius:10}}>
                    <div style={{fontSize:10,color:'#64748b',marginBottom:4,textTransform:'uppercase'}}>{l}</div>
                    <div style={{fontWeight:700,color:c,fontSize:15}}>{val}</div>
                  </div>
                ))}
              </div>
              {v.description&&(
                <p style={{color:'#94a3b8',lineHeight:1.7,fontSize:13,margin:0}}>{v.description}</p>
              )}
            </div>
          );
        })()}

        {/* ── SUMMARY TAB ── */}
        {tab==='summary'&&(
          <div style={{display:'grid',gap:12}}>
            <div style={{background:'#111827',border:'1px solid #1e2d45',borderRadius:12,padding:20}}>
              <h3 style={{margin:'0 0 10px',fontSize:13,color:'#64748b',textTransform:'uppercase',letterSpacing:'1px'}}>
                AI Analysis Summary
              </h3>
              <p style={{color:'#94a3b8',lineHeight:1.8,fontSize:14,margin:0}}>{result.summary}</p>
            </div>
            <div style={{display:'grid',gridTemplateColumns:'1fr 1fr',gap:12}}>
              <div style={{background:'#111827',border:'1px solid #1e2d45',borderRadius:12,padding:14}}>
                <h4 style={{margin:'0 0 10px',color:'#ef4444',fontSize:13}}>⚠️ Key Risks</h4>
                {(result.keyRisks||[]).map((r,i)=>(
                  <div key={i} style={{display:'flex',gap:8,padding:'6px 0',
                    borderBottom:'1px solid #1a2235',fontSize:13}}>
                    <span style={{color:'#ef4444',flexShrink:0}}>•</span>
                    <span style={{color:'#94a3b8'}}>{r}</span>
                  </div>
                ))}
              </div>
              <div style={{background:'#111827',border:'1px solid #1e2d45',borderRadius:12,padding:14}}>
                <h4 style={{margin:'0 0 10px',color:'#00d09c',fontSize:13}}>✅ Key Opportunities</h4>
                {(result.keyOpportunities||[]).map((o,i)=>(
                  <div key={i} style={{display:'flex',gap:8,padding:'6px 0',
                    borderBottom:'1px solid #1a2235',fontSize:13}}>
                    <span style={{color:'#00d09c',flexShrink:0}}>•</span>
                    <span style={{color:'#94a3b8'}}>{o}</span>
                  </div>
                ))}
              </div>
            </div>
            <p style={{color:'#475569',fontSize:11,textAlign:'center',margin:0}}>
              ⚠️ For educational purposes only. Not financial advice.
            </p>
          </div>
        )}

      </div>)}
    </div>
  );
}