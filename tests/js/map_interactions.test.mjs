import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import vm from "node:vm";
import {createRequire} from "node:module";

const require = createRequire(import.meta.url);
const symbols = require("../../ba_analyzer/web/static/map_symbols.js");
const source = fs.readFileSync("ba_analyzer/web/static/app.js", "utf8").replace(/\ninit\(\);\s*$/, "");

function harness() {
  const elements = new Map();
  const calls = [];
  const ctx = new Proxy({}, {
    set(target, property, value) { target[property] = value; return true; },
    get(target, property) {
      if (property === "fill") return () => calls.push({op: "fill", style: target.fillStyle});
      if (property === "stroke") return () => calls.push({op: "stroke", style: target.strokeStyle});
      if (!(property in target)) target[property] = () => {};
      return target[property];
    },
  });
  const canvas = {
    clientWidth: 800, clientHeight: 800, width: 800, height: 800,
    style: {setProperty() {}},
    getBoundingClientRect: () => ({left: 100, top: 50, width: 800, height: 800}),
    getContext: () => ctx,
    addEventListener() {},
  };
  const generic = () => ({textContent: "", innerHTML: "", hidden: false, disabled: false,
    style: {}, setAttribute() {}, addEventListener() {}, value: "0", min: "-60", max: "1820"});
  const document = {
    getElementById(id) {
      if (id === "mapCanvas") return canvas;
      if (!elements.has(id)) elements.set(id, id.startsWith("site") ? {...generic(), value: "", checked: false} : generic());
      return elements.get(id);
    },
    addEventListener() {},
  };
  const context = vm.createContext({
    console, Intl, document, URLSearchParams,
    window: {BAMapSymbols: symbols, devicePixelRatio: 1, addEventListener() {}},
    setTimeout: () => 1, clearTimeout() {}, setInterval: () => 1,
    requestAnimationFrame: () => 42, cancelAnimationFrame() {},
    performance: {now: () => 0},
  });
  vm.runInContext(source, context);
  vm.runInContext("window.__originalDrawMap = drawMap; window.__originalDrawAll = drawAll; drawMap = () => {}; drawAll = () => {};", context);
  return {context, canvas, elements, calls};
}

function evaluate(context, expression) {
  return vm.runInContext(expression, context);
}

test("全图投影与缩放中心保持地图坐标一致", () => {
  const {context} = harness();
  evaluate(context, "state.mapBounds = {xmin:0,xmax:9000,zmin:-9000,zmax:0}; state.mapView={zoom:1,centerX:null,centerZ:null}");
  assert.equal(evaluate(context, "mapProjection(800,800).x(0)"), 0);
  assert.equal(evaluate(context, "mapProjection(800,800).x(9000)"), 800);
  assert.equal(evaluate(context, "mapProjection(800,800).z(-9000)"), 0);
  evaluate(context, "centerMapOn(4500,-4500,2)");
  assert.equal(evaluate(context, "mapProjection(800,800).x(4500)"), 400);
  assert.equal(evaluate(context, "mapProjection(800,800).z(-4500)"), 400);
});

test("滚轮锚点缩放前后，鼠标下的世界坐标保持不变", () => {
  const {context} = harness();
  evaluate(context, "state.mapBounds={xmin:0,xmax:9000,zmin:-9000,zmax:0}; state.mapView={zoom:1,centerX:null,centerZ:null}");
  const before = evaluate(context, "mapProjection(800,800).toWorld(600,200)");
  evaluate(context, "setMapZoom(2, 700, 250)"); // canvas left=100 top=50 -> screen(600,200)
  const after = evaluate(context, "mapProjection(800,800).toWorld(600,200)");
  assert.ok(Math.abs(before.x - after.x) < 1e-8);
  assert.ok(Math.abs(before.z - after.z) < 1e-8);
  assert.equal(evaluate(context, "state.mapView.zoom"), 2);
});

test("缩放范围与全图复位", () => {
  const {context} = harness();
  evaluate(context, "state.mapBounds={xmin:0,xmax:9000,zmin:-9000,zmax:0}; state.mapView={zoom:1,centerX:null,centerZ:null}");
  evaluate(context, "setMapZoom(100)");
  assert.equal(evaluate(context, "state.mapView.zoom"), 8);
  evaluate(context, "setMapZoom(0.01)");
  assert.equal(evaluate(context, "state.mapView.zoom"), 1);
  evaluate(context, "centerMapOn(100,-100,4); resetMapView()");
  assert.equal(evaluate(context, "state.mapView.zoom"), 1);
  assert.equal(evaluate(context, "state.mapView.centerX"), null);
  assert.equal(evaluate(context, "state.mapView.centerZ"), null);
});

test("缩放后单位命中使用同一投影", () => {
  const {context} = harness();
  evaluate(context, `state.mapBounds={xmin:0,xmax:9000,zmin:-9000,zmax:0};
    state.positions=[{net_id:1,map_x:4500,map_z:-4500,name:"Tank",owner_player_id:1}];
    centerMapOn(4500,-4500,2)`);
  const hit = evaluate(context, "mapUnitAt(500,450)"); // canvas(100,50) + center(400,400)
  assert.equal(hit.unit.net_id, 1);
  assert.equal(evaluate(context, "mapUnitAt(510,460)"), null);
});

test("播放按真实时间差与倍率推进，并限制异常长帧", () => {
  const {context} = harness();
  evaluate(context, `state.detail={match:{fight_id:1}}; state.t=10; state.timer=42;
    state.playbackRate=8; state.playbackLast=1900; state.positionTimer=1; state.positionInFlight=false`);
  evaluate(context, "playbackTick(2000)");
  assert.ok(Math.abs(evaluate(context, "state.t") - 10.8) < 1e-9);
  evaluate(context, "state.playbackLast=1000; playbackTick(9000)");
  assert.ok(Math.abs(evaluate(context, "state.t") - 12.8) < 1e-9); // clamp to 0.25s * 8
  evaluate(context, "state.playbackRate=32; state.playbackLast=1900; playbackTick(2000)");
  assert.ok(Math.abs(evaluate(context, "state.t") - 16) < 1e-9);
});

test("兵力快照只高亮采样时刻的单位", () => {
  const {context} = harness();
  evaluate(context, `state.detail={match:{fight_id:1}};
    state.focus={t:10,snapshotOnly:true,members:[7]}; seek(10);`);
  assert.equal(evaluate(context, "state.focus.members[0]"), 7);
  evaluate(context, "seek(11)");
  assert.equal(evaluate(context, "state.focus"), null);
  evaluate(context, `state.t=10; state.focus={t:10,snapshotOnly:true,members:[7]};
    state.timer=42; state.playbackLast=1900; playbackTick(2000);`);
  assert.equal(evaluate(context, "state.focus"), null);
});

test("图例与分类模块一致，并显示 10 名玩家各自颜色", () => {
  const {context, elements} = harness();
  evaluate(context, `state.detail={players:[
    {player_id:1,name:"A1",team_id:0,slot_idx:0},{player_id:2,name:"A2",team_id:0,slot_idx:1},
    {player_id:3,name:"A3",team_id:0,slot_idx:2},{player_id:4,name:"A4",team_id:0,slot_idx:3},
    {player_id:5,name:"A5",team_id:0,slot_idx:4},
    {player_id:6,name:"B1",team_id:1,slot_idx:0},{player_id:7,name:"B2",team_id:1,slot_idx:1},
    {player_id:8,name:"B3",team_id:1,slot_idx:2},{player_id:9,name:"B4",team_id:1,slot_idx:3},
    {player_id:10,name:"B5",team_id:1,slot_idx:4}]};
    state.playerColors=buildPlayerColors(state.detail.players); renderMapLegend();`);
  const html = elements.get("mapLegend").innerHTML;
  for (const label of ["地面部队", "空中单位", "重型防空", "侦察单位", "火力支援", "补给单位", "Alpha 冷色", "Bravo 暖色", "近期阵亡", "A1", "B5"]) {
    assert.ok(html.includes(label), `legend missing ${label}`);
  }
  const colors = evaluate(context, "Array.from(state.playerColors.values())");
  assert.equal(colors.length, 10);
  assert.equal(new Set(colors).size, 10);
  for (const color of colors) assert.ok(html.includes(color), `legend missing ${color}`);
  for (const label of ["地面部队", "空中单位", "重型防空", "侦察单位", "火力支援", "补给单位"]) {
    assert.ok(html.includes(label), `shape legend missing ${label}`);
  }
});

test("地图按职责画形状、按玩家填颜色", () => {
  const {context, canvas, calls} = harness();
  evaluate(context, `state.mapBounds={xmin:0,xmax:9000,zmin:-9000,zmax:0};
    state.mapView={zoom:1,centerX:null,centerZ:null}; state.mapImage=null;
    state.detail={map:{objectives:[]}}; state.timeline={deaths:[],objectives:[]}; state.focus=null;
    state.playerColors=new Map([[42,"#4de1d0"]]);
    state.positions=[{net_id:1,owner_player_id:42,team_id:0,map_x:4500,map_z:-4500,
      name:"Fighter",category:"Air",role:"Fighter",type:"Plane"}];`);
  evaluate(context, `window.__shapes=[];
    const original=window.BAMapSymbols.traceSymbol;
    window.BAMapSymbols=Object.assign({},window.BAMapSymbols,{traceSymbol(ctx,shape,x,y,r){window.__shapes.push(shape); return original(ctx,shape,x,y,r);}});`);
  evaluate(context, "drawMap = window.__originalDrawMap; drawMap();");
  assert.deepEqual(Array.from(evaluate(context, "window.__shapes")), ["air"]);
  const filled = calls.find(call => call.op === "fill");
  assert.ok(filled, "should fill unit");
  assert.equal(filled.style, "#4de1d0");
  assert.ok(canvas.width > 0);
});

test("补给热图按地图比例绘制，定位网格后关闭会清除标记", () => {
  const {context} = harness();
  evaluate(context, `state.detail={match:{fight_id:1}}; state.t=15;
    $("mapPanel").scrollIntoView=()=>{};
    state.mapBounds={xmin:0,xmax:1000,zmin:-1000,zmax:0};
    state.supplies={hotspots:{cell_m:250,cells:[
      {center_x:375,center_z:-625,site_count:4,match_count:2,explosion_count:1}]}};
    window.boxes=[];
    drawSupplyGrid({fillRect(...args){window.boxes.push(args)}, strokeRect(){}},
      mapProjection(800,800),state.supplies.hotspots);
    navigateAction("supply-cell", "0")`);
  assert.deepEqual(Array.from(evaluate(context, "window.boxes[0]")), [200,200,200,200]);
  assert.ok(evaluate(context, "state.showSupplies && state.focus.supplyCell && state.t===15"));
  evaluate(context, '$("supplyToggle").onclick()');
  assert.ok(evaluate(context, "!state.showSupplies && !state.focus"));
});

test("爆炸定位使用开战时间与 BAX 坐标，移动时间后清除半径", () => {
  const {context} = harness();
  evaluate(context, `state.detail={match:{fight_id:1}}; $("mapPanel").scrollIntoView=()=>{};
    state.supplies={audit:{radius_m:100,events:[
      {net_id:77,battle_s:610.25,x:410,map_z:-280}]}};
    showSupplyGrid(true); navigateAction("supply-event","0")`);
  assert.ok(evaluate(context, "!state.showSupplies && state.t===610.25 && state.focus.point.z===-280"));
  assert.equal(evaluate(context, "state.focus.radius_m"), 100);
  evaluate(context, "seek(609)");
  assert.equal(evaluate(context, "state.focus"), null);
});

test("底图缺失时，补给网格先于单位到达仍可定位并扩展视野", () => {
  const {context} = harness();
  evaluate(context, `state.supplies={hotspots:{cell_m:250,cells:[{center_x:125,center_z:-125}]}}`);
  assert.ok(evaluate(context, "mapLimits().xmin <= 0 && mapLimits().zmin <= -250"));
  evaluate(context, "state.positions=[{map_x:1500,map_z:-900}]");
  assert.ok(evaluate(context, "mapLimits().xmax > 1500 && mapLimits().xmin < 0"));
});

test("出兵节奏随视角切换，柱形、末窗和单位均按开战秒跳转", () => {
  const {context} = harness();
  evaluate(context, `const report = {all: {tempo:{bin_s:60,points_by_bin:[100,200]}},
    players:{"7":{tempo:{periods:[{end_s:900.001,window_s:120,
      window_units:[{net_id:15,spawn_s:828.5}]}]}}}};
    state.detail={match:{fight_id:1},analysis:{diagnostics:{economy:report}}};
    $("mapPanel").scrollIntoView=()=>{};
    navigateAction("tempo-bin","1")`);
  assert.equal(evaluate(context, "state.t"), 60);
  evaluate(context, 'state.player=7; navigateAction("tempo-window","0")');
  assert.equal(evaluate(context, "state.t"), 780.001);
  evaluate(context, 'navigateAction("tempo-unit","0-0")');
  assert.equal(evaluate(context, "state.t"), 828.5);
  assert.equal(evaluate(context, "state.focus.members[0]"), 15);
});

test("历史阵地支持证据定位、清理焦点与补给热图互斥", () => {
  const {context} = harness();
  evaluate(context, `state.detail={match:{fight_id:1}};
    $("mapPanel").scrollIntoView=()=>{};
    state.siteGrid={kind:"sam",cells:[{center_x:125,center_z:-125,match_count:1,site_count:1,
      evidence:[{net_id:88,unit_name:"Unit",fight_id:1,battle_s:175.04,x:77,map_z:-90}]}]};
    navigateAction("site-cell","0")`);
  assert.equal(evaluate(context, "state.focus.point.x"), 125);
  evaluate(context, 'navigateAction("site-evidence","0-0")');
  assert.equal(evaluate(context, "state.t"), 175.04);
  assert.equal(evaluate(context, "state.focus.point.z"), -90);
  assert.equal(evaluate(context, "state.focus.members[0]"), 88);
  evaluate(context, "showSupplyGrid(true)");
  assert.ok(evaluate(context, "state.showSupplies && !state.siteGrid && !state.focus"));
});

test("切换阵地类型时忽略过期请求", async () => {
  const {context} = harness();
  await evaluate(context, `(async () => {
    state.detail={match:{fight_id:1},map:{bounds:{}}};
    $("siteKind").value="sam"; $("siteTeam").value="";
    let resolve;
    api=()=>new Promise(done=>{resolve=done});
    const pending=loadSites();
    $("siteKind").value="";
    await loadSites();
    resolve({kind:"sam",cells:[],site_count:0,match_count:1});
    await pending;
  })()`);
  assert.equal(evaluate(context, "state.siteGrid"), null);
  assert.equal(evaluate(context, '$("siteSummary").textContent'), "");
});

test("阵地条件保留编号 0，未知 ELO 排除数值范围，清空后保留图层", async () => {
  const {context} = harness();
  await evaluate(context, `(async () => {
    state.detail={match:{fight_id:3}};
    api=async url=>{
      window.lastQuery=url;
      return {kind:"supply",site_count:0,match_count:2,matched_match_count:0,
        missing_matches:0,cell_m:250,cells:[],diagnostics:{}};
    };
    $("siteKind").value="supply"; $("siteTeam").value="0"; $("sitePhase").value="0";
    $("siteControl").value="even"; $("siteMin").value="0"; $("siteMax").value="1500";
    await loadSites();
  })()`);
  assert.equal(evaluate(context, "window.lastQuery"),
    "/api/matches/3/hotspots?kind=supply&team=0&phase=0&control=even&elo_min=0&elo_max=1500");
  assert.match(evaluate(context, '$("siteResults").innerHTML'), /没有符合条件的点位/);
  await evaluate(context, '$("siteUnknown").checked=true; $("siteUnknown").onchange()');
  assert.equal(evaluate(context, "window.lastQuery"),
    "/api/matches/3/hotspots?kind=supply&team=0&phase=0&control=even&elo_unknown=true");
  await evaluate(context, '$("siteClear").onclick()');
  assert.equal(evaluate(context, "window.lastQuery"), "/api/matches/3/hotspots?kind=supply");
  assert.ok(evaluate(context, '!$("siteMin").disabled && !$("siteUnknown").checked'));
});

test("ELO 区间无效时清除旧网格且忽略在途响应", async () => {
  const {context} = harness();
  await evaluate(context, `(async () => {
    state.detail={match:{fight_id:1}}; $("siteKind").value="artillery";
    let resolve;
    api=()=>new Promise(done=>{resolve=done});
    const pending=loadSites();
    $("siteMin").value="1200"; $("siteMax").value="900";
    await loadSites();
    resolve({kind:"artillery",cells:[],site_count:0,match_count:1});
    await pending;
  })()`);
  assert.match(evaluate(context, '$("siteSummary").textContent'), /上限必须大于下限/);
  assert.ok(evaluate(context, 'state.siteGrid === null && $("siteDetails").hidden'));
});

test("失去控点后地图恢复中立色，重新占领才显示新阵营", () => {
  const {context, calls} = harness();
  evaluate(context, `state.mapBounds={xmin:0,xmax:9000,zmin:-9000,zmax:0};
    state.detail={map:{objectives:[{uid:1,name:"A",outline:[[0,0],[300,0],[0,-300]]}]}};
    state.timeline.objectives=[
      {zone_id:1,battle_s:1,taken:1,owner_team:0},
      {zone_id:1,battle_s:2,taken:0,owner_team:1},
      {zone_id:1,battle_s:3,taken:1,owner_team:1}
    ];
    for (const t of [1,2,3]) { state.t=t; window.__originalDrawMap(); }`);
  assert.deepEqual(calls.filter(call=>call.op==="fill").map(call=>call.style),
    ["#55b8ff","#b4bec5","#ff8585"]);
});

test("反查按我方阵营和点击的地图坐标请求，关闭后忽略在途结果", async () => {
  const {context} = harness();
  await evaluate(context, `(async () => {
    state.detail={match:{fight_id:7},players:[{player_id:11,team_id:1}]};
    state.player=11;
    $("siteKind").value="sight";
    await $("siteKind").onchange();
    let resolve;
    api=url=>new Promise(done=>{window.request=url;resolve=done});
    state.sightPoint={x:4100,z:-530};
    $("sitePhase").value="2";
    const pending=loadSites();
    $("siteKind").value="";
    await loadSites();
    resolve({candidates:[]});
    await pending;
  })()`);
  assert.equal(evaluate(context, "window.request"), "/api/matches/7/sightlines?phase=2&team=1&x=4100&z=-530");
  assert.ok(evaluate(context, '!state.sight && !state.sightPoint && $("siteDetails").hidden'));
});

test("反查从候选和炮位回看原记录，切换候选重置炮位并转义名称", () => {
  const {context} = harness();
  evaluate(context, `state.detail={match:{fight_id:1}};
    $("mapCanvas").scrollIntoView=()=>{};
    $("mapPanel").scrollIntoView=()=>{};
    const gun={net_id:88,unit_name:"<gun>",fight_id:1,battle_s:42,x:777,map_z:-300,kind:"artillery",ammo_name:"<HE>"};
    const target={net_id:45,unit_name:"<target>",fight_id:1,battle_s:75,x:220,map_z:-10,kind:"atgm",
      ammo_name:"<atgm>",los:{status:"unknown"},guns:[gun,{...gun,net_id:99,battle_s:60}]};
    state.sight={diagnostics:{},team:0,candidates:[target,{...target,net_id:46}],terrain:"unavailable"};
    navigateAction("sight-gun","1"); navigateAction("sight-gun-replay","1");`);
  assert.equal(evaluate(context, "state.t"), 60);
  assert.equal(evaluate(context, "state.focus.members[0]"), 99);
  evaluate(context, 'navigateAction("sight-pick","1"); navigateAction("sight-replay","1")');
  assert.equal(evaluate(context, "state.t"), 75);
  assert.equal(evaluate(context, "state.focus.members[0]"), 46);
  assert.equal(evaluate(context, "state.gunIndex"), 0);
  const html = evaluate(context, '$("siteResults").innerHTML');
  assert.match(html, /视线未知/);
  assert.doesNotMatch(html, /<(target|gun|HE|atgm)>/);
});

test("扇区快照定位多边形并清理上一个时刻的单位", () => {
  const {context} = harness();
  evaluate(context, `state.detail={match:{fight_id:1}};
    $("mapPanel").scrollIntoView=()=>{};
    state.positions=[{net_id:3}];
    state.engagement={density:{sectors:[{name:"Hotel",outline:[[0,-1],[0,0],[2,0]],
      snapshots:[{phase:"before",battle_s:97.37,teams:[{unit_net_ids:[1,2]},{unit_net_ids:[4]}]}]}]}};
    navigateAction("sector-snapshot","0-0");`);
  assert.equal(evaluate(context, "state.t"), 97.37);
  assert.equal(evaluate(context, "state.focus.sector.length"), 3);
  assert.equal(evaluate(context, "state.positions.length"), 0);
  assert.deepEqual(Array.from(evaluate(context, "state.focus.members")), [1,2,4]);
  evaluate(context, "seek(100)");
  assert.equal(evaluate(context, "state.focus"), null);
});

test("全场扇区扫描切换对局后忽略旧响应", async () => {
  const {context} = harness();
  await evaluate(context, `(async()=>{
    let resolve;
    api=()=>new Promise(done=>{resolve=done});
    state.detail={match:{fight_id:42}};
    const scan=scanSectors();
    state.detail={match:{fight_id:43}};
    resolve({status:"ready",signals:[{uid:1,name:"A"}]});
    await scan;
  })()`);
  assert.equal(evaluate(context,"state.sectorSignals.length"),0);
});

test("火炮按末发、离开和战报阵亡时刻跳转", () => {
  const {context} = harness();
  evaluate(context, `state.detail={match:{fight_id:1},analysis:{diagnostics:{scoot:{config:{exit_m:30},
    salvos:[{net_id:12,unit_name:"Gun",origin:[150,-700],last_s:10.1,exit_s:9.2,
      exit_point:[120,-700],death_s:90,salvo:2}]}}}};
    state.deathById=new Map([[12,{map_x:800,map_z:-500}]]);
    $("mapPanel").scrollIntoView=()=>{};
    navigateAction("scoot-last","0")`);
  assert.ok(evaluate(context,"state.t===10.1 && state.focus.point.z===-700 && state.focus.radius_m===30"));
  evaluate(context,'navigateAction("scoot-exit","0")');
  assert.ok(evaluate(context,"Math.abs(state.t-19.3)<1e-6 && state.focus.path.length===2 && state.focus.point.x===120"));
  evaluate(context,'navigateAction("scoot-death","0")');
  assert.ok(evaluate(context,"state.t===90 && state.focus.point.x===800 && state.focus.members[0]===12"));
});
