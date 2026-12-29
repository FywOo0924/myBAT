"use strict";

const $ = id => document.getElementById(id);
const state = {matches:[],detail:null,units:[],timeline:{deaths:[],objectives:[]},opening:{summaries:[],purchases:[]},engagements:[],roi:[],positions:[],t:0,playing:false,timer:null,mapImage:null,requestId:0};
const colors = {0:"#55b8ff",1:"#ff6b6b"};
const fmtTime = seconds => {const sign=seconds<0?"-":"";const v=Math.abs(seconds);return `${sign}${String(Math.floor(v/60)).padStart(2,"0")}:${String(Math.floor(v%60)).padStart(2,"0")}`};
const fmt = value => value===null||value===undefined?"—":Number(value).toLocaleString(undefined,{maximumFractionDigits:1});
async function api(path){const r=await fetch(path);if(!r.ok)throw new Error(`${r.status} ${await r.text()}`);return r.json()}
function error(message){$("error").hidden=!message;$("error").textContent=message||""}
function selectedPlayer(){return $("playerSelect").value?Number($("playerSelect").value):null}
function teamOf(playerId){const p=state.detail?.players.find(x=>x.player_id===playerId);return p?p.team_id:null}

async function init(){
  try{
    const health=await api("/api/health");$("health").textContent=`本地就绪 · 字典 ${health.catalog_version||"未接入"}`;
    state.matches=await api("/api/matches");
    $("matchSelect").innerHTML=state.matches.map(m=>`<option value="${m.fight_id}">#${m.fight_id} · ${m.map_name||m.map_scene} · ${m.client_version}</option>`).join("");
    if(state.matches.length)await loadMatch(state.matches[0].fight_id);else error("数据库中还没有回放，请先使用 CLI import。");
  }catch(e){error(String(e))}
}

async function loadMatch(fightId){
  const request=++state.requestId;error("");stopPlay();
  const [detail,units,timeline,opening,engagements,roi]=await Promise.all([
    api(`/api/matches/${fightId}`),api(`/api/matches/${fightId}/units`),api(`/api/matches/${fightId}/timeline`),
    api(`/api/matches/${fightId}/opening`),api(`/api/matches/${fightId}/engagements`),api(`/api/matches/${fightId}/roi`)
  ]);
  if(request!==state.requestId)return;
  state.detail=detail;state.units=units;state.timeline=timeline;state.opening=opening;state.engagements=engagements;state.roi=roi;state.t=0;
  $("playerSelect").innerHTML='<option value="">全部玩家</option>'+detail.players.map(p=>`<option value="${p.player_id}">[${p.team_id===0?"Alpha":"Bravo"}] ${escapeHtml(p.name)}</option>`).join("");
  const slider=$("timeSlider");slider.max=detail.match.duration_s;slider.value=0;
  renderSummary();renderPlayers();renderZero();renderOpening();renderEngagements();renderROI();loadMap();await updatePositions();drawAll();
}

function renderSummary(){
  const m=state.detail.match,s=state.detail.semantic;
  const cards=[["对局",`#${m.fight_id}`],["地图",m.map_name||m.map_scene],["时长",fmtTime(m.duration_s)],["单位 / 击杀",`${s.entities?state.units.length:state.units.length} / ${state.timeline.deaths.length}`],["语义样本",fmt(s.positions)]];
  $("cards").innerHTML=cards.map(([label,value])=>`<div class="card"><span>${label}</span><strong>${escapeHtml(String(value))}</strong></div>`).join("");
}
function renderPlayers(){
  const selected=selectedPlayer();
  $("playerRows").innerHTML=state.detail.players.map(p=>`<tr class="${p.player_id===selected?"selected":""}"><td>${escapeHtml(p.name)}</td><td class="${p.team_id===0?"alpha":"bravo"}">${p.team_id===0?"Alpha":"Bravo"}</td><td>${p.spec_names.map(escapeHtml).join(" + ")}</td><td>${p.destruction} / ${p.losses}</td><td>${fmt(p.damage_dealt)}</td><td>${fmt(p.supply_used)}</td><td>${fmt(p.elo_before)} → ${fmt(p.elo_after)}</td></tr>`).join("");
}
function renderZero(){
  const zero=state.units.filter(u=>u.is_zero_value_death);
  $("zeroList").innerHTML=zero.length?zero.map(u=>`<div class="zero-item" data-time="${u.death_s??0}"><div><strong>${escapeHtml(u.name)}</strong><br><small>#${u.net_id} · 存活 ${fmt(u.survival_s)}s · 伤害 ${fmt(u.damage_dealt)}</small></div><div class="zero-cost">${u.base_cost} 分<br><small>${fmtTime(u.death_s||0)}</small></div></div>`).join(""):'<div class="empty">当前视角没有符合默认阈值的单位</div>';
  document.querySelectorAll(".zero-item").forEach(el=>el.onclick=()=>seek(Number(el.dataset.time)));
}

function playerName(id){const p=state.detail.players.find(x=>x.player_id===id);return p?p.name:`#${id}`}
function renderOpening(){
  $("openingSummary").innerHTML=state.opening.summaries.map(s=>{const air=s.air_tax;return `<span class="chip"><strong>${escapeHtml(playerName(s.player_id))}</strong> · ${s.total_cost} 分 · ${s.style_tags.map(escapeHtml).join(", ")||"未打标"} · 空军交换 ${air.net_exchange>=0?"+":""}${air.net_exchange}</span>`}).join("")||'<span class="empty">尚未运行 tactics 分析</span>';
  $("openingRows").innerHTML=state.opening.purchases.map(p=>`<tr><td>${fmtTime(p.command_s)}</td><td>${escapeHtml(playerName(p.player_id))}</td><td>${escapeHtml(p.unit_name)}</td><td>${escapeHtml(p.category)} / ${escapeHtml(p.role)}</td><td>${p.cost}</td><td>${p.spawn_s===null?"—":fmtTime(p.spawn_s)}</td><td class="method">${escapeHtml(p.cost_source)}</td></tr>`).join("");
}
function renderEngagements(){
  $("engagementRows").innerHTML=state.engagements.slice(0,30).map(e=>{const alpha=e.teams.find(t=>t.team===0),bravo=e.teams.find(t=>t.team===1),al=alpha?.lost_value||0,bl=bravo?.lost_value||0,net=bl-al;return `<tr class="clickable" data-time="${(e.start_s+e.end_s)/2}"><td>${fmtTime(e.start_s)}</td><td>${e.nearest_objective||"—"}</td><td>${e.event_count}</td><td>${fmt(al)}</td><td>${fmt(bl)}</td><td class="${net>=0?"positive":"negative"}">${net>=0?"+":""}${fmt(net)}</td><td>${fmt(e.supply_burned_kg)}</td><td>${e.objective_flipped_to===null?"—":e.objective_flipped_to===0?"Alpha":"Bravo"}</td></tr>`}).join("")||'<tr><td colspan="8" class="empty">尚未运行 tactics 分析</td></tr>';
  document.querySelectorAll("#engagementRows .clickable").forEach(el=>el.onclick=()=>seek(Number(el.dataset.time)));
}
function renderROI(){
  $("roiRows").innerHTML=state.roi.slice(0,40).map(u=>`<tr><td>${escapeHtml(u.name)}<br><small>#${u.net_id}</small></td><td>${u.cost} / ${fmt(u.net_investment)}</td><td>${fmt(u.estimated_damage_value)}</td><td>${u.estimated_economic_roi===null?"—":fmt(u.estimated_economic_roi)}</td><td>${u.direct_economic_roi===null?"—":fmt(u.direct_economic_roi)}</td><td>${Math.round(u.attribution_coverage*100)}%</td><td>${u.kill_count} / ${u.kill_value}</td><td class="method">${u.warnings.map(escapeHtml).join("<br>")||"直接归因"}</td></tr>`).join("")||'<tr><td colspan="8" class="empty">尚未运行 tactics 分析</td></tr>';
}

function loadMap(){
  state.mapImage=null;
  const info=state.detail.map;if(!info)return;
  const image=new Image();image.onload=()=>{state.mapImage=image;drawMap()};image.src=info.minimap_url;
}
function mapTransform(canvas){
  const info=state.detail.map,b=info.bounds,w=b.xmax-b.xmin,h=b.zmax-b.zmin;
  return {x:value=>(value-b.xmin)/w*canvas.width,z:value=>(value-b.zmin)/h*canvas.height};
}
function prepareCanvas(canvas,ratio=1){
  const dpr=window.devicePixelRatio||1,width=Math.max(300,canvas.clientWidth),height=Math.max(100,width/ratio);
  if(canvas.width!==Math.round(width*dpr)||canvas.height!==Math.round(height*dpr)){canvas.width=Math.round(width*dpr);canvas.height=Math.round(height*dpr)}
  return canvas.getContext("2d");
}
function currentObjectiveOwners(){
  const owners={};for(const e of state.timeline.objectives)if(e.battle_s<=state.t)owners[e.zone_id]=e.owner_team;return owners;
}
function drawMap(){
  if(!state.detail?.map)return;
  const canvas=$("mapCanvas"),info=state.detail.map,size=info.size||[9000,9000],ctx=prepareCanvas(canvas,size[0]/size[1]);
  ctx.clearRect(0,0,canvas.width,canvas.height);
  if(state.mapImage)ctx.drawImage(state.mapImage,0,0,canvas.width,canvas.height);else{ctx.fillStyle="#071015";ctx.fillRect(0,0,canvas.width,canvas.height)}
  const tr=mapTransform(canvas),owners=currentObjectiveOwners();
  ctx.lineWidth=Math.max(1.5,canvas.width/600);
  for(const zone of info.objectives){
    ctx.beginPath();zone.outline.forEach((p,i)=>{const x=tr.x(p[0]),y=tr.z(p[1]);if(i===0)ctx.moveTo(x,y);else ctx.lineTo(x,y)});ctx.closePath();
    const color=colors[owners[zone.uid]]||"#b4bec5";ctx.strokeStyle=color;ctx.globalAlpha=.85;ctx.stroke();ctx.globalAlpha=.12;ctx.fillStyle=color;ctx.fill();ctx.globalAlpha=1;
    const center=zone.outline.reduce((a,p)=>[a[0]+p[0]/zone.outline.length,a[1]+p[1]/zone.outline.length],[0,0]);
    ctx.fillStyle="#fff";ctx.font=`bold ${Math.max(13,canvas.width/55)}px system-ui`;ctx.textAlign="center";ctx.fillText(zone.name,tr.x(center[0]),tr.z(center[1]));
  }
  const radius=Math.max(3,canvas.width/230);
  for(const p of state.positions){
    const x=tr.x(p.map_x),y=tr.z(p.map_z);if(x<0||y<0||x>canvas.width||y>canvas.height)continue;
    ctx.beginPath();ctx.arc(x,y,radius,0,Math.PI*2);ctx.fillStyle=colors[p.team_id]||"#ddd";ctx.fill();
    if(p.owner_player_id===selectedPlayer()){ctx.strokeStyle="#fff";ctx.lineWidth=2;ctx.stroke()}
  }
  for(const d of state.timeline.deaths){
    if(d.map_x===null||d.map_z===null||d.battle_s>state.t||d.battle_s<state.t-20)continue;
    const x=tr.x(d.map_x),y=tr.z(d.map_z),r=radius*1.5;ctx.strokeStyle=colors[d.victim_team]||"#fff";ctx.lineWidth=d.victim_player_id===selectedPlayer()?4:2;
    ctx.beginPath();ctx.moveTo(x-r,y-r);ctx.lineTo(x+r,y+r);ctx.moveTo(x+r,y-r);ctx.lineTo(x-r,y+r);ctx.stroke();
  }
}

function drawTimeline(){
  const canvas=$("timelineCanvas"),ctx=prepareCanvas(canvas,8),w=canvas.width,h=canvas.height,duration=state.detail?.match.duration_s||1;
  ctx.fillStyle="#0b141a";ctx.fillRect(0,0,w,h);const x=t=>(t+60)/(duration+60)*w;
  ctx.strokeStyle="#263640";ctx.beginPath();ctx.moveTo(0,h/2);ctx.lineTo(w,h/2);ctx.stroke();
  for(const d of state.timeline.deaths){const team=d.victim_team;ctx.strokeStyle=colors[team]||"#aaa";ctx.globalAlpha=d.victim_player_id===selectedPlayer()?1:.45;ctx.beginPath();ctx.moveTo(x(d.battle_s),h*.18);ctx.lineTo(x(d.battle_s),h*.82);ctx.stroke()}
  ctx.globalAlpha=1;for(const o of state.timeline.objectives){ctx.fillStyle=colors[o.owner_team]||"#ddd";ctx.fillRect(x(o.battle_s)-2,h*.44,4,h*.12)}
  ctx.fillStyle="#a6e22e";ctx.fillRect(x(state.t)-2,0,4,h);ctx.fillStyle="#b7c6ce";ctx.font=`${Math.max(11,w/100)}px system-ui`;ctx.textAlign="left";ctx.fillText("部署 -60s",5,18);ctx.textAlign="right";ctx.fillText(fmtTime(duration),w-5,18);
}

async function updatePositions(){
  if(!state.detail)return;const player=selectedPlayer(),query=new URLSearchParams({t:state.t});if(player!==null)query.set("player_id",player);
  const data=await api(`/api/matches/${state.detail.match.fight_id}/positions?${query}`);state.positions=data.positions;
}
function drawAll(){drawMap();drawTimeline();$("timeLabel").textContent=fmtTime(state.t);$("timeSlider").value=state.t}
let positionDebounce=null;
function seek(t){state.t=Math.max(-60,Math.min(Number(state.detail.match.duration_s),t));drawAll();clearTimeout(positionDebounce);positionDebounce=setTimeout(()=>updatePositions().then(drawMap).catch(e=>error(String(e))),80)}
function stopPlay(){state.playing=false;clearInterval(state.timer);$("playBtn").textContent="▶ 播放"}
function escapeHtml(value){return String(value).replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]))}

$("matchSelect").onchange=e=>loadMatch(Number(e.target.value)).catch(e=>error(String(e)));
$("playerSelect").onchange=async()=>{const id=state.detail.match.fight_id,p=selectedPlayer(),query=p===null?"":`?player_id=${p}`;[state.units,state.opening,state.roi]=await Promise.all([api(`/api/matches/${id}/units${query}`),api(`/api/matches/${id}/opening${query}`),api(`/api/matches/${id}/roi${query}`)]);renderPlayers();renderZero();renderOpening();renderROI();await updatePositions();drawAll()};
$("timeSlider").oninput=e=>seek(Number(e.target.value));
$("playBtn").onclick=()=>{if(state.playing){stopPlay();return}state.playing=true;$("playBtn").textContent="⏸ 暂停";state.timer=setInterval(()=>{if(state.t>=state.detail.match.duration_s){stopPlay();return}seek(state.t+2)},250)};
$("timelineCanvas").onclick=e=>{const rect=e.currentTarget.getBoundingClientRect(),ratio=(e.clientX-rect.left)/rect.width,duration=state.detail.match.duration_s;seek(ratio*(duration+60)-60)};
window.addEventListener("resize",()=>state.detail&&drawAll());
init();
