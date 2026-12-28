import { escapeText, plainText, safeHref } from './text.js?v=20261226';
import {finite,phase,transitFlux,transitFluxQuadratic,relativeFlux,publishedTransitParameters,foldPoints,binFolded,flattenPoints,foldedDepthPpt,inTransit,median} from './photometry.js?v=20261029';
import {findLightcurves,loadLightcurve,relayAddress,hostIdentifiers,identifierLabel,lookupTicByName} from './live-mast.js?v=20261224';
import {searchable} from './transit-search.js?v=20261225';
import {selectEphemeris,describeEphemeris,transitsBetween,propagate} from './ephemeris.js?v=20261017';
const esc=escapeText;
let generation=0,resizeObserver;
async function unpack(url){const r=await fetch(url);if(!r.ok)throw Error(`Data unavailable (${r.status})`);return JSON.parse(await new Response(r.body.pipeThrough(new DecompressionStream('gzip'))).text());}
function download(name,text,type='text/csv'){const u=URL.createObjectURL(new Blob([text],{type})),a=document.createElement('a');a.href=u;a.download=name;a.click();setTimeout(()=>URL.revokeObjectURL(u),1000);}
const nowBjd=()=>Date.now()/86400000+2440587.5;
// The release's chosen ephemeris per object (transit-ephemerides.json.gz), fetched once and
// only when a light curve is on screen. A missing file (older release) just means no extra row.
let releaseEphemerides=null;
function releaseEphemerisFor(objectId){
 releaseEphemerides??=unpack(new URL('../data/transit-ephemerides.json.gz',import.meta.url)).then(a=>new Map((a.rows||[]).map(r=>{const e=Object.fromEntries(a.columns.map((c,i)=>[c,r[i]]));return [e.objectId,{...e,reference:e.reference||e.referenceUrl?{label:e.reference,href:e.referenceUrl}:null,releaseChoice:true}];}))).catch(()=>new Map());
 return releaseEphemerides.then(m=>m.get(objectId)||null);
}
const ALL_LIVE='__all-live';
const sameStar=(a,b)=>!a||!b||String(a).replace(/\D+/g,' ').trim().split(' ').map(Number).join()===String(b).replace(/\D+/g,' ').trim().split(' ').map(Number).join();

// `options.ephemeris`: the release's chosen ephemeris for this object (transit-ephemerides
// artifact), offered first in the fold selector when it is not one of this page's own rows.
export async function mountLightcurves(container,object,records,options={}){
 const revision=++generation;resizeObserver?.disconnect();
 const solutions=records.filter(r=>finite(r.values?.pl_orbper)>0);
 const own=selectEphemeris(records,{referenceBjd:nowBjd()}).candidates;
 const ephemerides=options.ephemeris&&!own.some(e=>e.sourceRecordId===options.ephemeris.sourceRecordId)?[options.ephemeris,...own]:own;
 const ephLabel=e=>`${describeEphemeris(e)}${e.matchedVia?' (TOI matched by TIC and period)':''}${e.releaseChoice?' · release choice':''} · P ${e.periodDays} d`;
 const ids=hostIdentifiers(object,records),hasPosition=Number.isFinite(object.raDeg)&&Number.isFinite(object.decDeg);
 container.innerHTML=`<div class="section-heading"><div><p class="eyebrow">Observe · compare · model</p><h2>Light curves &amp; measurements</h2></div></div><p>Inspect measured brightness over time, align repeating signals, and compare an adjustable transit model. Measurements remain linked to their original source.</p>
 <div class="curve-toolbar"><label>Published parameter row<select id="lc-solution"><option value="">Custom exploratory parameters</option>${solutions.map((r,i)=>`<option value="${i}">${esc(r.sourceId)} · ${esc(r.reference?.label||r.sourceRecordId||i+1)}</option>`).join('')}</select></label><label>View<select id="lc-view"><option value="time">Time</option><option value="phase">Orbital phase</option></select></label><label>Observed filter / station<select id="lc-stream"><option>No photometry loaded</option></select></label><label><input id="lc-model" type="checkbox" disabled> Show calculated model</label></div>
 <div class="curve-parameters">${[['period','Period (days)','','0.000001'],['epoch','Transit epoch (BJD_TDB)','','0.000001'],['ratio','Radius ratio Rp/R★','','.001'],['axis','Scaled orbit a/R★','','.1'],['impact','Impact parameter b','','.01']].map(([id,label,value,step])=>`<label>${label}<input id="lc-${id}" type="number" step="${step}" value="${value}" readonly placeholder="Not reported"></label>`).join('')}</div>
 <p id="lc-parameter-note" class="fineprint">Choose a published row. Missing parameters stay blank; no model is drawn until its inputs are complete.</p>
 <div class="curve-toolbar"><button id="lc-custom" type="button">Explore a custom model</button><label><input id="lc-time-confirm" type="checkbox"> I have checked that the epoch uses BJD_TDB</label></div><p id="lc-model-law" class="fineprint"></p><p id="lc-coverage" class="observation-coverage" role="status">Checking observation coverage…</p><div class="curve-chart"><canvas id="lc-canvas" tabindex="0" aria-label="Observed relative flux and calculated transit model. Use view and range controls to inspect data; a data table is below."></canvas></div><p id="lc-status" role="status">Checking packaged observations…</p>
 <div class="curve-toolbar"><label>Window center<input id="lc-center" type="range" min="0" max="100" value="50"></label><label>Zoom<input id="lc-zoom" type="range" min="1" max="40" value="1"></label><label>Flux center<input id="lc-ycenter" type="number" value="1" step="0.001"></label><label>Flux half-range (blank = auto)<input id="lc-yspan" type="number" min="0.000001" step="0.001" placeholder="Auto: all observations"></label><button id="lc-reset" type="button">Reset view</button><button id="lc-csv" type="button" disabled>Download observations</button><button id="lc-model-csv" type="button" disabled>Download model</button></div>
 <section id="lc-fold" class="curve-fold" aria-labelledby="lc-fold-title" hidden><h3 id="lc-fold-title">Folded on the orbital period</h3>
 <div class="curve-toolbar"><label>Ephemeris (one catalog row)<select id="lc-fold-eph">${ephemerides.map((e,i)=>`<option value="${i}">${esc(ephLabel(e))}</option>`).join('')}</select></label><label>Phase window<select id="lc-fold-window"><option value="auto">Around the transit</option><option value="full">Whole orbit</option></select></label><label><input id="lc-fold-flatten" type="checkbox" checked> Remove slow trends (transits masked)</label></div>
 <p id="lc-fold-summary" class="fineprint"></p><div class="curve-chart"><canvas id="lc-fold-canvas" role="img" aria-label="Measurements folded on the orbital period; the shaded band is the catalog transit duration. The summary above gives the numbers."></canvas></div></section>
 <section id="lc-search" class="curve-fold" aria-labelledby="lc-search-title" hidden><h3 id="lc-search-title">Search for repeating dips</h3>
 <p class="plain-language-summary">Every peak listed here is an <strong>unreviewed candidate signal</strong>, not a planet. No vetting, fit or completeness test has been run, and finding nothing does not show that nothing is there. The search is offered for one TESS 2-minute file at a time, the only kind of data it has been checked on.</p>
 <div class="curve-toolbar"><button id="lc-search-run" type="button">Run box least squares</button><label><input id="lc-search-flatten" type="checkbox"> Remove slow trends first (1-day running median)</label></div>
 <p id="lc-search-status" role="status"></p><div id="lc-search-results"></div></section>
 <details class="source-row"><summary>Scientific assumptions &amp; data provenance</summary><p>The blue points are source observations, normalized to the median of the selected filter and station (each MAST file separately). The gold line is a circular-orbit geometric model with quadratic limb darkening when the host's effective temperature is selected (coefficients of a gray Eddington atmosphere at the band's effective wavelength, an approximation to tabulated model atmospheres), otherwise a uniform disc. It omits dilution, stellar activity, eccentricity, and exposure integration. This is an exploratory overlay, not a fitted solution or a detection test.</p><p>Shaded bands mark the transit windows predicted by one catalog row’s period, mid-transit epoch and duration. The folded view uses that same row; its optional trend removal divides by a running median of the out-of-transit flux, which can distort long or shallow transits.</p><p id="lc-provenance"></p><p>Reported measurement errors do not capture every uncertainty introduced by detrending, stellar variability, or residual systematics. Display reduction is labeled; downloads retain all accepted observations.</p></details>
 <details class="source-row"><summary>Observation table</summary><div class="table-wrap" id="lc-table"></div></details>`;
 const $=id=>container.querySelector('#lc-'+id);
 const datasets=[];let streams=[],points=[],modelRows=[],custom=false,packagedNote='',derivedBlock=null,ldFor=null;
 // Limb-darkening coefficients come from the release's calculated quantities (Track 3b), loaded only with this tab.
 import('./derived.js?v=20261029').then(m=>{ldFor=m.limbDarkeningFor;return m.loadDerived(object.objectId);}).then(b=>{derivedBlock=b;if(revision===generation)draw();}).catch(()=>{});
 const limbDarkening=()=>ldFor&&derivedBlock?ldFor(derivedBlock,selectedStreams()[0]?.label||''):null;
 const model=()=>({period:finite($('period').value),epoch:finite($('epoch').value),ratio:finite($('ratio').value),scaledAxis:finite($('axis').value),impact:finite($('impact').value)});
 const foldEph=()=>ephemerides[Number($('fold-eph').value)]||null;
 const selectedStreams=()=>{const key=$('stream').value;return key===ALL_LIVE?streams.filter(s=>s.live):streams.filter(s=>s.key===key);};

 function draw(){if(revision!==generation)return;const c=$('canvas'),box=c.getBoundingClientRect();if(box.width<1)return;const dpr=Math.min(devicePixelRatio||1,2),w=box.width,h=340;c.width=w*dpr;c.height=h*dpr;const ctx=c.getContext('2d');ctx.scale(dpr,dpr);ctx.fillStyle='#fffdf8';ctx.fillRect(0,0,w,h);const p=model(),phased=$('view').value==='phase',valid=transitFlux(p.epoch,p)!==null&&$('time-confirm').checked;
  $('model').disabled=!valid;if(!valid)$('model').checked=false;
  const canPhase=p.period>0&&p.epoch!==null&&$('time-confirm').checked;
  $('view').querySelector('[value=phase]').disabled=!canPhase;if(phased&&!canPhase){$('view').value='time';draw();return;}
  const mapped=points.map(q=>[phased?phase(q[0],p.period,p.epoch):q[0],q[1],q[2]]).filter(q=>q[0]!==null);
  const domain=mapped.length?[mapped.reduce((a,q)=>Math.min(a,q[0]),Infinity),mapped.reduce((a,q)=>Math.max(a,q[0]),-Infinity)]:phased?[-.5,.5]:[(p.epoch??0)-.15*(p.period||1),(p.epoch??0)+.15*(p.period||1)];
  const extent=Math.max(domain[1]-domain[0],1e-8),span=extent/Number($('zoom').value),mid=domain[0]+extent*Number($('center').value)/100,xmin=mid-span/2,xmax=mid+span/2;
  const visible=mapped.filter(q=>q[0]>=xmin&&q[0]<=xmax);let ymin=visible.reduce((a,q)=>Math.min(a,q[1]-q[2]),$('model').checked?1-(p.ratio||0)**2:1),ymax=visible.reduce((a,q)=>Math.max(a,q[1]+q[2]),1);const pad=Math.max(.002,(ymax-ymin)*.08);ymin-=pad;ymax+=pad;const ycenter=finite($('ycenter').value),yspan=finite($('yspan').value);if(ycenter!==null&&yspan>0){ymin=ycenter-yspan;ymax=ycenter+yspan;}
  const X=x=>58+(x-xmin)/(xmax-xmin)*(w-80),Y=y=>h-42-(y-ymin)/(ymax-ymin)*(h-65);
  const eph=foldEph();let windows=0;
  if(!phased&&eph?.durationHours&&points.length){ctx.fillStyle='rgba(138,90,0,.12)';for(const t of transitsBetween(eph,xmin,xmax)){const a=Math.max(58,X(t.ingressBjd)),b=Math.min(w-22,X(t.egressBjd));if(b>a){ctx.fillRect(a,22,Math.max(1,b-a),h-64);windows+=1;}}}
  ctx.font='12px system-ui';for(let i=0;i<=4;i++){const x=xmin+(xmax-xmin)*i/4,y=ymin+(ymax-ymin)*i/4;ctx.strokeStyle='#e3ddcf';ctx.beginPath();ctx.moveTo(58,Y(y));ctx.lineTo(w-22,Y(y));ctx.stroke();ctx.fillStyle='#4c5650';ctx.fillText(y.toFixed(3),5,Y(y)+4);ctx.fillText(phased?x.toFixed(3):x.toFixed(2),X(x)-23,h-20);}ctx.fillText(phased?'Orbital phase (zero = chosen epoch)':'Time (BJD_TDB)',Math.max(60,w/2-100),h-3);ctx.fillText('Relative flux',58,16);
  ctx.save();ctx.beginPath();ctx.rect(58,22,w-80,h-64);ctx.clip();const stride=Math.max(1,Math.ceil(visible.length/6000));ctx.strokeStyle='#1d6a8555';ctx.fillStyle='#1d6a85';for(let i=0;i<visible.length;i+=stride){const [x,y,e]=visible[i];if(visible.length<1500){ctx.beginPath();ctx.moveTo(X(x),Y(y-e));ctx.lineTo(X(x),Y(y+e));ctx.stroke();}ctx.beginPath();ctx.arc(X(x),Y(y),1.5,0,2*Math.PI);ctx.fill();}
  modelRows=[];const ld=limbDarkening();$('model-law').textContent=ld?`Model: quadratic limb darkening u₁ ${ld.u1}, u₂ ${ld.u2} (${ld.band} band, gray Eddington atmosphere from the host's effective temperature; see Calculated quantities on System & orbit).`:'Model: uniform stellar disc (no host effective temperature is selected, so no limb-darkening coefficients are calculated).';if($('model').checked&&valid){ctx.strokeStyle='#8a5a00';ctx.lineWidth=2;ctx.beginPath();for(let i=0;i<=800;i++){const x=xmin+(xmax-xmin)*i/800,t=phased?p.epoch+x*p.period:x,f=ld?transitFluxQuadratic(t,p,ld.u1,ld.u2):transitFlux(t,p);modelRows.push([t,f]);if(i===0)ctx.moveTo(X(x),Y(f));else ctx.lineTo(X(x),Y(f));}ctx.stroke();}ctx.restore();
  $('status').textContent=`${datasets.length?`${points.length.toLocaleString()} observations in selected stream; ${visible.length.toLocaleString()} in view. ${stride>1?`1 in ${stride} points displayed; export keeps all.`:''}`:'No observed light curve loaded for this record yet. Missing observations do not establish an absence of data.'} ${windows?`Gold bands: ${windows} predicted transit window${windows===1?'':'s'} from ${plainText(describeEphemeris(eph))}.`:''} ${$('model').checked?'Calculated overlay shown; no fit performed.':valid?'Model available; select Show calculated model to add it.':'Model withheld: complete parameters and check the epoch time standard to enable it.'}`.replace(/\s+/g,' ').trim();
  $('model-csv').disabled=!modelRows.length;
 }

 function drawFold(){if(revision!==generation)return;const section=$('fold'),eph=foldEph();section.hidden=!(eph&&points.length);if(section.hidden)return;
  const c=$('fold-canvas'),box=c.getBoundingClientRect();if(box.width<1)return;const dpr=Math.min(devicePixelRatio||1,2),w=box.width,h=300;c.width=w*dpr;c.height=h*dpr;const ctx=c.getContext('2d');ctx.scale(dpr,dpr);ctx.fillStyle='#fffdf8';ctx.fillRect(0,0,w,h);
  const P=eph.periodDays,T0=eph.t0Bjd,dur=eph.durationHours?eph.durationHours/24:null,assumed=dur??3/24;
  let pts=points;if($('fold-flatten').checked)pts=flattenPoints(points,Math.max(3*assumed,.5),t=>inTransit(t,P,T0,assumed,1.6));
  const folded=foldPoints(pts,P,T0),half=$('fold-window').value==='full'?P/2:Math.min(P/2,Math.max(3*assumed,.08));
  const shown=folded.filter(q=>Math.abs(q[0])<=half),bins=binFolded(shown,2*half/Math.min(120,Math.max(30,Math.round(shown.length/40))),half);
  const ys=shown.map(q=>q[1]).sort((a,b)=>a-b),lo=ys.length?ys[Math.floor(ys.length*.005)]:.99,hi=ys.length?ys[Math.ceil(ys.length*.995)-1]:1.01,padY=Math.max(.0015,(hi-lo)*.1),ymin=lo-padY,ymax=hi+padY;
  const X=x=>58+(x+half)/(2*half)*(w-80),Y=y=>h-42-(y-ymin)/(ymax-ymin)*(h-65);
  if(dur){ctx.fillStyle='rgba(138,90,0,.18)';ctx.fillRect(X(-dur/2),22,Math.max(1,X(dur/2)-X(-dur/2)),h-64);}
  ctx.font='12px system-ui';for(let i=0;i<=4;i++){const x=-half+2*half*i/4,y=ymin+(ymax-ymin)*i/4;ctx.strokeStyle='#e3ddcf';ctx.beginPath();ctx.moveTo(58,Y(y));ctx.lineTo(w-22,Y(y));ctx.stroke();ctx.fillStyle='#4c5650';ctx.fillText(y.toFixed(4),2,Y(y)+4);ctx.fillText((x*24).toFixed(1),X(x)-12,h-20);}ctx.fillText('Hours from predicted mid-transit',Math.max(60,w/2-100),h-3);ctx.fillText('Relative flux',58,16);
  ctx.save();ctx.beginPath();ctx.rect(58,22,w-80,h-64);ctx.clip();const stride=Math.max(1,Math.ceil(shown.length/6000));ctx.fillStyle='#1d6a8588';for(let i=0;i<shown.length;i+=stride){ctx.fillRect(X(shown[i][0])-1,Y(shown[i][1])-1,2,2);}
  ctx.fillStyle='#8a5a00';for(const b of bins){ctx.beginPath();ctx.arc(X(b.x),Y(b.y),2.6,0,2*Math.PI);ctx.fill();}ctx.restore();
  const midData=median(points.map(q=>q[0])),sigma=midData===null?null:propagate(eph,midData).sigmaDays,depth=dur?foldedDepthPpt(folded,dur):null;
  $('fold-summary').textContent=`${shown.length.toLocaleString()} of ${folded.length.toLocaleString()} measurements folded on P = ${P} d and T0 = ${T0} BJD_TDB (${plainText(describeEphemeris(eph))}). ${dur?`Gold band: the catalog duration, ${eph.durationHours.toFixed(2)} h.`:'This row reports no duration, so no transit window is drawn.'} ${depth!==null?`Rough observed depth ${depth.toFixed(2)} ppt${eph.depthPpt?` (catalog ${eph.depthPpt} ppt)`:''}.`:''} ${sigma!==null?`Predicted mid-time uncertainty at these dates ±${(sigma*1440).toFixed(sigma*1440<10?1:0)} min.`:'Timing uncertainty not reported for this row.'} Gold dots are binned medians.`.replace(/\s+/g,' ').trim();
 }
 function redraw(){draw();drawFold();}

 function rebuildStreams(){
  streams=[];for(const d of datasets){const groups=new Map();for(const p of d.points){const k=`${p[3]} / ${p[4]}`;if(!groups.has(k))groups.set(k,[]);groups.get(k).push(p);}for(const [label,pts] of groups)streams.push({key:`${d.key}|${label}`,label,unit:d.valueUnit||'mag',points:pts,dataset:d,live:!!d.live});}
  const previous=$('stream').value,live=streams.filter(s=>s.live);
  const options=streams.slice().sort((a,b)=>b.points.length-a.points.length);
  $('stream').innerHTML=(live.length>1?`<option value="${ALL_LIVE}">All loaded MAST files (each normalised separately)</option>`:'')+options.map(s=>`<option value="${esc(s.key)}">${esc(s.label)}</option>`).join('');
  return {previous,options};
 }
 function chooseStream(){resetSearch();const chosen=selectedStreams();$('search').hidden=!searchable(chosen);$('search-flatten').checked=true;points=chosen.flatMap(s=>relativeFlux(s.points,s.unit)).sort((a,b)=>a[0]-b[0]);$('table').innerHTML=`<p>First ${Math.min(200,points.length)} accepted observations; export includes the full stream.</p><table><thead><tr><th>BJD_TDB</th><th>Relative flux</th><th>Instrumental error estimate</th></tr></thead><tbody>${points.slice(0,200).map(p=>`<tr><td>${p[0]}</td><td>${p[1].toFixed(6)}</td><td>${p[2].toFixed(6)}</td></tr>`).join('')}</tbody></table>`;$('csv').disabled=!points.length;redraw();}
 function describeCoverage(){if(!datasets.length)return;const total=datasets.reduce((a,d)=>a+d.pointCount,0);$('coverage').textContent=`Observed photometry · ${datasets.map(d=>d.label?`${d.source}: ${d.label}`:d.source).join('; ')} · ${total.toLocaleString()} accepted measurements. ${datasets.some(d=>d.targetScope==='host-system')?'Host-star light curve shared by this planetary system; individual signals have not been attributed or isolated.':''}`;
  $('provenance').innerHTML=datasets.map(d=>`${safeHref(d.sourceUrl)?`<a href="${safeHref(d.sourceUrl)}" target="_blank" rel="noopener">Original source data${d.label?` (${esc(d.label)})`:''}</a>`:`Original source data${d.label?` (${esc(d.label)})`:''}`} · ${d.pointCount.toLocaleString()} accepted / ${d.rawRowCount.toLocaleString()} rows. Retrieved ${esc(d.retrievedAt)}. Raw SHA-256: <code>${esc(d.rawSha256)}</code>. ${esc(d.qualitySelection)} ${esc(d.uncertaintyNote||'')}`).join('<br>')+(packagedNote?`<br>${esc(packagedNote)}`:'');}
 function useProduct(data,{select=false}={}){const first=!datasets.length;datasets.push(data);const {previous}=rebuildStreams();
  if(select){const live=streams.filter(s=>s.dataset===data);$('stream').value=live[0]?.key||previous;}else if(previous&&[...$('stream').options].some(o=>o.value===previous))$('stream').value=previous;
  describeCoverage();if(first&&solutions.length){$('solution').value='0';$('solution').onchange();}chooseStream();if(first)addReleaseEphemeris();}
 async function addReleaseEphemeris(){const eph=await releaseEphemerisFor(object.objectId);if(revision!==generation||!eph)return;
  let index=ephemerides.findIndex(e=>e.sourceRecordId===eph.sourceRecordId);
  if(index<0){ephemerides.unshift(eph);index=0;}else ephemerides[index]={...ephemerides[index],releaseChoice:true,matchedVia:eph.matchedVia};
  $('fold-eph').innerHTML=ephemerides.map((e,i)=>`<option value="${i}">${esc(ephLabel(e))}</option>`).join('');$('fold-eph').value=String(index);redraw();}

 for(const id of ['view','period','epoch','ratio','axis','impact','model','center','zoom','ycenter','yspan','time-confirm'])$(id).addEventListener('input',draw);
 for(const id of ['fold-eph','fold-window','fold-flatten'])$(id).addEventListener('input',redraw);
 $('reset').onclick=()=>{$('zoom').value=1;$('center').value=50;$('yspan').value='';$('ycenter').value=1;draw();};$('stream').onchange=chooseStream;

 // TESS / Kepler / K2 light curves from MAST on request (fetched now, not stored), found by
 // the host star's TIC / KIC / EPIC number, or by position when no identifier is known.
 function offerLive(){if(!hasPosition&&!ids.tic.length&&!ids.kic.length&&!ids.epic.length)return;const box=document.createElement('div');box.className='curve-toolbar live-mast';box.id='lc-live';
  const known=identifierLabel(ids);
  box.innerHTML=`<button type="button" id="lc-live-search">Find TESS / Kepler / K2 light curves at MAST</button><p id="lc-live-note" class="fineprint" role="status">${known?`Searches MAST for ${esc(known)} (the host star’s catalog identifier${ids.tic.length+ids.kic.length+ids.epic.length>1?'s':''}).`:'Searches MAST within 5″ of the catalog position.'} Files are fetched in your browser through the site’s relay when you ask; nothing is stored by WorldsIndex.</p>`;
  $('coverage').after(box);
  $('live-search').onclick=async()=>{const note=$('live-note'),button=$('live-search');button.disabled=true;note.textContent='Searching MAST…';
   try{let search=ids,via='';
    if(!ids.tic.length&&!ids.kic.length&&!ids.epic.length&&object.identityState==='CANONICAL'){const tic=await lookupTicByName(object.name,await relayAddress()).catch(()=>null);if(revision!==generation)return;if(tic){search={tic:[tic],kic:[],epic:[]};via=', from the NASA Exoplanet Archive';}}
    const found=await findLightcurves({ids:search,ra:object.raDeg,dec:object.decDeg});if(revision!==generation)return;
    const label=identifierLabel(search);
    if(!found.products.length){note.textContent=`MAST has no TESS, Kepler or K2 light-curve file ${label?`for ${label}${via}`:''}${label&&hasPosition?' or ':''}${hasPosition?'within 5″ of the catalog position':''}. Other pipelines and missions may still have data.`;button.disabled=false;return;}
    const several=found.targets.length>1,products=found.products,groups=[...new Set(products.map(p=>p.group))];
    box.innerHTML=`<label>Sector, quarter or campaign<select id="lc-live-product">${groups.map(g=>`<optgroup label="${esc(g)}">${products.map((p,i)=>p.group===g?`<option value="${i}">${esc(p.label)}${several?` · ${esc(p.target)}`:''}</option>`:'').join('')}</optgroup>`).join('')}</select></label><label>Quality flags<select id="lc-live-quality"><option value="default">Drop flagged problem cadences (recommended)</option><option value="strict">Strict: keep only QUALITY = 0</option></select></label><button type="button" id="lc-live-load">Load from MAST</button><p id="lc-live-note" class="fineprint" role="status"></p>`;
    const status=`${products.length} light-curve file${products.length>1?'s':''} at MAST, found ${found.searchedBy==='identifier'?`by identifier (${label}${via})`:'within 5″ of the catalog position'}.${several?` They belong to ${found.targets.length} different stars (${found.targets.join(', ')}); check the identifier before loading.`:''} Each file is fetched when you load it and discarded when you leave.`;
    $('live-note').textContent=status;
    $('live-load').onclick=async()=>{const n=$('live-note'),b=$('live-load'),product=products[Number($('live-product').value)],quality=$('live-quality').value;const key=`${product.uri}#${quality}`;
     const existing=datasets.find(d=>d.key===key);if(existing){const s=streams.find(x=>x.dataset===existing);if(s){$('stream').value=s.key;chooseStream();}n.textContent=`${product.label} is already loaded; it is now the selected stream.`;return;}
     b.disabled=true;n.textContent=`Downloading ${product.label} from MAST…`;
     try{const data=await loadLightcurve(product,await relayAddress(),{quality});if(revision!==generation)return;data.key=key;useProduct(data,{select:true});
      n.textContent=`Loaded ${product.label}${data.sequence!==null&&data.sequence!==undefined?` (file header: ${product.mission==='TESS'?'sector':product.mission==='K2'?'campaign':'quarter'} ${data.sequence}${data.target?`, ${data.target}`:''})`:''}: ${data.pointCount.toLocaleString()} measurements kept, ${data.droppedQuality.toLocaleString()} quality-flagged and ${data.droppedMissing.toLocaleString()} empty rows left out.${sameStar(product.target,data.target)?'':` Note: the file header names ${data.target}, not ${product.target}; check that this is the host star.`} Choose another file to add it.`;}
     catch(error){n.textContent=`Could not load ${product.label}: ${error.message}.`;}finally{b.disabled=false;}};
   }catch(error){note.textContent=`MAST search unavailable: ${error.message}.`;button.disabled=false;}};}

 // Box least squares on the selected stream, in a worker so the page stays usable.
 let worker=null;
 function resetSearch(){worker?.terminate();worker=null;$('search-run').disabled=false;$('search-status').textContent='';$('search-results').innerHTML='';}
 $('search-flatten').addEventListener('input',resetSearch);
 $('search-run').onclick=()=>{resetSearch();if(!points.length||!searchable(selectedStreams()))return;const input=$('search-flatten').checked?flattenPoints(points,1):points;
  $('search-run').disabled=true;$('search-status').textContent='Searching…';
  const mine=worker=new Worker(new URL('./bls-worker.js?v=20261228',import.meta.url),{type:'module'});
  const done=text=>{mine.terminate();if(worker!==mine)return;worker=null;$('search-run').disabled=false;$('search-status').textContent=text;};
  mine.onerror=()=>done('The search could not run in this browser.');
  mine.onmessage=({data})=>{if(worker!==mine||revision!==generation){mine.terminate();return;}
   if(data.progress!==undefined){$('search-status').textContent=`Searching… ${Math.round(100*data.progress)}%`;return;}
   if(data.error){done(`Search failed: ${data.error}`);return;}
   const r=data.result;
   if(r.state!=='SEARCHED'){done(r.state==='TOO_FEW_POINTS'?'Too few measurements to search (at least 100 are needed).':r.state==='BASELINE_TOO_SHORT'?'The series is too short to search for a repeating signal.':'No dip was found in any trial box.');return;}
   done(`Searched ${r.trialPeriods.toLocaleString()} periods from ${r.minPeriod.toFixed(2)} to ${r.maxPeriod.toFixed(2)} d using ${r.n.toLocaleString()} measurements. Signal detection efficiency (SDE) says how far a peak stands above the rest of this spectrum; it is not a probability. Gaps and correlated noise can raise it.`);
   const smooth=data.smooth?.smooth?`<p class="fineprint" id="lc-search-smooth"><strong>The strongest peak looks like smooth variation, not a dip.</strong> A wave at ${data.smooth.divisor===2?'half':'a third of'} its period (${(r.peaks[0].period/data.smooth.divisor).toFixed(5)} d) describes these measurements better than the box does. Rotation, pulsation and close binary stars look like this.</p>`:'';
   const single=data.single?.single?`<p class="fineprint" id="lc-search-single"><strong>The strongest peak rests on one event.</strong> ${data.single.events<2?'Only one':`One of its ${data.single.events}`} transit window${data.single.events<2?'':'s'} holds ${Math.round(100*data.single.topShare)}% of the drop. A single deep drop (a glitch, a flare's recovery, or one eclipse) can beat a real repeating dip. Look at the folded curve before believing the period.</p>`:'';
   $('search-results').innerHTML=`<p class="fineprint" id="lc-search-caution">A strong peak on a random star is more often a variable star or an eclipsing binary than a planet. <span id="lc-search-noise">What noise alone gives: on 103 TESS stars with no known planet (one 2-minute sector each), the strongest peak had SDE 3.5 at the median and 5.5 at the 95th percentile; 4 of 103 reached 7. Peaks below about 5 are what a quiet star shows.</span></p>${smooth}${single}<div class="table-wrap" tabindex="0" role="region" aria-label="Search results"><table><caption>Unreviewed candidate signals, strongest first</caption><thead><tr><th>Period (d)</th><th>SDE</th><th>Box depth (ppt)</th><th>Box duration (h)</th><th>Mid-dip (BJD_TDB)</th><th>Note</th></tr></thead><tbody>${r.peaks.map(q=>`<tr><td>${q.period.toFixed(5)}</td><td>${q.sde.toFixed(1)}</td><td>${(1000*q.depth).toFixed(2)}</td><td>${(24*q.durationDays).toFixed(1)}</td><td>${q.epoch.toFixed(4)}</td><td>${q.harmonicOf?`Near a harmonic of ${q.harmonicOf.toFixed(5)} d`:'Unreviewed candidate'}</td></tr>`).join('')}</tbody></table></div>`;
  };
  mine.postMessage({points:input});
 };

 function setParameters(values){for(const [key,value] of Object.entries(values))$(key).value=value??'';}
 $('solution').onchange=()=>{const r=solutions[Number($('solution').value)];custom=false;$('model').checked=false;$('time-confirm').checked=false;for(const id of ['period','epoch','ratio','axis','impact'])$(id).readOnly=true;if($('solution').value===''||!r){setParameters({period:null,epoch:null,ratio:null,axis:null,impact:null});$('parameter-note').textContent='Select a published row or choose Explore a custom model.';draw();return;}const values=publishedTransitParameters(r),missing=Object.entries(values).filter(([,v])=>v===null).map(([k])=>k);setParameters(values);$('parameter-note').textContent=`One source row: ${r.sourceId} · ${plainText(r.reference?.label)||r.sourceRecordId}. ${missing.length?'Model withheld. Not reported: '+missing.join(', ')+'.':'All inputs supplied or derived from this row.'} Ratios may be derived from radius and orbit measurements in that same row. No fit performed.`;draw();};
 $('custom').onclick=()=>{custom=true;$('solution').value='';const defaults={period:1,epoch:2450000,ratio:.1,axis:10,impact:0};for(const [key,value] of Object.entries(defaults)){if(finite($(key).value)===null)$(key).value=value;$(key).readOnly=false;}$('model').checked=false;$('time-confirm').checked=false;$('parameter-note').textContent='Custom exploration: editable values may include assumed defaults. They are not a published solution or a fit. Choose and verify your epoch before enabling phase or an overlay.';draw();};

 $('csv').onclick=()=>{const chosen=selectedStreams(),sources=[...new Set(chosen.map(s=>s.dataset))];download(`${object.name}-observations.csv`,sources.map(d=>'# Source: '+d.sourceUrl+'\n# Raw SHA-256: '+d.rawSha256+'\n# Median-normalized '+d.valueColumn+'; '+d.qualitySelection).join('\n')+'\n'+'time_bjd_tdb,relative_flux,reported_flux_error,filter_id,station_id\n'+points.map(p=>p.join(',')).join('\n'));};
 $('model-csv').onclick=()=>download(`${object.name}-exploratory-model.csv`,'# Calculated circular model ('+(limbDarkening()?`quadratic limb darkening u1=${limbDarkening().u1} u2=${limbDarkening().u2}, ${limbDarkening().band} band, gray Eddington atmosphere`:'uniform disc')+'); not fitted\n# '+JSON.stringify({...model(),mode:custom?'CUSTOM_EXPLORATION':'SINGLE_PUBLISHED_ROW',sourceRow:$('solution').value,epochTimeStandardConfirmed:$('time-confirm').checked})+'\ntime_bjd_tdb,model_relative_flux\n'+modelRows.map(p=>p.join(',')).join('\n'));
 resizeObserver=new ResizeObserver(redraw);resizeObserver.observe($('canvas'));resizeObserver.observe($('fold-canvas'));if(solutions.length){$('solution').value='0';$('solution').onchange();}draw();
 try{const response=await fetch(new URL('../data/lightcurves/index.json',import.meta.url));if(!response.ok)throw Error('No observation index');const index=await response.json();if(revision!==generation)return;const normalize=x=>String(x).toLowerCase().replace(/\s+/g,'');const names=[object.name,...(object.aliases||[])].map(normalize);const host=normalize(object.hostName||'');const entry=Object.values(index.entries).find(e=>e.targetScope==='host-system'?host&&host===normalize(e.target):names.includes(normalize(e.target)));
  packagedNote=`Packaged archive: ${Object.keys(index.entries).length} source observation products; ${index.failures.length} currently unavailable. Other targets and missions may not be packaged. Missing data does not mean no observations exist.`;
  if(!entry){$('coverage').textContent='No observed light curve is packaged for this record. You can load TESS, Kepler or K2 light curves from MAST below, or search the original mission archive from Evidence.';offerLive();$('provenance').textContent=packagedNote;draw();return;}
  const data=await unpack(new URL('../data/lightcurves/'+entry.path,import.meta.url));if(revision!==generation)return;data.key=data.key||`packaged:${entry.path}`;data.label=data.label||'';useProduct(data);offerLive();}
 catch(error){if(revision===generation){$('coverage').textContent='Packaged observation file could not be loaded. Reload to retry, or load a light curve from MAST below.';offerLive();$('provenance').textContent='Packaged observation retrieval unavailable; model controls remain local and functional.';draw();}}
}
