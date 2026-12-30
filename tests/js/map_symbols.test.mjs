import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";

const require = createRequire(import.meta.url);
const here = path.dirname(fileURLToPath(import.meta.url));
const symbolsPath = path.resolve(here, "../../ba_analyzer/web/static/map_symbols.js");
const S = require(symbolsPath);

function hsl(hex) {
  const r = parseInt(hex.slice(1, 3), 16) / 255;
  const g = parseInt(hex.slice(3, 5), 16) / 255;
  const b = parseInt(hex.slice(5, 7), 16) / 255;
  const max = Math.max(r, g, b);
  const min = Math.min(r, g, b);
  const l = (max + min) / 2;
  const d = max - min;
  const s = d === 0 ? 0 : d / (1 - Math.abs(2 * l - 1));
  return { h: 0, s, l };
}

function mockCtx() {
  const calls = [];
  return {
    calls,
    beginPath() { calls.push(["beginPath"]); },
    moveTo(x, y) { calls.push(["moveTo", x, y]); },
    lineTo(x, y) { calls.push(["lineTo", x, y]); },
    arc(x, y, r, a0, a1) { calls.push(["arc", x, y, r, a0, a1]); },
    closePath() { calls.push(["closePath"]); },
    fill() { throw new Error("traceSymbol 不应调用 fill"); },
    stroke() { throw new Error("traceSymbol 不应调用 stroke"); },
  };
}

test("UMD：浏览器普通 script 加载后暴露 window.BAMapSymbols", () => {
  const sandbox = {};
  sandbox.window = sandbox;
  vm.createContext(sandbox);
  const code = fs.readFileSync(symbolsPath, "utf8");
  vm.runInContext(code, sandbox);
  assert.ok(sandbox.window.BAMapSymbols, "window.BAMapSymbols 应存在");
  assert.equal(typeof sandbox.window.BAMapSymbols.classify, "function");
  assert.equal(sandbox.window.BAMapSymbols.classify({ type: "Plane" }), "air");
});

test("导出 API 完整", () => {
  for (const name of ["classify", "categoryInfo", "colorForUnit", "playerColor", "playerPalette", "traceSymbol"]) {
    assert.equal(typeof S[name], "function", name);
  }
  assert.ok(Array.isArray(S.legend));
  assert.ok(S.CATEGORIES && typeof S.CATEGORIES === "object");
});

test("分类：一线地面（圆形）", () => {
  assert.equal(S.classify({ type: "Infantry", category: "Infantry", role: "Line Infantry" }), "ground");
  assert.equal(S.classify({ type: "Vehicle", category: "Combat", role: "Main Battle Tank" }), "ground");
  assert.equal(S.classify({ type: "Infantry", category: "Infantry", role: "MANPADS" }), "ground");
  assert.equal(S.classify({ type: "Vehicle", category: "Combat", role: "IFV" }), "ground");
  assert.equal(S.categoryInfo("ground").shape, "circle");
});

test("分类：飞机/直升机为 air（三角形）", () => {
  assert.equal(S.classify({ type: "Plane", category: "Air", role: "Fighter" }), "air");
  assert.equal(S.classify({ type: "Plane", category: "Recon", role: "UAV/Drone" }), "air");
  assert.equal(S.classify({ type: "Helicopter", category: "Helicopters", role: "Attack Helicopter" }), "air");
  assert.equal(S.classify({ type: "Helicopter", category: "Recon", role: "Scout Helicopter" }), "air");
  assert.equal(S.classify({ type: "Helicopter" }), "air");
  assert.equal(S.classify({ category: "Air" }), "air");
  assert.equal(S.classify({ category: "Helicopters" }), "air");
  assert.equal(S.categoryInfo("air").shape, "triangle");
});

test("分类：重防/远程防空（方形）优先级最高", () => {
  assert.equal(S.classify({ type: "Vehicle", category: "Support", role: "Long-range SAM" }), "heavyAA");
  assert.equal(S.classify({ type: "Vehicle", category: "Support", role: "long_range_sam" }), "heavyAA");
  assert.equal(S.classify({ category: "Support", role: "重型防空" }), "heavyAA");
  // 重防先于 air/supply/recon/support/ground 检查（构造同时触发其它规则的元数据）
  assert.equal(S.classify({ type: "Plane", category: "Air", role: "Long-range SAM" }), "heavyAA");
  assert.equal(S.classify({ type: "Vehicle", category: "Support", role: "Heavy AA" }), "heavyAA");

  const info = S.categoryInfo("heavyAA");
  assert.equal(info.shape, "square");
  assert.match(info.label, /防空/);
});

test("分类：不要把所有 Support 误判为重防", () => {
  assert.equal(S.classify({ type: "Vehicle", category: "Support", role: "Self-Propelled Artillery" }), "support");
  assert.equal(S.classify({ type: "Vehicle", category: "Support", role: "MLRS" }), "support");
  assert.equal(S.classify({ type: "Vehicle", category: "Support", role: "Mortar Carrier" }), "support");
  assert.equal(S.classify({ type: "Vehicle", category: "Support", role: "Ballistic Missile" }), "support");
  assert.equal(S.classify({ type: "Vehicle", category: "Support", role: "SHORAD AA" }), "support");
  assert.notEqual(S.classify({ category: "Support", role: "SHORAD AA" }), "heavyAA");
});

test("分类：侦察（菱形）与职责优先", () => {
  assert.equal(S.classify({ type: "Infantry", category: "Recon", role: "Recon Infantry" }), "recon");
  assert.equal(S.classify({ role: "Snipers", category: "Recon" }), "recon");
  assert.equal(S.classify({ role: "Special Forces", category: "Recon" }), "recon");
  assert.equal(S.classify({ role: "Scout" }), "recon");
  assert.equal(S.categoryInfo("recon").shape, "diamond");
  // 一线战斗职责在 Recon 分类中仍按地面显示
  assert.equal(S.classify({ type: "Vehicle", category: "Recon", role: "Tank Destroyer" }), "ground");
  assert.equal(S.classify({ type: "Vehicle", category: "Recon", role: "APC/Transport" }), "ground");
});

test("分类：支援（六边形）", () => {
  for (const role of ["Self-Propelled Artillery", "Mortar Carrier", "MLRS", "Ballistic Missile"]) {
    assert.equal(S.classify({ type: "Vehicle", category: "Support", role }), "support", role);
  }
  assert.equal(S.classify({ role: "Towed Howitzer" }), "support");
  assert.equal(S.categoryInfo("support").shape, "hexagon");
});

test("分类：补给（专用符号）优先于侦察/支援/地面", () => {
  assert.equal(S.classify({ entity_kind: "Supply" }), "supply");
  assert.equal(S.classify({ entity_kind: "Supply", role: "Recon Infantry", category: "Recon" }), "supply");
  assert.equal(S.classify({ type: "Vehicle", category: "Support", role: "Supply Truck" }), "supply");
  assert.equal(S.classify({ role: "Supply Truck" }), "supply");
  assert.equal(S.categoryInfo("supply").shape, "supply");
});

test("分类：未知保留安全默认", () => {
  assert.equal(S.classify(null), "unknown");
  assert.equal(S.classify(undefined), "unknown");
  assert.equal(S.classify({}), "unknown");
  assert.equal(S.classify({ role: "Mystery Unit" }), "unknown");
  assert.equal(S.classify({ type: "Submarine", category: "Naval" }), "unknown");
  assert.equal(S.classify({ type: "Infantry" }), "ground");
  assert.equal(S.categoryInfo("unknown").shape, "unknown");
  assert.equal(S.categoryInfo({ role: "Mystery" }).key, "unknown");
});

test("分类：已归一化 key 字符串可直接用于查询", () => {
  assert.equal(S.classify("heavyAA"), "heavyAA");
  assert.equal(S.categoryInfo("ground").key, "ground");
  assert.equal(S.classify("Plane"), "air");
});

test("图例覆盖全部七个分类且字段一致", () => {
  const keys = S.legend.map(item => item.key);
  assert.deepEqual([...keys].sort(), [...Object.keys(S.CATEGORIES)].sort());
  assert.equal(keys.length, 7);
  for (const key of ["ground", "air", "heavyAA", "recon", "support", "supply", "unknown"]) {
    assert.ok(keys.includes(key), `图例缺少 ${key}`);
  }
  for (const item of S.legend) {
    assert.ok(item.label && /[\u4e00-\u9fff]/.test(item.label), `${item.key} 缺中文 label`);
    assert.ok(item.description && item.description.length > 4, `${item.key} 缺说明`);
    assert.ok(S.SUPPORTED_SHAPES.includes(item.shape), `${item.key} shape 非法：${item.shape}`);
    assert.equal(item.shape, S.CATEGORIES[item.key].shape, "图例与分类 shape 应一致");
  }
  // 每个分类的 shape 唯一，便于视觉区分
  const shapes = S.legend.map(item => item.shape);
  assert.equal(new Set(shapes).size, shapes.length);
});

test("色板：每队5种共10种玩家颜色，Alpha 冷色 / Bravo 暖色", () => {
  assert.equal(S.PLAYER_COLORS.alpha.length, 5);
  assert.equal(S.PLAYER_COLORS.bravo.length, 5);
  const all = [...S.PLAYER_COLORS.alpha, ...S.PLAYER_COLORS.bravo];
  assert.equal(new Set(all).size, 10, "10 名玩家应有 10 种不同颜色");
  assert.equal(S.TEAM_BASE_COLORS.alpha, "#55b8ff");
  assert.equal(S.TEAM_BASE_COLORS.bravo, "#ff8585");
  for (let index = 0; index < 5; index += 1) {
    assert.equal(S.playerColor(0, index), S.PLAYER_COLORS.alpha[index]);
    assert.equal(S.playerColor(1, index), S.PLAYER_COLORS.bravo[index]);
  }
  for (const hex of S.PLAYER_COLORS.alpha) {
    const r = parseInt(hex.slice(1, 3), 16);
    const b = parseInt(hex.slice(5, 7), 16);
    assert.ok(b > r, `Alpha 应为冷色：${hex}`);
  }
  for (const hex of S.PLAYER_COLORS.bravo) {
    const r = parseInt(hex.slice(1, 3), 16);
    const b = parseInt(hex.slice(5, 7), 16);
    assert.ok(r > b, `Bravo 应为暖色：${hex}`);
  }
});

test("颜色：按玩家序号取色，颜色不再随职责改变", () => {
  const infantry = { type: "Infantry", category: "Infantry", role: "Line Infantry" };
  const plane = { type: "Plane", category: "Air", role: "Fighter" };
  assert.equal(S.colorForUnit(0, infantry, 2), S.playerColor(0, 2));
  assert.equal(S.colorForUnit(0, plane, 2), S.playerColor(0, 2));
  assert.equal(S.colorForUnit(1, infantry, 4), S.playerColor(1, 4));
  assert.equal(S.playerColor(0, 5), S.playerColor(0, 0));
  assert.equal(S.playerPalette(0).length, 5);
  assert.equal(S.playerPalette("nope").length, 1);
});

test("颜色：未知队伍有安全默认且不抛错", () => {
  assert.equal(S.playerColor(99, 0), S.NEUTRAL_COLOR);
  assert.equal(S.playerColor("nope", 2), S.NEUTRAL_COLOR);
  assert.equal(S.colorForUnit(undefined, {}, 0), S.NEUTRAL_COLOR);
  assert.equal(S.colorForUnit(null, null, 0), S.NEUTRAL_COLOR);
  assert.match(S.playerColor(0, 0), /^#[0-9a-f]{6}$/i);
  assert.match(S.NEUTRAL_COLOR, /^#[0-9a-f]{6}$/i);
});

test("traceSymbol：所有形状仅构建路径，不调用 fill/stroke", () => {
  const shapes = [...S.SUPPORTED_SHAPES, "heavyAA", "ground", "air", "recon", "support", "supply", "unknown", "", null, "bogus"];
  for (const shape of shapes) {
    const ctx = mockCtx();
    assert.equal(S.traceSymbol(ctx, shape, 10, 20, 8), true, String(shape));
    assert.equal(ctx.calls[0][0], "beginPath", `${shape} 应先 beginPath`);
    assert.ok(ctx.calls.length > 1, `${shape} 应产生路径指令`);
    for (const call of ctx.calls) {
      for (const arg of call.slice(1)) {
        assert.ok(Number.isFinite(arg), `${shape} 坐标必须有限：${JSON.stringify(call)}`);
      }
    }
  }
  // 每个导出 shape 均可独立构建
  for (const shape of S.SUPPORTED_SHAPES) {
    const ctx = mockCtx();
    S.traceSymbol(ctx, shape, 0, 0, 5);
    assert.ok(ctx.calls.length > 1, shape);
  }
});

test("traceSymbol：边界与非法输入不抛错", () => {
  const noopCtx = {
    beginPath() {}, moveTo() {}, lineTo() {}, arc() {}, closePath() {},
  };
  assert.equal(S.traceSymbol(null, "circle", 0, 0, 5), false);
  assert.equal(S.traceSymbol(undefined, "circle", 0, 0, 5), false);
  assert.equal(S.traceSymbol({}, "circle", 0, 0, 5), false);
  assert.equal(S.traceSymbol(noopCtx, "circle", NaN, Infinity, -5), true);
  assert.equal(S.traceSymbol(noopCtx, "triangle", "1", "2", "3"), true);
  assert.equal(S.traceSymbol(noopCtx, "square", 0, 0, 0), true);
  assert.equal(S.traceSymbol(noopCtx, undefined, 0, 0, 4), true);

  // 圆形确实使用 arc，三角形/方形/菱形/六边形使用 moveTo/lineTo
  const circle = mockCtx();
  S.traceSymbol(circle, "circle", 2, 3, 4);
  const arc = circle.calls.find(c => c[0] === "arc");
  assert.ok(arc);
  assert.equal(arc[1], 2);
  assert.equal(arc[2], 3);
  assert.equal(arc[3], 4);
  assert.equal(arc[5], Math.PI * 2);

  const square = mockCtx();
  S.traceSymbol(square, "square", 0, 0, 10);
  assert.ok(square.calls.filter(c => c[0] === "lineTo").length >= 3);
});
