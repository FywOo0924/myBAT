"use strict";

/*
 * BA Analyzer 地图符号与阵营色板（无依赖 UMD 模块）
 *
 * 浏览器：<script src="/static/map_symbols.js"></script> 后使用 window.BAMapSymbols
 * Node：const symbols = require("./map_symbols.js")
 *
 * 只负责单位分类、颜色与 Canvas 路径构建；不处理缩放、播放、DOM 或网络。
 */
(function (root, factory) {
  if (typeof module === "object" && module.exports) {
    module.exports = factory();
  } else {
    root.BAMapSymbols = factory();
  }
})(typeof globalThis !== "undefined" ? globalThis : this, function () {
  const SUPPORTED_SHAPES = Object.freeze([
    "circle", "triangle", "square", "diamond", "hexagon", "supply", "unknown",
  ]);

  // 图例与分类的单一事实源：主 Agent 直接遍历 legend 渲染，避免图标与图例不一致。
  const CLASS_ORDER = Object.freeze([
    "ground", "heavyAA", "air", "recon", "support", "supply", "unknown",
  ]);

  const CATEGORIES = Object.freeze({
    ground: Object.freeze({
      key: "ground",
      label: "地面部队",
      shape: "circle",
      description: "一线地面单位：坦克、步战车、步兵、反坦克与近程防空。",
    }),
    air: Object.freeze({
      key: "air",
      label: "空中单位",
      shape: "triangle",
      description: "固定翼飞机与直升机（飞机/直升机类型或 Air/Helicopters 分类）。",
    }),
    heavyAA: Object.freeze({
      key: "heavyAA",
      label: "重型防空",
      shape: "square",
      description: "重型/远程防空系统，重点识别 Long-range SAM，颜色更深更饱和。",
    }),
    recon: Object.freeze({
      key: "recon",
      label: "侦察单位",
      shape: "diamond",
      description: "侦察步兵、侦察载具、狙击手与无人侦察平台。",
    }),
    support: Object.freeze({
      key: "support",
      label: "火力支援",
      shape: "hexagon",
      description: "自行火炮、迫击炮、火箭炮与弹道导弹等支援火力。",
    }),
    supply: Object.freeze({
      key: "supply",
      label: "补给单位",
      shape: "supply",
      description: "Supply 实体与补给卡车（Supply Truck），带十字的专用补给符号。",
    }),
    unknown: Object.freeze({
      key: "unknown",
      label: "未知单位",
      shape: "unknown",
      description: "缺少可用类型或职责信息时的安全默认符号。",
    }),
  });

  // 颜色按玩家分配：每队 5 名玩家各一种同色系颜色，共 10 种。
  // Alpha 保持冷色马卡龙，Bravo 保持暖色马卡龙；形状只表示职责，颜色只表示玩家。
  const PLAYER_COLORS = Object.freeze({
    alpha: Object.freeze([
      "#55b8ff", // 天蓝
      "#4de1d0", // 青色
      "#78e08f", // 薄荷绿（冷色侧）
      "#8c9eff", // 长春花蓝
      "#c38cff", // 薰衣草紫
    ]),
    bravo: Object.freeze([
      "#ff8585", // 珊瑚红
      "#ffb05c", // 暖橙
      "#ffd166", // 暖黄
      "#ff8ec7", // 玫粉
      "#ff6f91", // 西瓜红
    ]),
  });

  // 向后兼容别名：旧调用者将 PALETTE 视为玩家色板。
  const PALETTE = PLAYER_COLORS;
  const NEUTRAL_COLOR = "#9aa7b4";
  const TEAM_BASE_COLORS = Object.freeze({ alpha: PLAYER_COLORS.alpha[0], bravo: PLAYER_COLORS.bravo[0] });
  const LEGEND_COLOR = "#d7e2e8";

  const LEGEND = Object.freeze(CLASS_ORDER.map(key => {
    const item = CATEGORIES[key];
    return Object.freeze({
      key: item.key,
      label: item.label,
      shape: item.shape,
      description: item.description,
    });
  }));

  // ---- 分类规则 -----------------------------------------------------------

  const HEAVY_AA_RE = /long[\s_\-\/]*range[\s_\-\/]*sam|heavy[\s_\-\/]*(aa|sam|air[\s_\-\/]*defen[cs]e)|重防|远程防空|重型防空/i;
  const AIR_TYPES = new Set(["plane", "helicopter", "aircraft"]);
  const AIR_CATEGORIES = new Set(["air", "helicopters", "helicopter"]);
  const AIR_ROLE_RE = /helicopter|aircraft|\bplane\b|fighter|bomber|\buav\b|drone|直升机|飞机|无人机/i;
  const SUPPLY_RE = /supply|补给/i;
  const RECON_ROLE_RE = /recon|scout|sniper|侦察|狙击/i;
  const FRONTLINE_ROLE_RE = /tank destroyer|main battle tank|\bifv\b|\bapc\b|transport|坦克歼击|主战坦克|步战|装甲运输/i;
  const SUPPORT_ROLE_RE = /artillery|mortar|mlrs|rocket|howitzer|ballistic|火炮|火箭炮|火箭弹|迫击炮|支援/i;
  const GROUND_CATEGORIES = new Set(["infantry", "combat", "vehicle", "ground"]);
  const GROUND_TYPES = new Set(["vehicle", "infantry", "ground"]);
  const GROUND_ROLE_RE = /infantry|tank|apc|ifv|manpads|shorad|armor|armour|vehicle|combat|trooper|rifle|ground|步兵|坦克|装甲|机械化|地面/i;

  function lower(value) {
    return typeof value === "string" ? value.trim().toLowerCase() : "";
  }

  function normalizeMeta(meta) {
    if (meta == null) return {};
    if (typeof meta !== "object") return {};
    const entityKind = meta.entity_kind != null ? meta.entity_kind : meta.entityKind;
    const category = meta.category != null ? meta.category : meta.cat;
    return {
      type: lower(meta.type),
      category: lower(category),
      role: lower(meta.role),
      entityKind: lower(entityKind),
    };
  }

  /**
   * 单位分类，返回 ground / air / heavyAA / recon / support / supply / unknown。
   * 优先级：heavyAA → air → supply → recon → support → ground → unknown。
   * 也接受已归一化的分类 key 字符串（如 "heavyAA"）。
   */
  function classify(meta) {
    if (typeof meta === "string") {
      const key = meta.trim();
      if (Object.hasOwn(CATEGORIES, key)) return key;
      meta = { type: key };
    }
    const m = normalizeMeta(meta);
    if (!m.type && !m.category && !m.role && !m.entityKind) return "unknown";

    const any = [m.type, m.category, m.role, m.entityKind].join(" ");

    // 1. 重防/远程防空优先，覆盖 Support 分类中的 Long-range SAM，避免误判为普通支援。
    if (HEAVY_AA_RE.test(any)) return "heavyAA";

    // 2. 空中单位：Plane/Helicopter 或 Air/Helicopters 分类；职责中的直升机/无人机兜底。
    if (AIR_TYPES.has(m.type) || AIR_CATEGORIES.has(m.category)) return "air";
    if (AIR_ROLE_RE.test(m.role)) return "air";

    // 3. 补给：Supply 实体或 Supply Truck 等补给职责。
    if (/supply|补给/i.test(m.entityKind) || SUPPLY_RE.test(any)) return "supply";

    // 4. 侦察：职责优先；Recon 分类兜底，但一线战斗职责（坦克歼击车/步战/装甲运输）保留地面符号。
    if (RECON_ROLE_RE.test(m.role)) return "recon";
    if (m.category === "recon" && !FRONTLINE_ROLE_RE.test(m.role)) return "recon";

    // 5. 支援：火炮/火箭炮/迫击炮/弹道导弹，或 Support 分类（重防已在上方拦截）。
    if (SUPPORT_ROLE_RE.test(m.role) || SUPPORT_ROLE_RE.test(m.type) || SUPPORT_ROLE_RE.test(m.category)) {
      return "support";
    }
    if (m.category === "support") return "support";

    // 6. 一线地面。
    if (GROUND_TYPES.has(m.type) || GROUND_CATEGORIES.has(m.category) || GROUND_ROLE_RE.test(m.role)) {
      return "ground";
    }

    return "unknown";
  }

  function categoryInfo(input) {
    const key = typeof input === "string" && Object.hasOwn(CATEGORIES, input) ? input : classify(input);
    return CATEGORIES[key] || CATEGORIES.unknown;
  }

  // ---- 颜色 ---------------------------------------------------------------

  function normalizeTeam(teamId) {
    if (teamId === 0 || teamId === "0") return "alpha";
    if (teamId === 1 || teamId === "1") return "bravo";
    const text = lower(teamId);
    if (text === "alpha" || text === "a" || text === "team0" || text === "team_a") return "alpha";
    if (text === "bravo" || text === "b" || text === "team1" || text === "team_b") return "bravo";
    return null;
  }

  function normalizeIndex(index) {
    if (index === undefined || index === null || index === "") return 0;
    const number = Number(index);
    if (!Number.isInteger(number)) return 0;
    return ((number % 5) + 5) % 5;
  }

  /**
   * 同队第 index 名玩家（0..4）的固定颜色。
   * 未知队伍返回中性安全色；越界 index 循环取同队 5 色。
   */
  function playerColor(teamId, index = 0) {
    const team = normalizeTeam(teamId);
    if (!team) return NEUTRAL_COLOR;
    return PLAYER_COLORS[team][normalizeIndex(index)];
  }

  /**
   * 兼容旧接口：颜色由玩家序号决定，shape/职责不再改变颜色。
   * 未提供 playerIndex 时返回该阵营第一位玩家的基色。
   */
  function colorForUnit(teamId, meta, playerIndex = 0) {
    return playerColor(teamId, playerIndex);
  }

  function playerPalette(teamId) {
    const team = normalizeTeam(teamId);
    return team ? PLAYER_COLORS[team].slice() : [NEUTRAL_COLOR];
  }

  // ---- Canvas 路径 --------------------------------------------------------

  function resolveShape(shape) {
    if (typeof shape !== "string") return "unknown";
    const raw = shape.trim();
    if (!raw) return "unknown";
    if (Object.hasOwn(CATEGORIES, raw)) return CATEGORIES[raw].shape;
    const key = raw.toLowerCase();
    if (Object.hasOwn(CATEGORIES, key)) return CATEGORIES[key].shape;
    return SUPPORTED_SHAPES.includes(key) ? key : "unknown";
  }

  /**
   * 只创建路径，不 fill/stroke，也不修改样式。返回是否成功写入路径。
   * 支持 circle/triangle/square/diamond/hexagon/supply/unknown（也接受分类 key）。
   */
  function traceSymbol(ctx, shape, x, y, radius) {
    if (!ctx || typeof ctx.beginPath !== "function") return false;
    const cx = Number.isFinite(Number(x)) ? Number(x) : 0;
    const cy = Number.isFinite(Number(y)) ? Number(y) : 0;
    let r = Number(radius);
    if (!Number.isFinite(r)) r = 6;
    r = Math.abs(r);
    if (r <= 0) r = 1;

    const type = resolveShape(shape);
    ctx.beginPath();

    if (type === "circle") {
      ctx.arc(cx, cy, r, 0, Math.PI * 2);
      ctx.closePath();
    } else if (type === "triangle") {
      const half = r * 0.8660254;
      ctx.moveTo(cx, cy - r);
      ctx.lineTo(cx + half, cy + r * 0.5);
      ctx.lineTo(cx - half, cy + r * 0.5);
      ctx.closePath();
    } else if (type === "square") {
      const half = r * 0.9;
      ctx.moveTo(cx - half, cy - half);
      ctx.lineTo(cx + half, cy - half);
      ctx.lineTo(cx + half, cy + half);
      ctx.lineTo(cx - half, cy + half);
      ctx.closePath();
    } else if (type === "diamond") {
      ctx.moveTo(cx, cy - r);
      ctx.lineTo(cx + r, cy);
      ctx.lineTo(cx, cy + r);
      ctx.lineTo(cx - r, cy);
      ctx.closePath();
    } else if (type === "hexagon") {
      for (let i = 0; i < 6; i += 1) {
        const angle = (-Math.PI / 2) + (i * Math.PI / 3);
        const px = cx + Math.cos(angle) * r;
        const py = cy + Math.sin(angle) * r;
        if (i === 0) ctx.moveTo(px, py);
        else ctx.lineTo(px, py);
      }
      ctx.closePath();
    } else if (type === "supply") {
      // 带十字的补给箱：外框 + 内部十字路径。
      const half = r * 0.88;
      ctx.moveTo(cx - half, cy - half);
      ctx.lineTo(cx + half, cy - half);
      ctx.lineTo(cx + half, cy + half);
      ctx.lineTo(cx - half, cy + half);
      ctx.closePath();
      ctx.moveTo(cx, cy - half * 0.55);
      ctx.lineTo(cx, cy + half * 0.55);
      ctx.moveTo(cx - half * 0.55, cy);
      ctx.lineTo(cx + half * 0.55, cy);
    } else {
      // unknown：圆环加斜杠，作为可识别默认。
      ctx.arc(cx, cy, r, 0, Math.PI * 2);
      ctx.closePath();
      const offset = r * 0.55;
      ctx.moveTo(cx - offset, cy + offset);
      ctx.lineTo(cx + offset, cy - offset);
    }

    return true;
  }

  return {
    CLASS_ORDER,
    CATEGORIES,
    SUPPORTED_SHAPES,
    PALETTE,
    PLAYER_COLORS,
    LEGEND_COLOR,
    LEGEND,
    legend: LEGEND,
    TEAM_BASE_COLORS,
    NEUTRAL_COLOR,
    classify,
    categoryInfo,
    colorForUnit,
    playerColor,
    playerPalette,
    traceSymbol,
  };
});
