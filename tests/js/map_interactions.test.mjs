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
      if (!elements.has(id)) elements.set(id, generic());
      return elements.get(id);
    },
    addEventListener() {},
  };
  const context = vm.createContext({
    console, Intl, document,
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
