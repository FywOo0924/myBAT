"use strict";

const $ = id => document.getElementById(id);
const state = {
  matches: [], detail: null, units: [], positions: [], review: null, player: null,
  timeline: {deaths: [], objectives: []}, opening: {summaries: [], purchases: []},
  supplies: null, showSupplies: false, siteGrid: null, siteRequest: 0,
  sight: null, sightPoint: null, sightIndex: 0, gunIndex: 0,
  sectorSignals: [], engagements: [], roi: [], engagement: null, mapImage: null, mapBounds: null,
  mapView: {zoom: 1, centerX: null, centerZ: null}, mapGesture: null,
  playerColors: new Map(), playbackRate: 8, playbackLast: null,
  t: 0, focus: null, timer: null, positionTimer: null, positionAbort: null,
  positionInFlight: false, positionQueued: false,
  matchRequest: 0, reviewRequest: 0, engagementRequest: 0, roiRequest: 0,
  roiEvidence: [], coverageItems: [], coverageLimit: 24,
  notes: {bookmarks: [], feedback: {}}, editing: null, bookmarkDraft: null,
  storageError: false, importing: false,
};
const colors = {0: "#55b8ff", 1: "#ff8585"};
const number = new Intl.NumberFormat("zh-CN", {maximumFractionDigits: 1});
const hasNumber = value => typeof value === "number" && Number.isFinite(value);
const fmt = value => hasNumber(value) ? number.format(value) : "—";
const pct = value => hasNumber(value) ? `${fmt(value * 100)}%` : "—";
const signed = value => hasNumber(value) ? `${value > 0 ? "+" : ""}${fmt(value)}` : "—";
const seconds = value => hasNumber(value) ? `${fmt(value)} 秒` : "—";
const teamName = id => ({0: "Alpha", 1: "Bravo"})[id] ?? "—";
const escapeHtml = value => String(value ?? "").replace(/[&<>"']/g, char =>
  ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"})[char]);
const empty = message => `<div class="empty">${escapeHtml(message)}</div>`;
const emptyRow = (count, message) => `<tr><td colspan="${count}" class="empty">${escapeHtml(message)}</td></tr>`;
const point = (x, z) => hasNumber(x) && hasNumber(z) ? {x, z} : null;
const labelFor = (names, value) => Object.hasOwn(names, value) ? names[value] : value;
const perspective = rows => state.player === null ? rows : rows.filter(row => row.owner_player_id === state.player);
const fightId = () => state.detail?.match.fight_id;
function buildPlayerColors(players) {
  const symbols = window.BAMapSymbols;
  const counters = {0: 0, 1: 0};
  const result = new Map();
  const sorted = [...(players ?? [])].sort((a, b) =>
    (a.team_id - b.team_id) || ((a.slot_idx ?? 99) - (b.slot_idx ?? 99)) || (a.player_id - b.player_id));
  for (const player of sorted) {
    const team = Number(player.team_id);
    if ((team === 0 || team === 1) && symbols?.playerColor) {
      result.set(player.player_id, symbols.playerColor(team, counters[team]));
      counters[team]++;
    } else {
      result.set(player.player_id, symbols?.NEUTRAL_COLOR ?? "#9aa7b4");
    }
  }
  return result;
}

const playerName = id => state.detail?.players.find(player => player.player_id === id)?.name ?? (id == null ? "全局视角" : `#${id}`);
const unitName = id => state.unitById?.get(id)?.name ?? (id == null ? "—" : `#${id}`);
const timeButton = (action, id, time) => button(action, id, fmtTime(time), "link");
const roleText = unit => [unit.category, unit.role].filter(Boolean).join(" / ") || "角色未知";

function fmtTime(value, precision = 0) {
  if (!hasNumber(value)) return "—";
  const scale = 10 ** precision;
  const total = precision ? Math.round(Math.abs(value) * scale) : Math.floor(Math.abs(value));
  const sec = ((total % (60 * scale)) / scale).toFixed(precision).padStart(precision ? precision + 3 : 2, "0");
  return `${value < 0 ? "−" : ""}${String(Math.floor(total / (60 * scale))).padStart(2, "0")}:${sec}`;
}

function timeRange(start, end) {
  return start === end || !hasNumber(end) ? fmtTime(start) : `${fmtTime(start)}–${fmtTime(end)}`;
}

function button(action, id, text, className = "") {
  return `<button type="button" class="${className}" data-action="${action}" data-id="${escapeHtml(id)}">${escapeHtml(text)}</button>`;
}

function facts(items) {
  return `<dl class="fact-grid">${items.map(([label, value]) =>
    `<div><dt>${escapeHtml(label)}</dt><dd>${escapeHtml(value)}</dd></div>`).join("")}</dl>`;
}

function points(items) {
  return items.length ? `<ul class="evidence-points">${items.map(item =>
    `<li>${escapeHtml(item)}</li>`).join("")}</ul>` : "";
}

async function api(path, options) {
  const response = await fetch(path, options);
  if (!response.ok) {
    const problem = await response.json().catch(() => null);
    throw new Error(typeof problem?.detail === "string" ? problem.detail : `HTTP ${response.status}`);
  }
  return response.json();
}

function showError(message = "") {
  $("error").hidden = !message;
  $("error").textContent = message;
}

function localGet(key, fallback) {
  try {
    return JSON.parse(localStorage.getItem(key)) ?? fallback;
  } catch {
    state.storageError = true;
    return fallback;
  }
}

function localSet(key, value) {
  try {
    localStorage.setItem(key, JSON.stringify(value));
  } catch {
    state.storageError = true;
  }
}

function loadNotes() {
  const notes = localGet(`ba-analyzer:review:v1:${fightId()}`, null);
  state.notes = {
    bookmarks: Array.isArray(notes?.bookmarks) ? notes.bookmarks : [],
    feedback: notes?.feedback && typeof notes.feedback === "object" ? notes.feedback : {},
  };
  resetBookmarkForm();
}

function saveNotes() {
  localSet(`ba-analyzer:review:v1:${fightId()}`, state.notes);
  renderBookmarks();
  drawTimeline();
}

async function refreshMatches(preferredId = null, {keepCurrent = false} = {}) {
  const matches = await api("/api/matches");
  if (keepCurrent && (state.importing || $("matchSelect").disabled)) return;
  state.matches = matches;
  const currentId = state.detail?.match.fight_id;
  const requested = preferredId ?? (keepCurrent ? currentId : null);
  const id = matches.some(match => match.fight_id === requested) ? requested : matches[0]?.fight_id;
  $("matchSelect").replaceChildren(...matches.map(match =>
    new Option(`#${match.fight_id} · ${match.map_name || match.map_scene}`, match.fight_id)));
  $("emptyLibrary").hidden = id !== undefined;
  if (id !== undefined) {
    $("matchSelect").value = id;
    if (!keepCurrent || currentId !== id) await loadMatch(id);
  }
}

async function loadMatch(id) {
  const request = ++state.matchRequest;
  stopPlay();
  showError();
  $("matchSelect").disabled = true;
  $("reviewWorkspace").ariaBusy = "true";
  try {
    const base = `/api/matches/${id}`;
    const [detail, units, timeline, opening, engagements, roi] = await Promise.all([
      api(base), api(`${base}/units`), api(`${base}/timeline`), api(`${base}/opening`),
      api(`${base}/engagements`), api(`${base}/roi`),
    ]);
    if (request !== state.matchRequest) return;
    clearTimeout(state.positionTimer);
    state.positionAbort?.abort();
    state.engagementRequest++;
    Object.assign(state, {detail, units, timeline, opening, engagements, roi, t: 0, focus: null, positions: [], engagement: null});
    state.playerColors = buildPlayerColors(detail.players);
    state.unitById = new Map(units.map(unit => [unit.net_id, unit]));
    state.deathById = new Map(timeline.deaths.map(death => [death.victim_net_id, death]));
    state.engagementById = new Map(engagements.map(item => [item.engagement_id, item]));
    $("playerSelect").replaceChildren(...detail.players.map(player =>
      new Option(`[${teamName(player.team_id)}] ${player.name}`, player.player_id)), new Option("全部玩家", ""));
    const remembered = localGet("ba-analyzer:player", {});
    const player = detail.players.find(item => item.player_id === remembered.id)
      ?? detail.players.find(item => item.name === remembered.name) ?? detail.players[0];
    const battleStart = detail.match.battle_start_stream_ms;
    $("timeSlider").min = hasNumber(battleStart) ? Math.min(0, Math.floor(-battleStart / 100) / 10) : -60;
    $("timeSlider").max = Math.max(0, detail.match.duration_s);
    $("engagementDetail").hidden = true;
    $("reviewWorkspace").hidden = false;
    loadNotes();
    resetSites();
    state.sectorSignals = [];
    $("scanSectors").disabled = false;
    $("sectorStatus").textContent = "";
    $("sectorSignals").innerHTML = "";
    loadMap();
    loadSupplies(detail);
    renderEngagements();
    renderBookmarks();
    const review = changePlayer(player?.player_id ?? null, false);
    drawAll();
    await Promise.all([review, updatePositions()]);
  } catch (error) {
    if (request === state.matchRequest) showError(`无法读取回放 · ${error.message}`);
  } finally {
    if (request === state.matchRequest) {
      if (state.detail) $("matchSelect").value = fightId();
      $("matchSelect").disabled = false;
      $("reviewWorkspace").ariaBusy = "false";
    }
  }
}

async function changePlayer(player, remember = true) {
  const request = ++state.reviewRequest;
  state.player = player;
  state.coverageLimit = 24;
  closeRoiEvidence();
  $("playerSelect").value = player ?? "";
  if (remember && player !== null) localSet("ba-analyzer:player", {id: player, name: playerName(player)});
  state.review = null;
  renderReview(player === null ? "选择玩家后查看个人关键时刻与风险。" : "正在整理个人复盘…");
  renderPlayers();
  renderSurvival();
  renderLosses();
  renderOpening();
  renderEconomy();
  $("scootFilter").value = "";
  renderScoot();
  renderROI();
  renderBookmarks();
  drawAll();
  if (player === null) return;
  try {
    const review = await api(`/api/matches/${fightId()}/review?player_id=${player}`);
    if (request !== state.reviewRequest) return;
    state.review = review;
    renderReview();
  } catch (error) {
    if (request === state.reviewRequest) renderReview(`无法读取个人复盘 · ${error.message}`);
  }
}

function renderReview(message) {
  const match = state.detail.match;
  const review = state.review;
  const moments = review?.moments ?? [];
  const momentKinds = {fact: "回放事实", rule: "规则提示", estimate: "模型估算"};
  const statistics = review?.statistics;
  $("reviewTitle").textContent = state.player === null ? "全局复盘" : `${playerName(state.player)} · 个人复盘`;
  $("reviewContext").textContent = [match.map_name || match.map_scene, fmtTime(match.duration_s),
    match.winner_team == null ? "" : `${teamName(match.winner_team)} 获胜`,
    hasNumber(statistics?.destruction_score)
      ? `击毁 / 损失价值 ${fmt(statistics.destruction_score)} / ${fmt(statistics.losses_score)} 分` : "",
  ].filter(Boolean).join(" · ");
  $("reviewStatus").textContent = moments.length ? `${moments.length} 个关键时刻` : "";
  $("moments").innerHTML = moments.length ? moments.map((moment, index) => `
    <article class="moment-card">
      <div class="moment-heading"><h3>${escapeHtml(moment.title)}</h3><time>${timeRange(moment.start_s ?? moment.battle_s, moment.end_s)}</time></div>
      <p><small>${escapeHtml(labelFor(momentKinds, moment.kind))}</small><br>${escapeHtml(moment.summary)}</p>
      ${points((moment.evidence ?? []).map(item => {
        const unitId = /^涉及单位 #(\d+)$/.exec(item)?.[1];
        return unitId && state.unitById.has(Number(unitId)) ? `${unitName(Number(unitId))} · #${unitId}` : item;
      }))}
      <div class="actions">
        ${button("moment", index, "回看时刻", "primary")}
        ${button("moment-lead", index, "提前 10 秒")}
        ${button("moment-note", index, "加书签")}
        ${moment.engagement_id ? button("inspect", moment.engagement_id, "事件序列", "link") : ""}
      </div>
    </article>`).join("") : empty(message || "当前视角没有可验证的关键时刻。");
  $("reviewHighlights").innerHTML = (review?.highlights ?? []).map((highlight, index) =>
    `<div>${button("highlight", index, `${fmtTime(highlight.battle_s)} · ${highlight.title}`, "link")}
      <small>${escapeHtml(highlight.summary)}</small></div>`).join("");
  renderProvenance();
  renderCoverage();
  renderMobility();
}

function renderProvenance() {
  const {match, semantic, analysis} = state.detail;
  const provenance = state.review?.provenance ?? {};
  const diagnostics = provenance.diagnostics ?? analysis?.diagnostics;
  const opening = provenance.opening ?? diagnostics?.opening;
  const supply = diagnostics?.combat?.supply;
  $("provenanceDetails").innerHTML = facts([
    ["对局编号", `#${match.fight_id}`],
    ["客户端版本", match.client_version || "未知"],
    ["解析器 / 单位字典", `${provenance.parser_version || "—"} / ${provenance.catalog_version || "—"}`],
    ["回放零点", match.clock_source || "未知"],
    ["单位 / 阵亡记录", `${fmt(state.units.length)} / ${fmt(state.timeline.deaths.length)}`],
    ["位置样本", fmt(semantic.positions)],
    ["开局指令关联", opening ? `${fmt(opening.linked_ghost_count)} / ${fmt(opening.ghost_count)}` : "—"],
    ["已分配补给量占比", pct(supply?.coverage)],
    ["ROI 直接归因条数", fmt(provenance.roi?.attribution_count ?? diagnostics?.roi?.attribution_count)],
  ]) + (provenance.assets_sha256 && Object.keys(provenance.assets_sha256).length ? `
    <details><summary>缓存文件指纹与回放校验值</summary>
      ${facts([["回放 SHA-256", provenance.replay_sha256], ...Object.entries(provenance.assets_sha256)])}
    </details>` : "");
}

function renderPlayers() {
  $("playerRows").innerHTML = state.detail.players.map(player => `
    <tr class="${player.player_id === state.player ? "selected" : ""}">
      <td>${button("player", player.player_id, player.name, "link")}</td>
      <td><span class="${player.team_id === 0 ? "alpha" : "bravo"}">${teamName(player.team_id)}</span> · ${escapeHtml(player.country)}</td>
      <td>${(player.spec_names ?? []).map(escapeHtml).join(" + ")}</td>
      <td>${fmt(player.destruction)} / ${fmt(player.losses)}<br><small>${fmt(player.destruction_score)} / ${fmt(player.losses_score)} 分</small></td>
      <td>${fmt(player.damage_dealt)}</td><td>${fmt(player.objectives_captured)}</td><td>${fmt(player.supply_used)}</td>
      <td>${fmt(player.elo_before)} → ${fmt(player.elo_after)}</td>
    </tr>`).join("");
}

const feedbackChoices = [
  ["", "未标注"], ["review", "值得回看"], ["role_value", "有角色贡献"], ["expected", "预期交换"], ["uncertain", "证据待核实"],
];

function unitMatchesSearch(unit) {
  const query = $("unitSearch").value.trim().normalize("NFKC").toLowerCase().replace(/[\s-]+/g, "");
  if (!query) return true;
  const fields = [unit.name, unit.category, unit.role, unit.net_id, ...(unit.search_aliases ?? [])];
  return fields.some(field => String(field ?? "").normalize("NFKC").toLowerCase().replace(/[\s-]+/g, "").includes(query));
}

function renderLosses() {
  const losses = perspective(state.units).filter(unit => unitMatchesSearch(unit) && (unit.is_short_zero_damage ?? unit.is_zero_value_death))
    .sort((left, right) => right.base_cost - left.base_cost || left.death_s - right.death_s);
  $("lossContext").textContent = `${losses.length} 个候选单位`;
  $("zeroList").innerHTML = losses.map(unit => {
    const key = unit.role_feedback_key ?? unit.net_id;
    const selected = state.notes.feedback[key]?.value ?? "";
    const roleHint = unit.role_context ?? unit.short_loss_role_note;
    const death = state.deathById.get(unit.net_id);
    const t = death?.battle_s ?? unit.death_s;
    return `<tr>
      <td>${escapeHtml(unit.name)} <small>#${unit.net_id}</small><br><small>${escapeHtml(roleText(unit))}${roleHint ? ` · ${escapeHtml(roleHint)}` : ""}</small></td>
      <td>${fmt(unit.base_cost)}</td><td>${seconds(unit.survival_s)}</td><td>${fmt(unit.damage_dealt)}</td>
      <td>${hasNumber(t) ? timeButton("loss", unit.net_id, t) : "—"}</td>
      <td><select data-feedback="${escapeHtml(key)}" data-unit="${unit.net_id}" aria-label="${escapeHtml(unit.name)} #${unit.net_id} 复盘标注">
        ${feedbackChoices.map(([value, label]) => `<option value="${value}" ${value === selected ? "selected" : ""}>${label}</option>`).join("")}
      </select></td></tr>`;
  }).join("") || emptyRow(6, "当前视角没有符合筛选条件的战损。");
}

function renderSurvival() {
  const select = $("survivalType");
  const previous = select.value;
  const types = new Map(perspective(state.units).filter(unitMatchesSearch).map(unit => [unit.unit_type_id, unit.name]));
  const options = [...types].sort((left, right) => left[1].localeCompare(right[1]));
  select.replaceChildren(new Option("所有型号", ""), ...options.map(([id, name]) => new Option(name, id)));
  if (types.has(Number(previous)) && previous !== "") select.value = previous;
  renderSurvivalChart();
}

function renderSurvivalChart() {
  const selection = $("survivalType").value;
  const units = perspective(state.units).filter(unit => unitMatchesSearch(unit) && (!selection || unit.unit_type_id === Number(selection)));
  if (!units.length) {
    $("survivalChart").innerHTML = empty("当前视角没有单位样本。");
    return;
  }
  const thresholds = [30, 60, 120, 300, 600, Infinity];
  const labels = ["0–29 秒", "30–59 秒", "1–2 分钟", "2–5 分钟", "5–10 分钟", "10 分钟以上", "存活至结束", "退场返还", "时间未知"];
  const counts = labels.map(() => 0);
  for (const unit of units) {
    if (unit.remove_reason === "survived") counts[6]++;
    else if (unit.remove_reason === "refunded") counts[7]++;
    else if (hasNumber(unit.survival_s) && unit.survival_s >= 0) counts[thresholds.findIndex(limit => unit.survival_s < limit)]++;
    else counts[8]++;
  }
  const max = Math.max(...counts);
  $("survivalChart").innerHTML = `<div class="bars" role="list" aria-label="单位生命周期分布">${labels.map((label, index) =>
    `<div class="bar-row ${index >= thresholds.length ? "other" : ""}" role="listitem">
      <span>${label}</span><div class="bar-track" aria-hidden="true"><span class="bar-fill" style="width:${counts[index] / max * 100}%"></span></div>
      <span class="bar-count">${counts[index]}</span>
    </div>`).join("")}</div><small>${units.length} 个单位 · 时长区间统计阵亡样本，退场和存活至结束单列。</small>`;
}

const openingTags = {
  air_superiority_ticket: "制空投入", helicopter_opening: "直升机开局", mechanized_mobility: "机械化快反",
  heavy_armor: "重装推进", recon_forward: "前置侦察", artillery_support: "炮兵支援", no_air_ticket: "地面开局",
};
const costSources = {
  replay_linked: "关联回放出兵", replay_same_config_unlinked: "同配置回放成本", static_estimate: "静态字典估算",
};

function renderOpening() {
  const include = row => state.player === null || row.player_id === state.player;
  $("openingSummary").innerHTML = state.opening.summaries.filter(include).map(summary => {
    const air = summary.air_tax;
    const loss = air.fixed_wing_loss_cost + air.helicopter_loss_cost;
    const exchanges = [
      ["固定翼 / 直升机投入", `${fmt(air.fixed_wing_cost)} / ${fmt(air.helicopter_cost)} 分`],
      ["击毁价值 / 战损", `${fmt(air.air_kill_value)} / ${fmt(loss)} 分`],
      ["固定翼 / 直升机战损", `${fmt(air.fixed_wing_loss_cost)} / ${fmt(air.helicopter_loss_cost)} 分`],
      ["净交换", `${signed(air.net_exchange)} 分`],
      ["运输直升机存活", pct(air.transport_survival_rate)],
      ["运输直升机投入 / 损失", `${fmt(air.transport_helicopter_sorties)} / ${fmt(air.transport_helicopter_losses)} 架次`],
    ];
    const mix = Object.entries(summary.category_costs ?? {}).sort((left, right) => right[1] - left[1]);
    return `<article class="opening-card">
      <h3>${escapeHtml(playerName(summary.player_id))} · ${fmt(summary.total_cost)} 分</h3>
      <small>${(summary.style_tags ?? []).map(tag => escapeHtml(labelFor(openingTags, tag))).join(" · ") || "无明显开局标签"}</small>
      ${mix.length ? `<p class="subtle">${mix.map(([category, cost]) =>
        `${escapeHtml(category)} ${fmt(cost)} 分${summary.total_cost ? `（${pct(cost / summary.total_cost)}）` : ""}`).join(" · ")}</p>` : ""}
      ${facts(exchanges)}
      <small>运输机存活率基于已知结果。乘员结局及护送效果需回看确认。
        ${air.unknown_transport_outcomes ? `未知结局 ${fmt(air.unknown_transport_outcomes)} 架次。` : ""}
        ${air.unmatched_air_purchases ? `未关联出兵 ${fmt(air.unmatched_air_purchases)} 条。` : ""}</small>
    </article>`;
  }).join("");
  state.openingPurchases = state.opening.purchases.filter(include);
  $("openingRows").innerHTML = state.openingPurchases.map((purchase, index) => `<tr>
    <td>${timeButton("purchase", index, purchase.command_s)}</td><td>${escapeHtml(playerName(purchase.player_id))}</td>
    <td>${escapeHtml(purchase.unit_name)}</td><td>${escapeHtml(roleText(purchase))}</td><td>${fmt(purchase.cost)}</td>
    <td>${fmtTime(purchase.spawn_s)}</td><td class="method">${escapeHtml(labelFor(costSources, purchase.cost_source))}</td>
  </tr>`).join("") || emptyRow(7, "当前视角没有开局指令分析。");
}

const mobilityFlags = {
  long_stationary_before_entry: "入区前有较长停留",
  excessive_idle_ratio_before_entry: "入区前静止时间占比较高",
  detour_or_terrain_route: "实测路径明显长于直线距离",
  slow_final_approach_possible_dismount: "接近目标时速度偏低，疑似下车",
  late_entry_unallocated_delay: "晚于路网参考，原因待核实",
};

function renderMobility() {
  const data = state.review?.mobility;
  const zones = data?.objectives ?? [];
  const entries = data?.entries ?? zones.flatMap(zone => zone.first_entries ?? []);
  state.mobilityEntries = [...entries].sort((a, b) => a.entry_s - b.entry_s);
  const status = data?.navigation_status ?? data?.status;
  $("mobilityStatus").textContent = status === "native_graph_approximation" ? "实测路径 · 原生路网估算"
    : status === "straight_line_lower_bound_only" ? "实测路径 · 直线时间下界" : "";
  $("mobilityWarnings").innerHTML = points((data?.warnings ?? []).map(warning =>
    warning.startsWith("Native navigation graph unavailable") ? "缺少原生路网，仅提供乐观的直线时间下界。" : warning));
  $("mobilityRows").innerHTML = state.mobilityEntries.map((entry, index) => {
    const zone = zones.find(item => item.zone_uid === entry.zone_uid);
    const capture = entry.first_capture_s ?? zone?.first_capture_s;
    const captureTeam = entry.capturing_team_id ?? zone?.capturing_team_id;
    const nav = hasNumber(entry.nav_eta_s);
    const flags = (entry.alerts ?? []).map(flag => labelFor(mobilityFlags, flag));
    const baseline = entry.baseline_note?.startsWith("Observed movement exceeds")
      ? "超出单位单独移动速度，可能经由运输或位置采样存在跳变。" : "";
    const reference = nav ? `路网 · 实测偏差 ${signed(entry.delay_vs_nav_s)} 秒`
      : hasNumber(entry.straight_line_eta_s) ? "直线下界" : "无可用参考";
    return `<tr>
      <td>${timeButton("mobility", index, entry.entry_s)}</td>
      <td>${escapeHtml(entry.zone_name)}<br><small>${fmtTime(capture)} ${teamName(captureTeam)}</small></td>
      <td>${escapeHtml(entry.unit_name)}<br><small>#${entry.unit_net_id}</small></td>
      <td>${seconds(entry.entry_s - entry.spawn_s)} / ${fmt(entry.traveled_distance_m)} 米</td>
      <td>${fmtTime(nav ? entry.nav_eta_s : entry.straight_line_eta_s)}<br><small>${reference}</small></td>
      <td class="method">${flags.concat(baseline || []).map(escapeHtml).join("<br>") || "—"}<br>最长停留 ${seconds(entry.max_stationary_s)} · 接近速度 ${fmt(entry.approach_speed_kph)} km/h</td>
    </tr>`;
  }).join("") || emptyRow(6, state.player === null ? "选择一个玩家查看首波机动。" : "当前视角没有可用的首波入区记录。");
}

const alertNames = {
  lone_tank_death: "装甲伴随支援缺口", aa_gap_breach: "局部防空覆盖风险",
  recon_blackout: "局部侦察覆盖风险", aa_gap: "防空覆盖缺口",
};
const coverageStatuses = {
  ok: "已分析", complete: "已分析", estimated: "估算覆盖", available: "已分析", analyzed: "已分析",
  partial: "样本有限", unavailable: "数据不可用", no_map: "地图缺失", missing_terrain: "地形缺失",
  not_analyzed: "尚未分析", pending: "待分析",
  terrain_estimate: "地形通视与距离估算", proximity_only: "邻近支援与位置样本",
};
const supportRoles = {recon: "侦察", shorad: "近程防空", infantry: "步兵", aa: "防空"};
const coverageConfidence = {low: "低", medium: "中", high: "高"};
const supportStatus = {present: "观察到", absent: "未观察到", unknown: "样本不足"};

function renderCoverage() {
  const coverage = state.review?.coverage;
  const rank = {high: 2, medium: 1, low: 0};
  const alerts = [...(coverage?.alerts ?? [])].sort((a, b) =>
    (rank[b.severity] ?? 0) - (rank[a.severity] ?? 0)
    || (b.detail?.losses?.length ?? 0) - (a.detail?.losses?.length ?? 0) || a.start_s - b.start_s);
  state.coverageItems = alerts;
  $("coverageStatus").textContent = [labelFor(coverageStatuses, coverage?.status) ?? "",
    alerts.length ? `${alerts.length} 条提示` : ""].filter(Boolean).join(" · ");
  const visible = alerts.slice(0, state.coverageLimit).map((alert, index) => {
    const detail = alert.detail ?? {};
    const id = detail.victim_net_id ?? detail.unit_net_id;
    const summary = detail.victim_name ?? detail.anchor_name ?? detail.summary ?? alert.summary;
    return `<article class="evidence-item">
      <div>
        <h3>${escapeHtml(labelFor(alertNames, alert.alert_type))} <small>${timeRange(alert.start_s, alert.end_s)}</small></h3>
        ${summary ? `<p>${escapeHtml(summary)}${detail.confidence ? ` · 置信度${escapeHtml(labelFor(coverageConfidence, detail.confidence))}` : ""}</p>`
          : id != null ? `<p>${escapeHtml(unitName(id))} · #${escapeHtml(id)}</p>` : ""}
        <details><summary>样本与依据</summary>${coverageEvidence(detail, index)}</details>
      </div>
      <div class="actions">${button("coverage", index, "回看窗口", "primary")}${button("coverage-note", index, "加书签")}</div>
    </article>`;
  }).join("");
  $("coverageAlerts").innerHTML = visible || empty(!coverage || coverage.status === "unavailable"
    ? "当前视角没有可用的覆盖分析。" : (coverage.reason ?? "当前视角没有覆盖风险提示。"));
  if (alerts.length > state.coverageLimit) {
    $("coverageAlerts").insertAdjacentHTML("beforeend", button("coverage-more", "", "显示更多覆盖提示"));
  }
  $("coverageDetails").innerHTML = coverageEvidence(coverage?.diagnostics ?? {});
}

function coverageEvidence(record, index = null) {
  if (!Object.keys(record).length) return empty("暂无可显示的样本。");
  const support = Object.entries(record.support ?? {});
  const assumptions = Array.isArray(record.assumptions) ? record.assumptions : Object.values(record.assumptions ?? {}).flat();
  const values = index === null ? [
    ["地形状态", record.terrain?.status], ["采样间隔", seconds(record.config?.coverage_sample_step_s)],
    ["已检查装甲战损", fmt(record.reviewed_armor_losses)], ["缺失位置轨迹", fmt(record.missing_unit_tracks)],
  ] : [
    ["应用角色", labelFor(supportRoles, record.coverage_role)],
    ["样本数", fmt(record.sample_count ?? record.observations?.length)],
    ["战损关联", fmt(record.losses?.length)],
    ["阵营", teamName(record.team_id)],
  ];
  const removals = (record.provider_removals ?? []).map(item =>
    `<li>${fmtTime(item.battle_s, 1)} · ${escapeHtml(item.unit_name ?? unitName(item.net_id))} · #${escapeHtml(item.net_id)}</li>`);
  const recovery = record.recovery_sample;
  const clockStart = state.detail.match.battle_start_stream_ms;
  const restoredAt = hasNumber(recovery?.stream_time_ms) && hasNumber(clockStart)
    ? fmtTime((recovery.stream_time_ms - clockStart) / 1000, 1) : "";
  return facts(values.filter(([, value]) => value != null && value !== "—")) + support.map(([role, item]) =>
    `<p><strong>${escapeHtml(labelFor(supportRoles, role))}</strong> · ${escapeHtml(labelFor(supportStatus, item.status))}
      · 半径 ${fmt(item.threshold_m)} 米
      ${item.nearby_units?.length ? `<br><small>${item.nearby_units.map(unit =>
        escapeHtml(`${unit.unit_name ?? unit.unit_name ?? unit.name ?? unitName(unit.net_id)} #${unit.net_id} · ${fmt(unit.distance_m)} 米`)).join("、")}</small>` : ""}</p>`).join("")
    + (removals.length ? `<p><strong>窗口开始前退出的覆盖单位</strong></p><ul class="evidence-points">${removals.join("")}</ul>` : "")
    + (recovery ? `<p><strong>采样显示覆盖恢复</strong> ${restoredAt}</p>` : "")
    + (record.losses ?? []).map((loss, lossIndex) => `<p>${timeButton("coverage-loss", `${index}/${lossIndex}`, loss.battle_s)}
      · ${escapeHtml(loss.victim_name)} ${hasNumber(loss.loss_cost) ? `阵亡 ${fmt(loss.loss_cost)} 分` : `扣血 ${fmt(loss.damage_hp)}`}
      <small>${escapeHtml(loss.attacker_name ?? "")} · ${escapeHtml(loss.event_id)}</small></p>`).join("")
    + points(assumptions)
    + `<details><summary>原始采样记录</summary><pre class="raw-evidence">${escapeHtml(JSON.stringify(record, null, 2))}</pre></details>`;
}

const roiWarnings = {
  supply_kg_excluded_until_point_conversion_is_calibrated: "补给折算待校准，补给重量未计价",
  residual_uses_match_average_hp_and_target_value_conversion: "残余伤害按本局平均价值折算",
  fully_refunded_or_zero_net_investment_roi_undefined: "净投入为零，ROI 无定义",
  refund_allocated_from_player_total_by_cost: "退场返还按该玩家的单位成本比例分摊",
  refund_amount_unavailable: "单位退场返还点数不明",
};

function economyView() {
  const data = state.detail?.analysis?.diagnostics?.economy;
  return state.player == null ? data?.all : data?.players?.[state.player];
}

function renderScoot() {
  const data = state.detail?.analysis?.diagnostics?.scoot;
  const panel = $("scootReport");
  $("scootScope").textContent = state.player == null ? "双方全部玩家" : playerName(state.player);
  if (data?.status !== "ready") {
    panel.innerHTML = empty("缺少转移分析。请补齐原回放和静态字典后重算。");
    return;
  }
  const s = state.player == null ? data.all : data.players[state.player];
  if (!s?.salvos) {
    panel.innerHTML = empty("当前视角没有符合条件的间射或导弹发射记录。");
    return;
  }
  const c = data.config;
  const score = hasNumber(s.score) ? `${fmt(s.score)} / 100` : "样本不足";
  const stat = facts([
    ["转移纪律分", score], ["参评轮次 / 全部轮次", `${s.timely+s.late} / ${s.salvos}`],
    ["及时 / 迟缓 / 未知", `${s.timely} / ${s.late} / ${s.unknown}`],
    ["已转移轮次的中位用时", `${seconds(s.median_exit_s)}（${s.moved} 轮）`],
    ["开火后阵亡中敌方炮兵击毁", `${s.enemy_artillery_kills} / ${s.killed} · ${pct(s.enemy_artillery_share)}`],
    ["迟缓轮次中原地遭反炮击毁", `${s.stationary_counter} / ${s.late} · ${pct(s.stationary_counter_rate)}`],
  ]);
  const grades = {timely: "及时转移", late: "转移迟缓", unknown: "证据不足"};
  const endings = {next_salvo: "下一轮开火", end: "终局", killed: "阵亡", refund: "退场", removed: "移除"};
  const filter = $("scootFilter").value;
  const rows = data.salvos.map((row, i) => {
    if (state.player != null && row.owner_player_id !== state.player) return "";
    if (filter === "counter" ? !row.stationary_counter : filter === "killed"
      ? row.outcome !== "killed" : filter && row.grade !== filter) return "";
    const exit = hasNumber(row.exit_s) ? button("scoot-exit", i, `${seconds(row.exit_s)} 后离开`, "link")
      : row.held_s > 0 ? `至少 ${seconds(row.held_s)}` : "时长未知";
    const loss = hasNumber(row.death_s) ? `${button("scoot-death", i, `阵亡 ${fmtTime(row.death_s)}`, "link")}
      <br><small>击毁者 ${escapeHtml(row.killer_name ?? "未知")} ${hasNumber(row.killer_net_id) ? "#"+row.killer_net_id : ""}</small>`
      : `${endings[row.outcome]} ${fmtTime(row.until_s, 1)}`;
    return `<tr class="${row.stationary_counter ? "counter-loss" : ""}">
      <td>${escapeHtml(row.unit_name)} #${row.net_id}<br><small>${escapeHtml(playerName(row.owner_player_id))} · 第 ${row.salvo} 轮</small></td>
      <td>${button("scoot-last", i, fmtTime(row.last_s, 1), "link")} · ${row.rounds} 发
        <details><summary>发射证据</summary><small>首发 ${fmtTime(row.start_s, 1)} · ${escapeHtml(row.ammo.join("、"))} · 位置提前 ${fmt(row.position_age_ms)} ms<br>${escapeHtml(row.event_ids.join("、"))}</small></details></td>
      <td>${exit}<br><small>${grades[row.grade]}${row.track_interrupted ? " · 轨迹缺失或中断" : ""}</small></td>
      <td>${row.stationary_counter ? "<strong>原地遭反炮 · 待复核</strong><br>" : row.enemy_artillery_kill ? "敌方炮兵击毁<br>" : ""}${loss}</td></tr>`;
  }).join("");
  const skipped = data.diagnostics;
  panel.innerHTML = stat + `<p class="subtle">规则推断 · ${s.units} 个单位共 ${s.rounds} 发。同一单位相邻发射间隔不超过 ${c.salvo_gap_ms/1000} 秒算一轮。末发后 ${c.deadline_ms/1000} 秒内离开原位 ${c.exit_m} 米计为及时。分数为及时轮次占可判定轮次的百分比。点击末发、离开或阵亡时间定位。</p>
    <details class="provenance"><summary>评分依据与数据缺口</summary>
      <p class="subtle">仅跟踪到下轮开火、单位离场或终局。离开时间取首次记录到越界的时刻。未记录离开时显示最后一次仍在圈内的时长。采样间隔跨过时限且无法判断时不评分。敌方炮兵击毁以战报击杀者的职责和阵营为准，阵亡只归入末轮。原地遭反炮还要求已判迟缓、未见离开、轨迹未中断且阵亡前 ${c.death_position_max_age_ms/1000} 秒内有圈内记录。无法确认对方开火动机和未转移是否导致阵亡。</p>
      <p class="subtle">全局 · 弹种不明 ${skipped.unknown_ammo ?? 0} · 来源冲突 ${(skipped.unverified_launch ?? 0)+(skipped.unmatched_shots ?? 0)} · 重复发射 ${skipped.duplicate_launch ?? 0} · 生命周期外 ${skipped.outside_life ?? 0} · 缺轨迹或中断 ${skipped.track_unresolved ?? 0} 轮</p></details>
    <div class="table-wrap scroll-table"><table><thead><tr><th>单位与轮次</th><th>末发与发数</th><th>原位滞留</th><th>本轮后续</th></tr></thead><tbody>${rows || emptyRow(4, "没有符合筛选条件的轮次。")}</tbody></table></div>`;
}

function navigateScoot(action, id) {
  const row = state.detail?.analysis?.diagnostics?.scoot?.salvos[id];
  if (!row) return;
  const moved = action === "scoot-exit", death = action === "scoot-death";
  const t = moved ? row.last_s + row.exit_s : death ? row.death_s : row.last_s;
  const origin = row.origin && point(...row.origin);
  const dest = row.exit_point && point(...row.exit_point);
  const casualty = death && state.deathById?.get(row.net_id);
  const location = death ? (casualty && point(casualty.map_x, casualty.map_z)) : moved ? dest : origin;
  const radius = state.detail.analysis.diagnostics.scoot.config.exit_m;
  state.positions = [];
  focusAt({t, point: location || null, radius_m: !death && !moved ? radius : null,
    path: moved && origin && dest ? [origin, dest] : [], snapshotOnly: true, members: [row.net_id],
    label: `${row.unit_name} #${row.net_id} · 第 ${row.salvo} 轮 · ${death ? "阵亡" : moved ? "离开原位" : "末发"}${location ? "" : " · 缺少位置"}`});
}

function renderEconomy() {
  const view = economyView();
  $("economyScope").textContent = state.player == null ? "双方全部玩家" : playerName(state.player);
  if (!view) {
    $("economyReport").innerHTML = empty("缺少经济分析。请用原回放重新导入，或运行 prepare 更新旧战报。");
    return;
  }
  const {tempo, supply} = view;
  const markers = state.detail.analysis.diagnostics.economy.score_updates;
  const evidence = markers.map(marker => `<li>${fmtTime(marker.battle_s, 3)} · 流时间 ${marker.stream_ms} ms ·
    <code>${escapeHtml(marker.payload_hex)}</code></li>`).join("");
  const peak = Math.max(1, ...tempo.points_by_bin);
  const chart = tempo.points_by_bin.map((cost, i) => {
    const label = fmtTime(i * tempo.bin_s);
    const title = `${label} 起 · ${fmt(cost)} 点`;
    return `<button type="button" data-action="tempo-bin" data-id="${i}" title="${title}" aria-label="${title}">
      <span>${cost || "·"}</span><i style="height:${72 * cost / peak}px"></i><small>${label}</small></button>`;
  }).join("");
  const periods = tempo.periods.map((period, i) => {
    const label = period.has_marker ? `阶段 ${i + 1}` : tempo.periods.length > 1 ? "尾段" : "全局";
    const start = period.end_s - period.window_s;
    const entries = period.window_units.map((unit, j) =>
      `<li>${button("tempo-unit", `${i}-${j}`, fmtTime(unit.spawn_s, 1), "link")}
      ${escapeHtml(unitName(unit.net_id))} #${unit.net_id} · ${fmt(unit.points)} 点 ·
      首次开火或扣血 ${fmtTime(unit.contact_s, 1)}</li>`).join("");
    return `<tr><td>${label} · ${timeRange(period.start_s, period.end_s)}<br>
      <small>${period.has_marker ? "疑似结算" : "未确认结算"}</small></td><td>${fmt(period.points)}</td>
      <td>${fmt(period.previous_points)}</td>
      <td>${button("tempo-window", i, `${fmt(period.window_points)} 点 · ${fmtTime(start, 1)} 起`, "link")}
      ${entries ? `<details><summary>查看 ${period.window_units.length} 个单位</summary><ul class="evidence-points">${entries}</ul></details>` : ""}</td>
      <td>${fmt(period.active_points)} 点</td></tr>`;
  }).join("");
  const groups = {artillery: "火炮与远程火力", air_defense: "防空", other: "其他职责", unknown: "职责未知"};
  const consumers = supply.consumers.map(row =>
    `<tr><td>${escapeHtml(unitName(row.net_id))} #${row.net_id}<br><small>${escapeHtml(playerName(state.unitById.get(row.net_id)?.owner_player_id))}</small></td>
    <td>${groups[row.group]}</td><td>${fmt(row.kg)}</td><td>${fmt(row.hp_gained)}</td><td>${fmt(row.shots)}</td></tr>`).join("");
  $("economyReport").innerHTML = `
    <p class="subtle">回放统计 · 按实际生成时间统计每 ${fmt(tempo.bin_s)} 秒的出兵点数，含后续退场单位，末栏截至终局。点击柱形回看。</p>
    <div class="tempo-chart">${chart}</div>
    <p class="subtle">规则推断 · 以比分更新消息作为候选结算时刻。末窗取每段最后 120 秒，短段取整段。前窗为紧邻末窗的等长区间，时间不足时留空。末窗开火或扣血仅计本段结束前有记录的新增单位成本，未观察到交战的单位仍可能承担掩护或运输。</p>
    ${tempo.excluded_units ? `<p class="notice">缺少可用生成时间或超出战斗范围 · ${tempo.excluded_units} 个单位、${fmt(tempo.excluded_points)} 点未计入。</p>` : ""}
    <div class="table-wrap"><table><thead><tr><th>开战时间</th><th>本段投入</th><th>前窗投入</th><th>末窗投入</th><th>末窗单位已开火或扣血</th></tr></thead><tbody>${periods}</tbody></table></div>
    <details class="provenance"><summary>核对候选结算消息 · ${markers.length} 条</summary>
      <p class="subtle">依据 00/51 消息中类型为 0x0D 的 16 字节记录，按开战零点换算时间。有效时刻超过三个时只显示全局统计。缺少记录时不补齐阶段。</p>
      <ul class="evidence-points">${evidence}</ul>
    </details>
    <h3 class="flow-heading">补给去向与队友互助</h3>
    ${facts([["战报总消耗", `${fmt(supply.reported_kg)} kg`], ["来自队友", `${fmt(supply.from_allies_kg)} kg`],
      ["队友供给占比", pct(supply.ally_share)], ["供队友消耗", `${fmt(supply.by_allies_kg)} kg`]])}
    <div class="bars">${Object.entries(groups).map(([key, label]) => {
      const kg = supply.groups_kg[key];
      const share = supply.known_kg > 0 ? kg / supply.known_kg : null;
      return `<div class="bar-row flow-row"><span>${label}</span><div class="bar-track"><span class="bar-fill" style="width:${(share || 0) * 100}%"></span></div><span>${fmt(kg)} kg · ${pct(share)}</span></div>`;
    }).join("")}</div>
    <p class="subtle">战报按消耗单位统计，职责来自静态字典。占比以单位已知消耗 ${fmt(supply.known_kg)} kg 为分母。队友供给已包含在总消耗中。HP 回升和开火记录仅供复核，无法据此拆分维修与补弹重量。</p>
    ${supply.missing_units || supply.difference_kg !== 0 ? `<p class="notice">消耗缺失 ${supply.missing_units} 个单位 · 战报总量减已知单位合计 ${signed(supply.difference_kg)} kg</p>` : ""}
    <details><summary>按消耗量查看单位证据 · ${supply.consumers.length} 个</summary>
      <div class="table-wrap scroll-table"><table><thead><tr><th>消耗单位</th><th>职责分组</th><th>消耗 kg</th><th>累计 HP 回升</th><th>开火记录</th></tr></thead>
        <tbody>${consumers || emptyRow(5, "未记录正消耗。")}</tbody></table></div>
    </details>`;
}

function navigateTempo(action, id) {
  const tempo = economyView()?.tempo;
  if (!tempo) return;
  const [i, j] = id.split("-").map(Number);
  if (action === "tempo-bin") {
    focusAt({t: i * tempo.bin_s, label: `出兵投入 · ${fmt(tempo.points_by_bin[i])} 点`, snapshotOnly: true});
    return;
  }
  const period = tempo.periods[i];
  if (action === "tempo-window") {
    focusAt({t: period.end_s - period.window_s, label: "本段出兵末窗", snapshotOnly: true});
  } else if (action === "tempo-unit") {
    const unit = period.window_units[j];
    focusAt({t: unit.spawn_s, label: `${unitName(unit.net_id)} · 生成`, members: [unit.net_id], spawnUnit: unit.net_id, snapshotOnly: true});
  }
}

const siteNames = {atgm: "反坦克导弹", recon: "静默侦察", sam: "远程防空", artillery: "火炮与远程火力", supply: "补给堆"};
const controlNames = {leading: "领先", even: "持平", trailing: "落后", unknown: "未知"};
const siteFields = {siteTeam: "team", sitePhase: "phase", siteControl: "control", siteMin: "elo_min", siteMax: "elo_max"};

function clearSiteFilters() {
  for (const id of Object.keys(siteFields)) $(id).value = "";
  $("siteUnknown").checked = false;
}

function resetSites(kind = "") {
  state.siteRequest++;
  state.siteGrid = null;
  state.sight = null;
  state.sightIndex = state.gunIndex = 0;
  const sight = kind === "sight";
  if (!sight) state.sightPoint = null;
  $("mapCanvas").classList?.toggle("sight-mode", sight);
  $("sightSide").hidden = !sight;
  $("siteSide").hidden = sight;
  $("siteKind").value = kind;
  if (!kind) clearSiteFilters();
  for (const id of [...Object.keys(siteFields), "siteUnknown", "siteClear"]) $(id).disabled = !kind;
  if (sight) $("siteTeam").disabled = true;
  $("siteMin").disabled = $("siteMax").disabled = !kind || $("siteUnknown").checked;
  $("siteSummary").textContent = "";
  $("siteResults").innerHTML = "";
  $("siteDetails").hidden = true;
  $("siteDetails").open = false;
  if (state.focus?.siteCell) {
    state.focus = null;
    $("mapFocusLabel").textContent = "";
  }
}

async function loadSites() {
  const kind = $("siteKind").value;
  resetSites(kind);
  if (kind) showSupplyGrid(false);
  drawMap();
  if (!kind) return;
  const query = new URLSearchParams({kind});
  for (const [id, key] of Object.entries(siteFields)) {
    const field = $(id);
    if (field.disabled) continue;
    if (field.validity && !field.validity.valid) {
      $("siteSummary").textContent = "请输入非负的 ELO 分数。";
      return;
    }
    if (field.value !== "") query.set(key, field.value);
  }
  if ($("siteUnknown").checked) query.set("elo_unknown", "true");
  if (query.has("elo_min") && query.has("elo_max") && +query.get("elo_min") >= +query.get("elo_max")) {
    $("siteSummary").textContent = "ELO 上限必须大于下限，上限分数不计入。";
    return;
  }
  if (kind === "sight") {
    if (!state.sightPoint) {
      $("siteSummary").textContent = "请选择我方阵营，点击地图上的受击位置。阶段、控点和 ELO 只筛选对方历史阵地。";
      return;
    }
    query.delete("kind");
    query.set("team", $("sightTeam").value);
    query.set("x", state.sightPoint.x);
    query.set("z", state.sightPoint.z);
  }
  $("siteSummary").textContent = "正在统计本地历史点位…";
  const request = state.siteRequest;
  try {
    if (kind === "sight") {
      const data = await api(`/api/matches/${fightId()}/sightlines?${query}`);
      if (state.siteRequest !== request) return;
      state.sight = data;
      renderSightlines();
      drawMap();
      return;
    }
    const grid = await api(`/api/matches/${fightId()}/hotspots?${query}`);
    if (state.siteRequest !== request) return;
    state.siteGrid = grid;
    if (!state.detail.map?.bounds) state.mapBounds = null;
    const scope = `${grid.match_count} 局可用 · ${grid.matched_match_count} 局命中`;
    const limit = grid.matched_match_count === 1 ? " · 仅 1 局，暂不能判断跨局频率" : "";
    const missing = grid.missing_matches ? ` · ${grid.missing_matches} 局缺新版分析或字典，请补齐资源并重算` : "";
    const noun = kind === "supply" ? "个补给堆" : "个单位";
    $("siteSummary").textContent = `本地同图同版本 · ${scope} · ${grid.site_count} ${noun}${limit}${missing}。${grid.cell_m} 米网格内样本越多，紫色越亮。`;
    $("siteDetails").hidden = false;
    $("siteDetails").open = true;
    renderSites(grid);
    drawMap();
  } catch (error) {
    if (state.siteRequest === request) $("siteSummary").textContent = `点位加载失败 · ${error.message}`;
  }
}

function renderSites(grid) {
  const supply = grid.kind === "supply";
  const method = supply ? "每堆取首次有效世界坐标及记录时间。爆炸数按移除码 0x14 统计。"
    : grid.kind === "recon"
    ? "侦察步兵或狙击手全局无开火、导弹发射、战报伤害和击杀记录。按驻留起点筛选，再取距起点 30 米内持续至少 60 秒的最长轨迹，无法确认实际点亮。"
    : "按发射时刻、弹种与单位职责筛选。每个单位取记录最多的一格，并列时取最早一格。位置取发射时或此前最后记录的世界坐标，可能长时间未更新。";
  const skipped = grid.diagnostics;
  const coverage = [
    ["补给堆缺坐标", skipped.unlocated_supply],
    ["导弹来源未核实", skipped.unverified_source], ["重复导弹", skipped.duplicate_launch],
    ["无法定位或不在生命周期内", skipped.unlocated_or_outside_life],
    ["缺少弹种", skipped.missing_ammo], ["缺少职责", skipped.missing_role],
    ["单位未匹配", skipped.unmatched_unit], ["未达到驻留条件", skipped.no_observed_hold],
  ].filter(([, count]) => count).map(([name, count]) => `${name} ${fmt(count)}`).join(" · ");
  const rows = grid.cells.map((cell, i) => {
    const evidence = cell.evidence.map((site, j) => {
      const phase = site.phase ? `Phase ${site.phase}` : "阶段未知";
      const score = site.objectives ? `Alpha ${site.objectives[0]} ∶ ${site.objectives[1]} Bravo` : "数量未知";
      const rating = hasNumber(site.elo_before) ? site.elo_before : "未知";
      const basis = supply ? ({exploded: "爆炸", open: "未见移除", other: "其他移除", unknown: "移除原因未知"})[site.outcome]
        : site.source === "track" ? `驻留 ${seconds(site.hold_s)}`
        : `${site.source === "missile" ? "导弹实体" : "开火事件"} #${site.event_id} · ${escapeHtml(site.ammo_name)} · 位置提前 ${fmt(site.position_age_ms)} ms · 本格 ${site.event_count}/${site.total_events} 条`;
      return `<li>${button("site-evidence", `${i}-${j}`, `#${site.fight_id} · ${fmtTime(site.battle_s, 1)}`, "link")}
        ${teamName(site.team_id)} · ${escapeHtml(site.unit_name)} #${site.net_id} · ELO ${rating}<br>
        ${phase} · 控点${controlNames[site.control]}（${score}）<br>${basis}</li>`;
    }).join("");
    const results = supply ? `<td>${cell.explosion_count}</td>`
      : `<td>${pct(cell.survival_rate)}<br><small>${cell.survived} 存活 · ${cell.killed} 阵亡 · ${cell.refunded} 退场</small></td>
        <td>${fmt(cell.kill_value)} 点</td>`;
    return `<tr><td>${button("site-cell", i, `(${cell.center_x}, ${cell.center_z})`, "link")}
      <details><summary>查看回放证据</summary><ul class="evidence-points">${evidence}</ul></details></td>
      <td>${cell.match_count} / ${cell.site_count}</td>${results}</tr>`;
  }).join("");
  const headers = supply ? "<th>局数 / 堆数</th><th>爆炸堆数</th>" : "<th>局数 / 单位</th><th>终局存活率</th><th>整局击毁价值</th>";
  const outcome = supply ? "" : "存活率按终局统计，击毁价值取整局战报，无法归因到此位置。";
  $("siteResults").innerHTML = `<p class="subtle">规则推断 · ${method} ${outcome} 阶段来自候选结算时间，控点按记录当时所属方与对方的已占据点数比较。ELO 取所属玩家赛前分，机器人归入未知。点击证据时间打开回放。</p>
    ${coverage ? `<p class="subtle">可用对局的全部阵营及图层 · ${coverage}</p>` : ""}
    ${rows ? `<div class="table-wrap scroll-table"><table><thead><tr><th>网格中心与证据</th>${headers}</tr></thead><tbody>${rows}</tbody></table></div>` : empty("当前范围没有符合条件的点位。")}`;
}

function renderSightlines() {
  const data = state.sight;
  const issues = data.diagnostics;
  const blocked = (issues.terrain_blocked ?? 0) + (issues.structure_blocked ?? 0);
  const missing = data.missing_matches ? ` · ${data.missing_matches} 局缺新版分析或字典` : "";
  const status = {ready: "静态地形", partial: "部分地形缺失", unavailable: "无地形，仅核对距离"};
  $("siteSummary").textContent = `射界反查 · ${teamName(data.team)} 视角 · ${data.match_count} 局可用${missing} · ${status[data.terrain]} · ${data.candidate_count} 个候选，显示 ${data.candidates.length} 个。点击地图可换点。黄色十字为所选位置，红色为对方候选，青色为己方历史炮位。虚线表示视线未知。`;
  const rows = data.candidates.map((row, i) => {
    const label = `${i + 1} · ${siteNames[row.kind]} · ${row.unit_name}`;
    const source = row.kind === "recon" ? `驻留 ${seconds(row.hold_s)}`
      : `${escapeHtml(row.ammo_name)} · 坐标提前 ${fmt(row.position_age_ms)} ms`;
    const building = row.structure_height_m > 0 ? " · 与建筑栅格重叠" : "";
    return `<tr class="${i === state.sightIndex ? "sight-selected" : ""}">
      <td>${button("sight-pick", i, label, "link")}<br><small>${source}${building}</small></td>
      <td>${row.match_count} 局 / ${row.unit_count} 个</td>
      <td>${fmt(row.distance_m)} 米 · ${row.los.status === "clear" ? "模型通视" : "视线未知"}<br>
      <small>${row.kind === "recon" ? "视距" : "射程"} ${fmt(row.min_m)}–${fmt(row.max_m)} 米 · 穿林 ${fmt(row.los.forest_m)} 米</small></td>
      <td>${button("sight-replay", i, `#${row.fight_id} · ${fmtTime(row.battle_s, 1)}`, "link")}</td></tr>`;
  }).join("");
  const active = data.candidates[state.sightIndex];
  const guns = active?.guns.map((gun, i) => `<tr class="${i === state.gunIndex ? "sight-selected" : ""}">
    <td>${button("sight-gun", i, `${i + 1} · ${gun.unit_name}`, "link")}<br><small>${escapeHtml(gun.ammo_name)} · ${fmt(gun.speed_m_s)} 米/秒</small></td>
    <td>${gun.match_count} 局 / ${gun.unit_count} 个</td>
    <td>${fmt(gun.distance_m)} 米<br><small>射程 ${fmt(gun.min_m)}–${fmt(gun.max_m)} 米</small></td>
    <td>${seconds(gun.flight_s)}</td>
    <td>${button("sight-gun-replay", i, `#${gun.fight_id} · ${fmtTime(gun.battle_s, 1)}`, "link")}</td></tr>`).join("");
  $("siteDetails").hidden = false;
  $("siteDetails").open = true;
  $("siteResults").innerHTML = `<p class="subtle">规则推断 · 对方按阶段、控点和 ELO 筛选，己方取同图同版本全部历史炮位。按 ${data.cell_m} 米网格统计，优先显示模型通视、出现局数和单位数较多的格子。每格取离目标最近的合格记录。选点高度 ${data.target_height_m} 米，烟幕、建筑破坏和驻楼高度未建模。历史记录无法确认本次射手或实际点亮。</p>
    <p class="subtle">按单位、位置和弹种去重 · 地形或建筑遮挡 ${blocked} · 距离或穿林超限 ${(issues.outside_range ?? 0) + (issues.vision_exceeded ?? 0)} · 射程或视距未知 ${issues.range_unknown ?? 0} · 排除烟幕等不支持弹种 ${issues.unsupported_ammo ?? 0}</p>
    ${rows ? `<div class="table-wrap scroll-table"><table><thead><tr><th>选择对方阵地</th><th>样本</th><th>至选点平距与视线</th><th>回看</th></tr></thead><tbody>${rows}</tbody></table></div>
      <h4>己方历史炮位 → 候选 ${state.sightIndex + 1} · 射程内 ${active.gun_cell_count} 格</h4>
      ${guns ? `<div class="table-wrap scroll-table"><table><thead><tr><th>选择炮位</th><th>样本</th><th>至候选平距</th><th>估算飞行</th><th>回看</th></tr></thead><tbody>${guns}</tbody></table></div>` : empty("没有满足该候选距离的历史间射炮位。")}
      <p class="subtle">模型估算 · 最多显示 5 格。时间以炮位至所选候选点的平距除以游戏静态弹速，未计弧线、瞄准、装填与飞行加速。双方记录可能来自不同时间或不同对局。</p>`
      : empty("未找到范围内的历史记录。可换点、调整我方阵营或清空条件。")}`;
}

function drawSightlines(ctx, projection) {
  if (!state.sightPoint) return;
  const {x, z} = projection;
  const px = x(state.sightPoint.x), pz = z(state.sightPoint.z);
  const sites = state.sight?.candidates ?? [];
  const active = sites[state.sightIndex];
  ctx.save();
  function mark(row, i, selected, color, destX, destZ, dashed) {
    const sx = x(row.x), sz = z(row.map_z);
    ctx.strokeStyle = color;
    ctx.lineWidth = selected ? 2.5 : 1;
    ctx.globalAlpha = selected ? 1 : .6;
    ctx.setLineDash(dashed ? [5, 5] : []);
    ctx.beginPath();
    ctx.moveTo(sx, sz);
    ctx.lineTo(destX, destZ);
    ctx.stroke();
    ctx.setLineDash([]);
    ctx.fillStyle = "#091015";
    ctx.beginPath();
    ctx.arc(sx, sz, selected ? 12 : 9, 0, 2 * Math.PI);
    ctx.fill();
    ctx.stroke();
    ctx.fillStyle = color;
    ctx.font = "bold 12px system-ui";
    ctx.textAlign = "center";
    ctx.fillText(String(i + 1), sx, sz + 4);
  }
  if (active) {
    active.guns.forEach((gun, i) => mark(gun, i, i === state.gunIndex, "#4de1d0", x(active.x), z(active.map_z), false));
    sites.forEach((row, i) => {
      if (row !== active) mark(row, i, false, "#ff8585", px, pz, row.los.status !== "clear");
    });
    mark(active, state.sightIndex, true, "#ff8585", px, pz, active.los.status !== "clear");
  }
  ctx.beginPath();
  ctx.moveTo(px - 10, pz); ctx.lineTo(px + 10, pz);
  ctx.moveTo(px, pz - 10); ctx.lineTo(px, pz + 10);
  ctx.strokeStyle = "#f3c969";
  ctx.lineWidth = 3;
  ctx.stroke();
  ctx.restore();
}

function sightAction(action, index) {
  const sites = state.sight?.candidates;
  if (!sites) return;
  const gun = action.startsWith("sight-gun");
  const row = gun ? sites[state.sightIndex]?.guns[index] : sites[index];
  if (!row) return;
  if (action.endsWith("replay")) return replaySite(row);
  if (!gun) state.sightIndex = index;
  state.gunIndex = gun ? index : 0;
  renderSightlines();
  drawMap();
  $("mapCanvas").scrollIntoView({block: "nearest"});
}

async function navigateSite(action, id) {
  const [i, j] = id.split("-").map(Number);
  const grid = state.siteGrid;
  const cell = grid?.cells[i];
  if (!cell) return;
  if (action === "site-cell") {
    focusAt({t: state.t, label: `${siteNames[grid.kind]} · ${cell.match_count} 局 · ${cell.site_count} ${grid.kind === "supply" ? "堆" : "个单位"}`,
      point: point(cell.center_x, cell.center_z), siteCell: true});
    return;
  }
  return replaySite(cell.evidence[j]);
}

async function replaySite(site) {
  if (!site) return;
  if (fightId() !== site.fight_id) {
    const expected = state.matchRequest + 1;
    await loadMatch(site.fight_id);
    if (state.matchRequest !== expected || fightId() !== site.fight_id) return;
  }
  focusAt({t: site.battle_s, label: `${site.unit_name} #${site.net_id} · ${siteNames[site.kind]}`,
    point: point(site.x, site.map_z), members: [site.net_id], snapshotOnly: true, siteCell: true});
}

async function loadSupplies(detail) {
  state.supplies = null;
  showSupplyGrid(false);
  $("supplyToggle").disabled = true;
  $("supplyAudit").textContent = "正在核对补给记录…";
  $("supplyGrid").replaceChildren();
  try {
    const report = await api(`/api/matches/${detail.match.fight_id}/supplies`);
    if (state.detail !== detail) return;
    state.supplies = report;
    renderSupplyAudit(report.audit);
    const grid = report.hotspots;
    if (!detail.map?.bounds && grid.cells.length) {
      state.mapBounds = null;
      drawMap();
    }
    $("supplyToggle").disabled = !grid.cells.length;
    $("supplyLegend").textContent = `本地历史 · ${grid.match_count} 局 · ${grid.cell_m} 米网格 · 金色越亮表示放置次数越多，包含全场各时刻`;
    $("supplyGrid").innerHTML = `<p>同地图、同客户端版本，双方合计 · ${grid.match_count} 局有坐标 · ${grid.site_count} 个补给堆 · ${grid.unlocated_count} 个缺坐标</p>
      <p class="subtle">${grid.match_count === 1 ? "目前仅一局，无法判断跨局频率。" : ""}每堆取最后记录的位置。点击 ${grid.cell_m} 米网格中心查看热图，颜色按放置次数显示。爆炸次数仅代表样本记录。</p>
      ${grid.cells.length ? `<div class="table-wrap scroll-table"><table><thead><tr><th>网格中心 (x, z)</th><th>出现局数</th><th>放置次数</th><th>爆炸次数</th><th>比赛 ID</th></tr></thead>
        <tbody>${grid.cells.map((cell, i) => `<tr><td>${button("supply-cell", i, `(${cell.center_x}, ${cell.center_z})`, "link")}</td>
        <td>${cell.match_count}</td><td>${cell.site_count}</td><td>${cell.explosion_count}</td><td>${escapeHtml(cell.fight_ids.join(" · "))}</td></tr>`).join("")}</tbody></table></div>` : empty("暂无可定位的补给堆。")}`;
  } catch (error) {
    if (state.detail === detail) $("supplyAudit").textContent = `无法读取补给记录 · ${error.message}`;
  }
}

function renderSupplyAudit(audit) {
  const {outcomes, events} = audit;
  if (!audit.site_count) {
    $("supplyAudit").textContent = state.detail.semantic.entities ? "本局没有补给堆记录。" : "本局缺少实体数据，无法核对补给堆。";
    return;
  }
  const summary = facts([
    ["爆炸 / 补给堆总数", `${outcomes.exploded} / ${audit.site_count}`],
    ["其他移除 / 未移除 / 未知", `${outcomes.other} / ${outcomes.open} / ${outcomes.unknown}`],
    [`爆炸前已知库存 · ${audit.known_stock_count} 堆`, `${fmt(audit.known_stock_kg)} kg`],
    ["附近友军阵亡 · 去重", `${audit.nearby_victim_count} 个 · 已知 ${fmt(audit.nearby_known_cost_points)} 点${audit.nearby_unknown_cost_count ? ` · ${audit.nearby_unknown_cost_count} 个成本未知` : ""}`],
  ]);
  const rows = events.map((event, i) => {
    const losses = event.nearby_deaths.map(d =>
      `${escapeHtml(unitName(d.victim_net_id))} #${d.victim_net_id} · ${fmt(d.cost_points)} 点 · ${fmt(d.distance_m)} 米 · ${signed(d.delta_s)} 秒
       <br><small>战报击杀者 ${escapeHtml(unitName(d.killer_net_id))} #${d.killer_net_id}</small>
       ${d.hp_drops.length ? `<details><summary>窗口内扣血 · ${d.hp_drops.length} 次</summary>
         ${d.hp_drops.map(h => `<small>#${h.event_idx} · ${signed(h.delta_ms)} ms · 扣除 ${fmt(h.amount)} HP</small>`).join("<br>")}</details>`
    : "<br><small>窗口内无扣血记录</small>"}`).join("<br>");
    return `<tr><td>${hasNumber(event.battle_s) ? button("supply-event", i, fmtTime(event.battle_s, 1), "link") : "时间未知"}
        <br><small>#${event.net_id} · ${escapeHtml(event.removal_reason_hex)}</small></td>
      <td>${escapeHtml(playerName(event.owner_player_id))}<br><small>${teamName(event.team_id)}</small></td>
      <td>${fmt(event.stock_kg)}<br><small>${hasNumber(event.stock_age_s) ? `提前 ${seconds(event.stock_age_s)} 记录` : "库存未知"}</small></td>
      <td>${event.can_compare ? losses || "未发现" : "缺少时间、位置或队伍信息"}
        ${event.unlocated_death_count ? `<br><small>同期另有 ${event.unlocated_death_count} 个友军阵亡缺少坐标</small>` : ""}</td></tr>`;
  }).join("");
  $("supplyAudit").innerHTML = summary + `<p class="subtle">回放记录 · 按移除码 0x14 识别爆炸。库存取移除前最后一次记录，可能长时间未更新。<br>
    规则筛选 · 核对前后 ${audit.window_s} 秒、${audit.radius_m} 米内有坐标的友军战损。位置取战报阵亡时或之前最后一次记录，战报时间精确到秒，扣血按毫秒记录。负值表示早于爆炸。仅凭时空接近无法确认爆炸致死。</p>
    ${rows ? `<div class="table-wrap scroll-table"><table><thead><tr><th>爆炸时间 / 堆编号与原码</th><th>所属玩家</th><th>库存 kg</th><th>附近友军阵亡 / 时间差</th></tr></thead><tbody>${rows}</tbody></table></div>` : empty("未发现爆炸移除记录。")}`;
}

function showSupplyGrid(visible) {
  if (visible) resetSites();
  state.showSupplies = visible;
  $("supplyToggle").setAttribute("aria-pressed", String(visible));
  $("supplyToggle").textContent = visible ? "关闭补给热图" : "补给热图";
  $("supplyLegend").hidden = !visible;
  if (!visible && state.focus?.supplyCell) {
    state.focus = null;
    $("mapFocusLabel").textContent = "";
  }
}

function drawSupplyGrid(ctx, projection, grid) {
  const rgb = grid.kind ? "184, 132, 255" : "255, 180, 48";
  const half = grid.cell_m / 2;
  const size = grid.cell_m * projection.scale;
  const peak = grid.cells.reduce((max, cell) => Math.max(max, cell.site_count), 1);
  for (const cell of grid.cells) {
    const x = projection.x(cell.center_x - half);
    const y = projection.z(cell.center_z - half);
    ctx.fillStyle = `rgba(${rgb}, ${.14 + .58 * cell.site_count / peak})`;
    ctx.fillRect(x, y, size, size);
    ctx.strokeStyle = grid.kind ? "#e3caffbb" : "#ffe59a99";
    ctx.lineWidth = 1;
    ctx.strokeRect(x, y, size, size);
  }
}

function summarizeROI(rows) {
  const groups = new Map();
  const fields = ["cost", "supply_cost_points", "supply_kg", "refund_value", "net_investment",
    "confidence_weighted_direct_value", "residual_estimated_value", "estimated_damage_value",
    "reported_damage", "direct_hp_damage", "kill_count", "kill_value"];
  for (const row of rows) {
    if (!groups.has(row.unit_type_id)) {
      groups.set(row.unit_type_id, {
        name: row.name, role: row.role, category: row.category, count: 0,
        warnings: new Set(), refundUnknown: false, anyDirect: false,
        ...Object.fromEntries(fields.map(field => [field, 0])),
      });
    }
    const group = groups.get(row.unit_type_id);
    group.count++;
    for (const field of fields) group[field] += row[field] ?? 0;
    for (const warning of row.warnings ?? []) group.warnings.add(warning);
    group.refundUnknown ||= group.warnings.has("refund_amount_unavailable");
    group.anyDirect ||= row.direct_economic_roi != null;
  }
  return [...groups.values()].map(group => {
    const valid = !group.refundUnknown && group.net_investment > 1e-9;
    return {
      ...group,
      estimated_economic_roi: valid ? group.estimated_damage_value / group.net_investment : null,
      direct_economic_roi: valid && group.anyDirect ? group.confidence_weighted_direct_value / group.net_investment : null,
      attribution_coverage: group.reported_damage > 0 ? Math.min(1, group.direct_hp_damage / group.reported_damage) : null,
    };
  }).sort((a, b) => (b.estimated_economic_roi ?? -1) - (a.estimated_economic_roi ?? -1));
}

function renderROI() {
  const rows = perspective(state.roi).filter(unitMatchesSearch);
  const values = $("roiView").value === "type" ? summarizeROI(rows) : rows;
  $("roiRows").innerHTML = values.map(value => {
    const count = value.count === undefined ? `#${value.net_id}` : `${value.count} 个实例`;
    const warnings = Array.from(value.warnings ?? [], warning => escapeHtml(labelFor(roiWarnings, warning))).join("<br>");
    return `<tr>
      <td>${value.count === undefined ? button("roi-evidence", value.net_id, value.name, "link") : escapeHtml(value.name)}
        <small>${count}</small><br><small>${escapeHtml(roleText(value))}</small></td>
      <td>${fmt(value.cost)} + ${fmt(value.supply_cost_points)} − ${fmt(value.refund_value)}<br><small>补给 ${fmt(value.supply_kg)} kg</small></td>
      <td>${fmt(value.net_investment)}</td>
      <td>${fmt(value.estimated_damage_value)}<br><small>${fmt(value.confidence_weighted_direct_value)} + ${fmt(value.residual_estimated_value)}</small></td>
      <td>${fmt(value.estimated_economic_roi)}</td><td>${fmt(value.direct_economic_roi)}</td>
      <td>${pct(value.reported_damage > 0 ? value.attribution_coverage : null)}</td>
      <td>${fmt(value.kill_count)} / ${fmt(value.kill_value)}</td><td class="method">${warnings || "—"}</td>
    </tr>`;
  }).join("") || emptyRow(9, "当前视角没有 ROI 分析。");
}

function closeRoiEvidence() {
  state.roiRequest++;
  state.roiEvidence = [];
  $("roiDetail").hidden = true;
}

async function inspectRoiEvidence(id) {
  const unit = state.unitById.get(Number(id));
  if (!unit) return;
  const request = ++state.roiRequest;
  const detail = $("roiDetail");
  detail.hidden = false;
  detail.innerHTML = `<div class="panel-title"><h3 tabindex="-1">${escapeHtml(unit.name)} #${id} · 直接伤害归因</h3>
    ${button("roi-close", id, "关闭", "quiet")}</div><div id="roiEvidenceRows" role="status">正在读取扣血记录…</div>`;
  detail.scrollIntoView({block: "start"});
  detail.querySelector("h3").focus({preventScroll: true});
  try {
    const rows = await api(`/api/matches/${fightId()}/roi/${id}/evidence`);
    if (request !== state.roiRequest) return;
    state.roiEvidence = rows;
    const content = rows.map((row, index) => `<tr>
      <td>${button("roi-event", index, fmtTime(row.battle_s, 1), "link")}</td>
      <td>${escapeHtml(unitName(row.victim_net_id))} <small>#${row.victim_net_id}</small></td>
      <td>${fmt(row.amount)}</td><td>${pct(row.attribution_confidence)}</td>
      <td>${fmtTime(row.shot_s, 1)} <small>shot:${row.shot_idx} · damage:${row.damage_idx}</small></td>
      <td class="method">${escapeHtml(row.attribution_method)}</td>
    </tr>`).join("") || emptyRow(6, "该单位没有可回溯的直接伤害归因。");
    $("roiEvidenceRows").innerHTML = `<div class="table-wrap scroll-table"><table><thead><tr>
      <th>扣血时间</th><th>受损单位</th><th>扣血量</th><th>置信度</th><th>开火时间 / 记录</th><th>归因方法</th>
    </tr></thead><tbody>${content}</tbody></table></div>`;
  } catch (error) {
    if (request === state.roiRequest) $("roiEvidenceRows").textContent = `无法读取归因记录 · ${error.message}`;
  }
}

function renderEngagements() {
  $("engagementRows").innerHTML = state.engagements.map(item => {
    const alpha = item.teams.find(team => team.team === 0);
    const bravo = item.teams.find(team => team.team === 1);
    const exchange = (bravo?.lost_value ?? 0) - (alpha?.lost_value ?? 0);
    return `<tr class="${state.engagement?.id === item.engagement_id ? "selected" : ""}">
      <td>${button("inspect", item.engagement_id, timeRange(item.start_s, item.end_s), "link")}</td>
      <td>${escapeHtml(item.nearest_objective ?? "—")}</td><td>${fmt(item.event_count)}</td>
      <td>${fmt(alpha?.committed_value ?? 0)} / ${fmt(alpha?.lost_value ?? 0)}</td>
      <td>${fmt(bravo?.committed_value ?? 0)} / ${fmt(bravo?.lost_value ?? 0)}</td>
      <td class="${exchange < 0 ? "negative" : "positive"}">${signed(exchange)}</td><td>${fmt(item.supply_burned_kg)}</td>
      <td>${teamName(item.objective_flipped_to)}</td></tr>`;
  }).join("") || emptyRow(8, "当前回放没有交战切片。");
}

const eventTypes = {shot: "开火", damage: "扣血", death: "阵亡", supply: "补给", objective: "占点"};

function engagementTarget(item) {
  return {t: item.start_s, label: item.nearest_objective ? `${item.nearest_objective} 附近交战` : "局部交战",
    point: point(item.center_x, item.center_z), start: item.start_s, end: item.end_s,
    members: item.teams.flatMap(team => team.unit_net_ids ?? [])};
}

async function scanSectors() {
  const current = state.detail;
  $("scanSectors").disabled = true;
  $("sectorStatus").textContent = "正在核对各扇区的兵力变化与战损…";
  try {
    const data = await api(`/api/matches/${fightId()}/sector-signals`);
    if (state.detail !== current) return;
    state.sectorSignals = data.signals;
    $("sectorStatus").textContent = data.status === "ready"
      ? `规则推断 · ${data.engagement_count} 个切片 · ${data.signals.length} 条扇区提示` : "缺少地图或开战时间，无法划分扇区。";
    $("sectorSignals").innerHTML = data.signals.map((row, i) => {
      const label = row.status === "holding" ? `${teamName(1-row.strong_team)} 牵制` : `${teamName(row.strong_team)} 崩盘`;
      return button("sector-signal", i, `${fmtTime(row.start_s)} · ${row.name} · ${label}`);
    }).join("");
  } catch (error) {
    if (state.detail === current) $("sectorStatus").textContent = `无法读取扇区提示 · ${error.message}`;
  } finally {
    if (state.detail === current) $("scanSectors").disabled = false;
  }
}

async function inspectEngagement(id, sectorUid = null) {
  const item = state.engagementById.get(id);
  if (!item) return;
  const request = ++state.engagementRequest;
  state.engagement = {id, status: "正在读取事件序列…", events: []};
  focusAt(engagementTarget(item), false);
  renderEngagements();
  renderEngagementDetail(item);
  $("engagementDetail").scrollIntoView({block: "start"});
  $("engagementDetail").querySelector("h3").focus({preventScroll: true});
  try {
    const detail = await api(`/api/matches/${fightId()}/engagements/${encodeURIComponent(id)}`);
    if (request !== state.engagementRequest) return;
    state.engagement = {id, events: detail.events ?? [], density: detail.force_density, status: ""};
    renderEngagementDetail(item);
    if (sectorUid !== null) {
      const zone = $("engagementDetail").querySelector(`[data-zone="${sectorUid}"]`);
      if (zone) {
        zone.open = true;
        zone.scrollIntoView({block: "center"});
      }
    }
  } catch (error) {
    if (request !== state.engagementRequest) return;
    state.engagement.status = `无法读取事件序列 · ${error.message}`;
    renderEngagementDetail(item);
  }
}

function eventTarget(event) {
  return {t: event.battle_s, point: point(event.map_x, event.map_z), label: labelFor(eventTypes, event.event_type),
    members: [event.unit_net_id, event.target_net_id].filter(id => id != null)};
}

const densityPhases = {before: "战前", during: "交战中", end: "切片结束"};

function densityTable(snapshots, sectorIndex = null) {
  const rows = snapshots.map((sample, i) => {
    const time = sectorIndex === null ? timeButton("density-snapshot", i, sample.battle_s)
      : timeButton("sector-snapshot", `${sectorIndex}-${i}`, sample.battle_s);
    const label = `${densityPhases[sample.phase]} · ${time}`;
    if (!sample.has_world_positions) return `<tr><td>${label}</td><td colspan="4">此时刻缺少世界坐标</td></tr>`;
    const side = team => `${fmt(team.known_cost_points)} 点 · ${fmt(team.density_points_per_km2)} 点/km²
      <br><small>${fmt(team.unit_count)} 个地面单位</small>`;
    const owner = sectorIndex === null ? "" : `<br><small>控点 ${teamName(sample.owner)}</small>`;
    return `<tr><td>${label}${owner}</td><td>${side(sample.teams[0])}</td><td>${side(sample.teams[1])}</td>
      <td>${fmt(sample.alpha_bravo_ratio)}</td><td>${sample.unknown_type_count} / ${sample.unknown_cost_count} / ${sample.unknown_team_count}</td></tr>`;
  }).join("");
  return `<div class="table-wrap"><table><thead><tr><th>采样</th><th>Alpha</th><th>Bravo</th><th>点数比 Alpha / Bravo</th>
    <th>类型 / 成本 / 阵营未知</th></tr></thead><tbody>${rows}</tbody></table></div>`;
}

function renderEngagementDensity(density) {
  if (!density) return "";
  if (density.status !== "estimated") return '<p class="subtle">缺少世界位置，无法估算兵力密度。</p>';
  const local = `<h4>局部兵力密度</h4>
    <p class="subtle">模型估算 · 交战中心半径 ${fmt(density.radius_m)} 米 · 名义面积 ${fmt(density.area_km2)} km²。取采样时刻及以前最后记录的世界位置与已知部署点数。位置可能长期未更新，缺少世界坐标的单位不计入。</p>
    ${densityTable(density.snapshots)}`;
  if (!density.sectors?.length) return local + empty("缺少有效地图边界或占领区，无法划分扇区。");
  const sectors = density.sectors.map((sector, i) => {
    const a = sector.assessment;
    const labels = {balanced: "战前未形成明显优势", one_sided: "战前缺少双方可比兵力",
      incomplete: "数据不完整", no_signal: "未达到判定条件",
      collapse: `${teamName(a.strong_team)} 疑似优势崩盘`, holding: `${teamName(1-a.strong_team)} 疑似以少牵制`};
    const evidence = hasNumber(a.initial_ratio) ? `${teamName(a.strong_team)} 战前为对方 ${fmt(a.initial_ratio)} 倍，结束时点数变化 ${pct(-a.decline)}。` : "";
    return `<details class="sector" data-zone="${sector.uid}" ${sector.primary ? "open" : ""}>
      <summary>${escapeHtml(sector.name)} 区${sector.primary ? " · 交战中心" : ""} · ${fmt(sector.area_km2)} km² · ${labels[a.status]}</summary>
      <p class="subtle">${evidence} 本切片区内地面战损 Alpha ${fmt(sector.loss_points[0])} 点 / Bravo ${fmt(sector.loss_points[1])} 点 · 扣血及阵亡记录 ${sector.contact_ids.length} 条
      ${sector.loss_ids.length ? ` · ${escapeHtml(sector.loss_ids.join("、"))}` : ""}</p>
      ${densityTable(sector.snapshots, i)}</details>`;
  }).join("");
  const r = density.rules;
  return local + `<h4>占领区扇区 · 规则推断</h4>
    <p class="subtle">按离占领区中心的平距划分整张地图。点击时间查看扇区和单位。控点为当时最后记录，— 表示中立或未知。扇区可能包含远离交战的部队。</p>
    <details><summary>如何判断牵制和崩盘</summary><p class="subtle">双方战前均有兵力，强方点数至少为弱方 ${r.advantage} 倍，区内有地面扣血或阵亡记录。强方点数下降至少 ${pct(r.decline)} 且被反超，战损超过对方且至少为战前点数的 ${pct(r.loss)}，提示优势崩盘。其余切片持续至少 ${r.hold_s} 秒，双方中点均在场，弱方结束仍在场、战损不高于对方，且战损更低或战前和结束都控点，提示以少牵制。调动和增援也会改变密度。</p></details>${sectors}`;
}

function renderEngagementDetail(item) {
  const {events, status} = state.engagement;
  const detail = $("engagementDetail");
  detail.hidden = false;
  const headerFocused = detail.querySelector("h3") === document.activeElement;
  const detailOpen = detail.querySelector("details")?.open;
  const eventRows = events.map((event, index) => {
    const actor = event.unit_net_id ?? event.actor_net_id;
    const target = event.target_net_id ?? event.victim_net_id;
    const located = point(event.map_x, event.map_z);
    return `<tr>
      <td>${button("event", index, fmtTime(event.battle_s, 1), "link")}</td>
      <td>${escapeHtml(labelFor(eventTypes, event.event_type))}</td>
      <td>${escapeHtml(event.unit_name ?? unitName(actor))}${actor == null ? "" : ` <small>#${actor}</small>`}${event.source_is_fallback ? "<br><small>来源位置推估</small>" : ""}</td>
      <td>${escapeHtml(event.target_name ?? unitName(target))}${target == null ? "" : ` <small>#${target}</small>`}</td>
      <td>${located ? `${fmt(located.x)}, ${fmt(located.z)}` : "—"}</td><td><small>${escapeHtml(event.event_id)}</small></td>
    </tr>`;
  }).join("") || emptyRow(6, status || "此切片暂未保存逐条事件。");
  detail.innerHTML = `
    <div class="panel-title">
      <h3 tabindex="-1">${escapeHtml(engagementTarget(item).label)} · ${timeRange(item.start_s, item.end_s)}</h3>
      <div class="actions">
        ${button("engagement-map", item.engagement_id, "在地图回看", "primary")}
        ${button("engagement-lead", item.engagement_id, "提前 10 秒")}
        ${button("engagement-note", item.engagement_id, "加书签")}
        ${button("engagement-close", item.engagement_id, "关闭", "quiet")}
      </div>
    </div>
    <p class="subtle">${Object.entries(item.event_counts ?? {}).map(([type, count]) => `${escapeHtml(labelFor(eventTypes, type))} ${fmt(count)}`).join(" · ")}
      ${hasNumber(item.objective_distance_m) ? ` · 距最近目标区 ${fmt(item.objective_distance_m)} 米` : ""}</p>
    <details ${detailOpen ? "open" : ""}><summary>参战成员与补给记录</summary>
      ${item.teams.map(team => `<p><strong>${teamName(team.team)}</strong> · ${fmt(team.unit_net_ids.length)} 个参战单位 · ${fmt(team.lost_unit_net_ids.length)} 个阵亡</p>
        <p class="subtle">${team.unit_net_ids.map(id => escapeHtml(`${unitName(id)} #${id}`)).join(" · ")}</p>`).join("")}
      <p class="subtle">${item.supply_event_ids?.length ? `补给记录 ${item.supply_event_ids.map(escapeHtml).join("、")}` : "该切片没有分配到补给下降记录。"}</p>
    </details>
    ${renderEngagementDensity(state.engagement.density)}
    <h4>事件序列</h4>
    <div class="table-wrap scroll-table"><table><thead><tr><th>时间</th><th>事件</th><th>来源</th><th>目标</th><th>地图坐标</th><th>记录编号</th></tr></thead><tbody>${eventRows}</tbody></table></div>`;
  if (headerFocused) detail.querySelector("h3").focus({preventScroll: true});
}

function resetBookmarkForm() {
  state.editing = null;
  state.bookmarkDraft = null;
  $("bookmarkNote").value = "";
  $("saveBookmark").textContent = "保存书签";
  $("cancelBookmark").hidden = true;
  drawBookmarkTime();
}

function drawBookmarkTime() {
  const draft = state.bookmarkDraft;
  const t = draft?.t ?? state.t;
  const heading = state.editing ? "编辑" : "保存";
  $("bookmarkTime").textContent = `${heading} ${fmtTime(t, 1)}${draft?.label ? ` · ${draft.label}` : ""}`;
}

function startBookmark(target, existing = null) {
  state.bookmarkDraft = target;
  state.editing = existing?.id ?? null;
  $("bookmarkNote").value = existing?.note ?? "";
  $("saveBookmark").textContent = existing ? "更新书签" : "保存书签";
  $("cancelBookmark").hidden = false;
  drawBookmarkTime();
  $("bookmarkPanel").scrollIntoView({block: "start"});
  $("bookmarkNote").focus({preventScroll: true});
}

function renderBookmarks() {
  const bookmarks = [...state.notes.bookmarks].sort((a, b) => a.t - b.t);
  $("bookmarkList").innerHTML = bookmarks.map(entry => `<article class="bookmark-item">
    <strong>${fmtTime(entry.t, 1)}${entry.label ? ` · ${escapeHtml(entry.label)}` : ""}</strong>
    <small>${escapeHtml(playerName(entry.player))}</small>
    ${entry.note ? `<p>${escapeHtml(entry.note)}</p>` : ""}
    <div class="actions">
      ${button("bookmark", entry.id, "回看", "link")}
      ${button("bookmark-edit", entry.id, "编辑", "quiet")}
      ${button("bookmark-delete", entry.id, "删除", "quiet")}
    </div>
  </article>`).join("") || empty("这局还没有书签。");
  $("exportNotes").disabled = !bookmarks.length && !Object.keys(state.notes.feedback).length;
  $("storageStatus").textContent = state.storageError ? "浏览器存储不可用，本次标注可通过 JSON 导出。" : "书签与标注保存在当前浏览器。";
}

function exportNotes() {
  const feedback = Object.values(state.notes.feedback);
  const match = state.detail.match;
  const payload = {
    version: 1, fight_id: match.fight_id, map: match.map_name || match.map_scene,
    exported_at: new Date().toISOString(), bookmarks: state.notes.bookmarks, unit_feedback: feedback,
  };
  const url = URL.createObjectURL(new Blob([JSON.stringify(payload, null, 2)], {type: "application/json"}));
  const link = document.createElement("a");
  link.href = url;
  link.download = `ba-review-${match.fight_id}.json`;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function loadMap() {
  const info = state.detail.map;
  const canvas = $("mapCanvas");
  const status = $("mapStatus");
  const id = fightId();
  state.mapImage = null;
  state.mapBounds = info?.bounds ?? null;
  state.mapView = {zoom: 1, centerX: null, centerZ: null};
  state.mapGesture = null;
  $("mapTooltip").hidden = true;
  renderMapLegend();
  updateZoomControls();
  status.hidden = Boolean(info);
  status.textContent = info ? "" : "地图底图未缓存，使用回放坐标绘制。";
  const [width, height] = info?.size ?? [1, 1];
  canvas.style.aspectRatio = `${width} / ${height}`;
  canvas.style.setProperty("--map-ratio", String(width / height));
  if (!info?.minimap_url) return;
  const image = new Image();
  image.onload = () => {
    if (id !== fightId()) return;
    state.mapImage = image;
    drawMap();
  };
  image.onerror = () => {
    if (id !== fightId()) return;
    status.textContent = "底图图像不可用，已保留回放坐标和目标区。";
    status.hidden = false;
  };
  image.src = info.minimap_url;
}

function prepareCanvas(canvas) {
  const width = Math.max(1, canvas.clientWidth);
  const height = Math.max(1, canvas.clientHeight);
  const scale = window.devicePixelRatio || 1;
  if (canvas.width !== Math.round(width * scale) || canvas.height !== Math.round(height * scale)) {
    canvas.width = Math.round(width * scale);
    canvas.height = Math.round(height * scale);
  }
  const ctx = canvas.getContext("2d");
  ctx.setTransform(canvas.width / width, 0, 0, canvas.height / height, 0, 0);
  return {ctx, width, height};
}

function mapLimits() {
  if (state.mapBounds) return state.mapBounds;
  const samples = [...state.timeline.deaths, ...state.positions].filter(sample => point(sample.map_x, sample.map_z));
  const xs = samples.map(sample => sample.map_x);
  const zs = samples.map(sample => sample.map_z);
  for (const grid of [state.supplies?.hotspots, state.siteGrid]) {
    for (const cell of grid?.cells ?? []) {
      xs.push(cell.center_x - grid.cell_m / 2, cell.center_x + grid.cell_m / 2);
      zs.push(cell.center_z - grid.cell_m / 2, cell.center_z + grid.cell_m / 2);
    }
  }
  if (!xs.length) return null;
  const margin = Math.max(150, (Math.max(...xs) - Math.min(...xs)) * .12, (Math.max(...zs) - Math.min(...zs)) * .12);
  const bounds = {xmin: Math.min(...xs) - margin, xmax: Math.max(...xs) + margin,
    zmin: Math.min(...zs) - margin, zmax: Math.max(...zs) + margin};
  // A supply-only response can arrive before the first unit positions.
  if (samples.length) state.mapBounds = bounds;
  return bounds;
}

const MAP_MIN_ZOOM = 1;
const MAP_MAX_ZOOM = 8;
const clampNumber = (value, min, max) => Math.min(max, Math.max(min, value));

function mapProjection(width, height) {
  const bounds = mapLimits();
  if (!bounds) return null;
  const spanX = Math.max(1e-6, bounds.xmax - bounds.xmin);
  const spanZ = Math.max(1e-6, bounds.zmax - bounds.zmin);
  const scale = Math.min(width / spanX, height / spanZ) * state.mapView.zoom;
  const visibleX = width / scale;
  const visibleZ = height / scale;
  const midX = (bounds.xmin + bounds.xmax) / 2;
  const midZ = (bounds.zmin + bounds.zmax) / 2;
  const centerX = state.mapView.centerX ?? midX;
  const centerZ = state.mapView.centerZ ?? midZ;
  const halfX = visibleX / 2;
  const halfZ = visibleZ / 2;
  const clampedX = visibleX >= spanX ? midX : clampNumber(centerX, bounds.xmin + halfX, bounds.xmax - halfX);
  const clampedZ = visibleZ >= spanZ ? midZ : clampNumber(centerZ, bounds.zmin + halfZ, bounds.zmax - halfZ);
  const x = value => width / 2 + (value - clampedX) * scale;
  const z = value => height / 2 + (value - clampedZ) * scale;
  return {bounds, scale, centerX: clampedX, centerZ: clampedZ, x, z,
    toWorld: (px, pz) => ({x: clampedX + (px - width / 2) / scale, z: clampedZ + (pz - height / 2) / scale})};
}

function updateZoomControls() {
  $("zoomLabel").textContent = `${state.mapView.zoom.toFixed(1)}×`;
  $("zoomOut").disabled = state.mapView.zoom <= MAP_MIN_ZOOM;
  $("zoomIn").disabled = state.mapView.zoom >= MAP_MAX_ZOOM;
}

function setMapZoom(nextZoom, clientX, clientY) {
  const canvas = $("mapCanvas");
  const rect = canvas.getBoundingClientRect();
  const before = mapProjection(rect.width, rect.height);
  if (!before) return;
  const px = clientX === undefined ? rect.width / 2 : clientX - rect.left;
  const pz = clientY === undefined ? rect.height / 2 : clientY - rect.top;
  const anchor = before.toWorld(px, pz);
  state.mapView.zoom = clampNumber(nextZoom, MAP_MIN_ZOOM, MAP_MAX_ZOOM);
  state.mapView.centerX = before.centerX;
  state.mapView.centerZ = before.centerZ;
  if (state.mapView.zoom === MAP_MIN_ZOOM) {
    state.mapView.centerX = state.mapView.centerZ = null;
  } else {
    const after = mapProjection(rect.width, rect.height);
    const worldAfter = after.toWorld(px, pz);
    state.mapView.centerX += anchor.x - worldAfter.x;
    state.mapView.centerZ += anchor.z - worldAfter.z;
  }
  updateZoomControls();
  drawMap();
}

function resetMapView() {
  state.mapView = {zoom: 1, centerX: null, centerZ: null};
  updateZoomControls();
  drawMap();
}

function centerMapOn(x, z, zoom = 2.5) {
  state.mapView.zoom = clampNumber(zoom, MAP_MIN_ZOOM, MAP_MAX_ZOOM);
  state.mapView.centerX = x;
  state.mapView.centerZ = z;
  updateZoomControls();
}

function mapUnitAt(clientX, clientY) {
  const canvas = $("mapCanvas");
  const rect = canvas.getBoundingClientRect();
  const projection = mapProjection(rect.width, rect.height);
  if (!projection) return null;
  const px = clientX - rect.left;
  const pz = clientY - rect.top;
  let nearest = null;
  let best = 14;
  for (const unit of state.positions) {
    if (!point(unit.map_x, unit.map_z)) continue;
    const distance = Math.hypot(projection.x(unit.map_x) - px, projection.z(unit.map_z) - pz);
    if (distance <= best) {
      best = distance;
      nearest = unit;
    }
  }
  return nearest ? {unit: nearest, x: px, y: pz} : null;
}

function renderMapLegend() {
  const symbols = window.BAMapSymbols;
  if (!symbols?.legend) {
    $("mapLegend").textContent = "图例资源未加载";
    return;
  }
  const glyphs = {circle: "●", triangle: "▲", square: "■", diamond: "◆", hexagon: "⬢", supply: "▣", unknown: "◌"};
  const shapeItems = symbols.legend.map(item => `<span class="legend-group" title="${escapeHtml(item.description)}">
    <span class="legend-shape">${glyphs[item.shape] || "●"}</span>
    <span>${escapeHtml(item.label)}</span></span>`).join("");
  const players = state.detail?.players ?? [];
  const sorted = [...players].sort((a, b) =>
    (a.team_id - b.team_id) || ((a.slot_idx ?? 99) - (b.slot_idx ?? 99)) || (a.player_id - b.player_id));
  const teamColors = [0, 1].map(team => {
    const members = sorted.filter(player => Number(player.team_id) === team).map(player => {
      const color = state.playerColors.get(player.player_id) ?? symbols.NEUTRAL_COLOR;
      return `<span class="legend-player" title="${escapeHtml(teamName(team))} · ${escapeHtml(player.name)}">
        <span class="legend-swatch" style="background:${color}"></span>${escapeHtml(player.name)}</span>`;
    }).join("");
    return `<span class="legend-player-group"><span class="legend-team ${team === 0 ? "alpha" : "bravo"}">${team === 0 ? "Alpha 冷色" : "Bravo 暖色"}</span>${members}</span>`;
  }).join("");
  $("mapLegend").innerHTML = `<div class="legend-row"><span class="legend-section-title">玩家颜色</span>${teamColors}</div>
    <div class="legend-row"><span class="legend-section-title">单位职责</span>${shapeItems}</div>
    <div class="legend-row legend-notes"><span>白框：所选玩家</span><span>金色：证据位置</span><span>×：近期阵亡</span></div>`;
}

function drawMap() {
  const {ctx, width, height} = prepareCanvas($("mapCanvas"));
  ctx.fillStyle = "#09161d";
  ctx.fillRect(0, 0, width, height);
  const projection = mapProjection(width, height);
  if (state.mapImage && projection) {
    const {bounds} = projection;
    const left = projection.x(bounds.xmin);
    const top = projection.z(bounds.zmin);
    ctx.drawImage(state.mapImage, left, top,
      projection.x(bounds.xmax) - left, projection.z(bounds.zmax) - top);
  } else {
    ctx.strokeStyle = "#233640";
    ctx.lineWidth = 1;
    ctx.beginPath();
    for (let i = 1; i < 10; i++) {
      ctx.moveTo(width * i / 10, 0);
      ctx.lineTo(width * i / 10, height);
      ctx.moveTo(0, height * i / 10);
      ctx.lineTo(width, height * i / 10);
    }
    ctx.stroke();
  }
  if (!projection) return;
  const {x, z} = projection;
  if (state.siteGrid) drawSupplyGrid(ctx, projection, state.siteGrid);
  else if (state.showSupplies && state.supplies) drawSupplyGrid(ctx, projection, state.supplies.hotspots);
  const owners = {};
  for (const event of state.timeline.objectives) {
    if (event.battle_s <= state.t) owners[event.zone_id] = event.taken ? event.owner_team : null;
  }
  for (const zone of state.detail.map?.objectives ?? []) {
    if (!zone.outline.length) continue;
    ctx.beginPath();
    zone.outline.forEach(([px, pz], index) => index ? ctx.lineTo(x(px), z(pz)) : ctx.moveTo(x(px), z(pz)));
    ctx.closePath();
    const color = colors[owners[zone.uid]] ?? "#b4bec5";
    ctx.strokeStyle = color;
    ctx.fillStyle = color;
    ctx.lineWidth = 1.5;
    ctx.stroke();
    ctx.globalAlpha = .16;
    ctx.fill();
    ctx.globalAlpha = 1;
    const center = zone.outline.reduce((sum, [px, pz]) =>
      [sum[0] + px / zone.outline.length, sum[1] + pz / zone.outline.length], [0, 0]);
    ctx.textAlign = "center";
    ctx.font = "bold 13px system-ui";
    ctx.lineWidth = 3;
    ctx.strokeStyle = "#091015";
    ctx.strokeText(zone.name, x(center[0]), z(center[1]));
    ctx.fillStyle = "#fff";
    ctx.fillText(zone.name, x(center[0]), z(center[1]));
  }
  const focus = state.focus;
  if (focus?.sector?.length) {
    ctx.beginPath();
    focus.sector.forEach(([px, pz], i) => i ? ctx.lineTo(x(px), z(pz)) : ctx.moveTo(x(px), z(pz)));
    ctx.closePath();
    ctx.fillStyle = "#b4e95a24";
    ctx.fill();
    ctx.strokeStyle = "#b4e95a";
    ctx.lineWidth = 2;
    ctx.stroke();
  }
  if (focus?.path?.length > 1) {
    ctx.beginPath();
    focus.path.forEach((sample, index) => index ? ctx.lineTo(x(sample.x), z(sample.z)) : ctx.moveTo(x(sample.x), z(sample.z)));
    ctx.strokeStyle = "#f3c969";
    ctx.lineWidth = 2.5;
    ctx.stroke();
  }
  const members = new Set(focus?.members ?? []);
  const symbols = window.BAMapSymbols;
  for (const unit of state.positions) {
    if (!point(unit.map_x, unit.map_z)) continue;
    const selected = unit.owner_player_id === state.player;
    const highlighted = members.has(unit.net_id);
    const meta = symbols?.classify ? symbols.classify(unit) : "unknown";
    const radius = highlighted ? 9 : selected ? 8 : 6.5;
    ctx.globalAlpha = (state.player === null || selected || highlighted) ? 1 : .65;
    if (symbols?.traceSymbol) symbols.traceSymbol(ctx, meta, x(unit.map_x), z(unit.map_z), radius);
    else {
      ctx.beginPath();
      ctx.arc(x(unit.map_x), z(unit.map_z), radius, 0, Math.PI * 2);
    }
    const playerColor = state.playerColors.get(unit.owner_player_id);
    ctx.fillStyle = playerColor ?? (symbols?.playerColor ? symbols.playerColor(unit.team_id, 0) : colors[unit.team_id] ?? "#ddd");
    ctx.fill();
    ctx.strokeStyle = "#081015cc";
    ctx.lineWidth = 1;
    ctx.stroke();
    if (selected || highlighted) {
      ctx.strokeStyle = highlighted ? "#f3c969" : "#fff";
      ctx.lineWidth = 1.5;
      ctx.stroke();
    }
  }
  ctx.globalAlpha = 1;
  for (const death of state.timeline.deaths) {
    if (!point(death.map_x, death.map_z) || death.battle_s > state.t || death.battle_s < state.t - 20) continue;
    const px = x(death.map_x);
    const pz = z(death.map_z);
    const selected = death.victim_player_id === state.player;
    const size = selected ? 5 : 3;
    ctx.strokeStyle = state.playerColors.get(death.victim_player_id) ?? colors[death.victim_team] ?? "#fff";
    ctx.lineWidth = selected ? 2.5 : 1.5;
    ctx.beginPath();
    ctx.moveTo(px - size, pz - size);
    ctx.lineTo(px + size, pz + size);
    ctx.moveTo(px + size, pz - size);
    ctx.lineTo(px - size, pz + size);
    ctx.stroke();
  }
  if (focus?.point) {
    const px = x(focus.point.x);
    const pz = z(focus.point.z);
    if (hasNumber(focus.radius_m) && focus.radius_m > 0) {
      const rx = Math.abs(x(focus.point.x + focus.radius_m) - px);
      const ry = Math.abs(z(focus.point.z + focus.radius_m) - pz);
      ctx.beginPath();
      ctx.ellipse(px, pz, rx, ry, 0, 0, 2 * Math.PI);
      ctx.strokeStyle = "#b4e95a";
      ctx.lineWidth = 2;
      ctx.stroke();
    }
    ctx.beginPath();
    ctx.arc(px, pz, 10, 0, Math.PI * 2);
    ctx.moveTo(px - 13, pz);
    ctx.lineTo(px + 13, pz);
    ctx.moveTo(px, pz - 13);
    ctx.lineTo(px, pz + 13);
    ctx.strokeStyle = "#091015";
    ctx.lineWidth = 4;
    ctx.stroke();
    ctx.strokeStyle = "#b4e95a";
    ctx.lineWidth = 2;
    ctx.stroke();
  }
  drawSightlines(ctx, projection);
}

function drawTimeline() {
  const {ctx, width, height} = prepareCanvas($("timelineCanvas"));
  const min = Number($("timeSlider").min);
  const max = Math.max(min + 1, Number($("timeSlider").max));
  const x = time => (time - min) / (max - min) * width;
  ctx.fillStyle = "#0b141a";
  ctx.fillRect(0, 0, width, height);
  const focus = state.focus;
  if (hasNumber(focus?.start) && hasNumber(focus?.end)) {
    ctx.fillStyle = "#b4e95a25";
    ctx.fillRect(x(focus.start), 0, Math.max(3, x(focus.end) - x(focus.start)), height);
  }
  ctx.fillStyle = "#324651";
  ctx.fillRect(0, height * .52, width, 1);
  const bins = new Map();
  const binWidth = Math.max(3, Math.ceil(width / 240));
  for (const death of state.timeline.deaths) {
    if (!hasNumber(death.battle_s)) continue;
    const index = Math.floor(x(death.battle_s) / binWidth);
    const key = `${death.victim_team}:${index}`;
    if (!bins.has(key)) bins.set(key, {team: death.victim_team, index, all: 0, selected: 0});
    const bin = bins.get(key);
    bin.all++;
    if (death.victim_player_id === state.player) bin.selected++;
  }
  const largest = Math.max(1, ...Array.from(bins.values(), bin => bin.all));
  for (const bin of bins.values()) {
    const direction = bin.team === 1 ? 1 : -1;
    const baseline = height * .52;
    ctx.fillStyle = colors[bin.team] ?? "#aaa";
    ctx.globalAlpha = state.player === null ? .8 : .4;
    ctx.fillRect(bin.index * binWidth, baseline, Math.max(1, binWidth - 1), direction * height * .34 * bin.all / largest);
    if (bin.selected) {
      ctx.globalAlpha = 1;
      ctx.fillRect(bin.index * binWidth, baseline, Math.max(1, binWidth - 1), direction * height * .34 * bin.selected / largest);
    }
  }
  ctx.globalAlpha = 1;
  for (const event of state.timeline.objectives) {
    if (!hasNumber(event.battle_s)) continue;
    ctx.fillStyle = event.taken ? colors[event.owner_team] ?? "#ddd" : "#ddd";
    ctx.fillRect(x(event.battle_s) - 2, height * .48, 4, height * .08);
  }
  ctx.fillStyle = "#f3c969";
  for (const entry of state.notes.bookmarks) {
    ctx.fillRect(x(entry.t) - 1, height * .85, 3, height * .15);
  }
  ctx.fillStyle = "#b4e95a";
  ctx.fillRect(Math.min(width - 2, Math.max(0, x(state.t) - 1)), 0, 2, height);
  ctx.fillStyle = "#c0ced5";
  ctx.font = "11px system-ui";
  ctx.textAlign = "left";
  ctx.fillText(min < 0 ? `部署 ${fmtTime(min)}` : "开战 00:00", 5, 14);
  ctx.textAlign = "right";
  ctx.fillText(fmtTime(max), width - 5, 14);
}

async function updatePositions() {
  if (!state.detail) return;
  if (state.positionInFlight) {
    state.positionQueued = true;
    return;
  }
  state.positionInFlight = true;
  state.positionQueued = false;
  const requestedT = state.t;
  const requestedFight = fightId();
  const controller = new AbortController();
  state.positionAbort = controller;
  try {
    const data = await api(`/api/matches/${requestedFight}/positions?${new URLSearchParams({t: requestedT})}`, {signal: controller.signal});
    if (controller.signal.aborted || requestedFight !== fightId()) return;
    if (requestedT === state.t) {
      state.positions = data.positions;
      const target = state.focus?.spawnUnit;
      if (target != null) {
        const unit = data.positions.find(row => row.net_id === target);
        if (unit && point(unit.map_x, unit.map_z)) {
          centerMapOn(unit.map_x, unit.map_z, Math.max(2.5, state.mapView.zoom));
        }
        delete state.focus.spawnUnit;
      }
      drawMap();
    } else {
      state.positionQueued = true;
    }
  } catch (error) {
    if (!controller.signal.aborted) showError(`无法读取该时刻的地图位置 · ${error.message}`);
  } finally {
    state.positionInFlight = false;
    if (state.positionQueued) {
      state.positionQueued = false;
      queuePositionUpdate(0);
    }
  }
}

function drawAll() {
  $("timeLabel").textContent = fmtTime(state.t, 1);
  $("timeSlider").value = state.t;
  $("mapFocusLabel").textContent = state.focus?.label ?? "";
  drawBookmarkTime();
  drawMap();
  drawTimeline();
}

function queuePositionUpdate(delay = 75) {
  clearTimeout(state.positionTimer);
  state.positionTimer = setTimeout(() => {
    state.positionTimer = null;
    updatePositions();
  }, delay);
}

function clearExpiredSnapshotFocus() {
  if (state.focus?.snapshotOnly && Math.abs(state.t - state.focus.t) > 0.001) state.focus = null;
}

function seek(t) {
  if (!hasNumber(t) || !state.detail) return;
  state.t = Math.min(Number($("timeSlider").max), Math.max(Number($("timeSlider").min), t));
  clearExpiredSnapshotFocus();
  drawAll();
  queuePositionUpdate(75);
}

function focusAt(target, scroll = true) {
  state.focus = target;
  stopPlay();
  if (target.point) centerMapOn(target.point.x, target.point.z, Math.max(2.5, state.mapView.zoom));
  seek(target.t);
  if (scroll) $("mapPanel").scrollIntoView({block: "start"});
}

function stopPlay() {
  if (state.timer !== null) cancelAnimationFrame(state.timer);
  state.timer = null;
  state.playbackLast = null;
  $("playBtn").textContent = "▶ 播放";
  $("playBtn").ariaLabel = `播放回放（${state.playbackRate} 倍速）`;
}

function playbackTick(now) {
  if (state.timer === null || !state.detail) return;
  if (state.playbackLast === null) state.playbackLast = now;
  const elapsed = Math.min(0.25, Math.max(0, (now - state.playbackLast) / 1000));
  state.playbackLast = now;
  const max = Number($("timeSlider").max);
  state.t = Math.min(max, state.t + elapsed * state.playbackRate);
  clearExpiredSnapshotFocus();
  drawAll();
  if (!state.positionTimer && !state.positionInFlight) {
    state.positionTimer = setTimeout(() => {
      state.positionTimer = null;
      updatePositions();
    }, 100);
  } else if (state.positionInFlight) {
    state.positionQueued = true;
  }
  if (state.t >= max) {
    stopPlay();
    queuePositionUpdate(0);
    return;
  }
  state.timer = requestAnimationFrame(playbackTick);
}

function startPlay() {
  if (!state.detail || state.timer !== null) return;
  if (state.t >= Number($("timeSlider").max)) seek(0);
  $("playBtn").textContent = "⏸ 暂停";
  $("playBtn").ariaLabel = "暂停回放";
  state.playbackLast = null;
  state.timer = requestAnimationFrame(playbackTick);
}

function importStatus(message) {
  $("importStatus").textContent = message;
  $("importStatus").hidden = !message;
}

async function importReplays(selected) {
  const files = Array.from(selected);
  if (!files.length || state.importing) return;
  showError();
  state.importing = true;
  $("replayFile").disabled = true;
  const errors = [];
  let lastId = null;
  let imported = 0;
  try {
    for (const [index, file] of files.entries()) {
      if (!/\.zip$/i.test(file.name)) {
        errors.push(`${file.name} · 请选择 .replay.zip 回放文件`);
        continue;
      }
      importStatus(`正在分析 ${index + 1}/${files.length} · ${file.name}`);
      try {
        const result = await api("/api/import", {
          method: "POST",
          headers: {"Content-Type": "application/zip", "X-Replay-Filename": encodeURIComponent(file.name)},
          body: file,
        });
        lastId = result.fight_id;
        imported++;
      } catch (error) {
        errors.push(`${file.name} · ${error.message}`);
      }
    }
    if (lastId !== null) await refreshMatches(lastId);
  } catch (error) {
    errors.push(`无法刷新对局列表 · ${error.message}`);
  } finally {
    importStatus(`已导入 ${imported}/${files.length} 个回放`);
    if (errors.length) showError(`回放导入失败 · ${errors.join(" ｜ ")}`);
    state.importing = false;
    $("replayFile").disabled = false;
    $("replayFile").value = "";
  }
}

function navigateAction(action, id) {
  if (action.startsWith("sight-")) return sightAction(action, Number(id));
  if (action.startsWith("site-")) return navigateSite(action, id);
  if (action.startsWith("tempo-")) return navigateTempo(action, id);
  if (action === "supply-event") {
    const event = state.supplies?.audit.events[id];
    if (event && hasNumber(event.battle_s)) {
      const location = point(event.x, event.map_z);
      resetSites();
      showSupplyGrid(false);
      focusAt({t: event.battle_s, label: `补给堆 #${event.net_id} 爆炸${location ? "" : " · 位置未知"}`,
        point: location, radius_m: state.supplies.audit.radius_m, snapshotOnly: true});
    }
    return;
  }
  if (action === "supply-cell") {
    const cell = state.supplies?.hotspots.cells[id];
    if (cell) {
      showSupplyGrid(true);
      focusAt({t: state.t, label: `历史补给 · ${cell.match_count} 局 · ${cell.site_count} 堆 · 爆炸 ${cell.explosion_count} 次`,
        point: point(cell.center_x, cell.center_z), supplyCell: true});
    }
    return;
  }
  if (action === "player") {
    changePlayer(Number(id));
    $("reviewTitle").scrollIntoView({block: "start"});
    return;
  }
  if (action === "sector-signal") {
    const signal = state.sectorSignals[id];
    if (signal) return inspectEngagement(signal.engagement_id, signal.uid);
    return;
  }
  if (action === "inspect") {
    inspectEngagement(id);
    return;
  }
  if (action === "highlight") {
    const highlight = state.review?.highlights?.[id];
    if (!highlight) return;
    const outline = state.detail.map?.objectives?.find(zone => zone.uid === highlight.zone_id)?.outline ?? [];
    const center = outline.reduce((sum, [px, pz]) =>
      ({x: sum.x + px / outline.length, z: sum.z + pz / outline.length}), {x: 0, z: 0});
    focusAt({t: highlight.battle_s, label: highlight.title,
      point: point(highlight.map_x, highlight.map_z) ?? (outline.length ? center : null)});
    return;
  }
  if (action === "roi-evidence") {
    inspectRoiEvidence(id);
    return;
  }
  if (action === "roi-close") {
    closeRoiEvidence();
    $("roiRows").querySelector(`[data-id="${Number(id)}"]`)?.focus();
    return;
  }
  if (action === "roi-event") {
    const row = state.roiEvidence[id];
    if (row) focusAt({t: row.battle_s, label: `${unitName(row.victim_net_id)} · 扣血`, members: [row.victim_net_id]});
    return;
  }
  if (action === "engagement-close") {
    state.engagementRequest++;
    state.engagement = null;
    $("engagementDetail").hidden = true;
    renderEngagements();
    [...$("engagementRows").querySelectorAll("button")].find(node => node.dataset.id === id)?.focus();
    return;
  }
  if (action.startsWith("moment")) {
    const moment = state.review?.moments[id];
    if (!moment) return;
    const target = {t: moment.battle_s, label: moment.title, point: point(moment.map_x, moment.map_z),
      start: moment.start_s, end: moment.end_s, members: moment.unit_net_id == null ? [] : [moment.unit_net_id]};
    if (action === "moment-note") startBookmark(target);
    else focusAt(action === "moment-lead" ? {...target, t: target.t - 10} : target);
    return;
  }
  if (action.startsWith("scoot-")) return navigateScoot(action, id);
  if (action === "sector-snapshot") {
    const [zone, i] = id.split("-").map(Number);
    const sector = state.engagement?.density?.sectors?.[zone];
    const sample = sector?.snapshots[i];
    if (!sample) return;
    state.positions = [];
    focusAt({t: sample.battle_s, label: `${sector.name} 区 · ${densityPhases[sample.phase]}`,
      sector: sector.outline, snapshotOnly: true, members: sample.teams.flatMap(team => team.unit_net_ids)});
    resetMapView();
    return;
  }
  if (action === "density-snapshot") {
    const density = state.engagement?.density;
    const sample = density?.snapshots[id];
    const item = state.engagementById.get(state.engagement?.id);
    if (sample && item) {
      state.positions = [];
      focusAt({...engagementTarget(item), t: sample.battle_s, label: `局部兵力密度 · ${densityPhases[sample.phase]}`,
        radius_m: density.radius_m, snapshotOnly: true, members: sample.teams.flatMap(team => team.unit_net_ids)});
    }
    return;
  }
  if (action.startsWith("engagement-")) {
    const item = state.engagementById.get(id);
    if (!item) return;
    const target = engagementTarget(item);
    if (action === "engagement-note") startBookmark(target);
    else focusAt(action === "engagement-lead" ? {...target, t: target.t - 10} : target);
    return;
  }
  if (action.startsWith("coverage")) {
    if (action === "coverage-more") {
      const firstNew = state.coverageLimit;
      state.coverageLimit += 24;
      renderCoverage();
      $("coverageAlerts").querySelector(`[data-action="coverage"][data-id="${firstNew}"]`)?.focus();
      return;
    }
    if (action === "coverage-loss") {
      const [index, lossIndex] = id.split("/");
      const loss = state.coverageItems[index]?.detail?.losses?.[lossIndex];
      if (loss) focusAt({t: loss.battle_s, label: loss.victim_name, point: point(loss.x, loss.z),
        members: [loss.victim_net_id, loss.attacker_net_id].filter(value => value != null)});
      return;
    }
    const alert = state.coverageItems[id];
    if (!alert) return;
    const target = {t: alert.start_s, label: labelFor(alertNames, alert.alert_type),
      point: point(alert.x, alert.z), start: alert.start_s, end: alert.end_s};
    if (action === "coverage-note") startBookmark(target);
    else focusAt(target);
    return;
  }
  if (action.startsWith("bookmark")) {
    const entry = state.notes.bookmarks.find(bookmark => bookmark.id === id);
    if (!entry) return;
    if (action === "bookmark-edit") startBookmark(entry, entry);
    else if (action === "bookmark-delete") {
      state.notes.bookmarks = state.notes.bookmarks.filter(bookmark => bookmark.id !== id);
      if (state.editing === id) resetBookmarkForm();
      saveNotes();
    } else {
      if (entry.player !== state.player) changePlayer(entry.player ?? null, false);
      focusAt(entry);
    }
    return;
  }
  if (action === "event") {
    const event = state.engagement?.events[id];
    if (event) focusAt(eventTarget(event));
  } else if (action === "loss") {
    const unit = state.unitById.get(Number(id));
    const death = state.deathById.get(Number(id));
    if (unit) focusAt({t: death?.battle_s ?? unit.death_s, label: `${unit.name} · 阵亡`,
      point: point(death?.map_x, death?.map_z), members: [unit.net_id]});
  } else if (action === "purchase") {
    const purchase = state.openingPurchases[id];
    if (purchase) focusAt({t: purchase.command_s, label: `${purchase.unit_name} · 出兵指令`,
      point: point(purchase.x, purchase.map_z), members: [purchase.linked_unit_net_id].filter(value => value != null)});
  } else if (action === "mobility") {
    const entry = state.mobilityEntries[id];
    if (entry) focusAt({t: entry.entry_s, label: `${entry.unit_name} · ${entry.zone_name}`,
      point: point(entry.entry_x, entry.entry_z), start: entry.spawn_s, end: entry.entry_s,
      members: [entry.unit_net_id], path: (entry.path ?? []).map(([, x, z]) => point(x, z)).filter(Boolean)});
  }
}

$("reviewWorkspace").addEventListener("click", event => {
  const button = event.target.closest("button[data-action]");
  if (button && state.detail) navigateAction(button.dataset.action, button.dataset.id);
});
$("matchSelect").onchange = event => loadMatch(Number(event.target.value));
$("playerSelect").onchange = event => changePlayer(event.target.value === "" ? null : Number(event.target.value));
$("survivalType").onchange = renderSurvivalChart;
$("scootFilter").onchange = renderScoot;
$("scanSectors").onclick = scanSectors;
$("roiView").onchange = () => {
  closeRoiEvidence();
  renderROI();
};
$("timeSlider").oninput = event => seek(Number(event.target.value));
$("backBtn").onclick = () => {
  stopPlay();
  seek(state.t - 10);
};
$("playBtn").onclick = () => {
  if (state.timer !== null) stopPlay();
  else startPlay();
};
$("playbackRate").onchange = event => {
  state.playbackRate = Number(event.target.value);
  state.playbackLast = null;
  if (state.timer === null) stopPlay();
};
document.addEventListener("visibilitychange", () => {
  state.playbackLast = null;
});
$("zoomIn").onclick = () => setMapZoom(state.mapView.zoom * 1.5);
$("zoomOut").onclick = () => setMapZoom(state.mapView.zoom / 1.5);
$("zoomReset").onclick = resetMapView;
$("siteKind").onchange = () => {
  if ($("siteKind").value === "sight") {
    const player = state.detail?.players?.find(p => p.player_id === state.player);
    $("sightTeam").value = String(player?.team_id ?? 0);
  }
  return loadSites();
};
for (const id of ["sightTeam", ...Object.keys(siteFields), "siteUnknown"]) $(id).onchange = loadSites;
$("siteClear").onclick = () => {
  clearSiteFilters();
  return loadSites();
};
$("supplyToggle").onclick = () => {
  showSupplyGrid(!state.showSupplies);
  drawMap();
};
$("legendToggle").onclick = () => {
  const hidden = !$("mapLegend").hidden;
  $("mapLegend").hidden = hidden;
  $("legendToggle").setAttribute("aria-expanded", String(!hidden));
};
$("mapCanvas").addEventListener("wheel", event => {
  if (!state.detail) return;
  event.preventDefault();
  setMapZoom(state.mapView.zoom * Math.exp(-event.deltaY * 0.0015), event.clientX, event.clientY);
}, {passive: false});
$("mapCanvas").addEventListener("pointerdown", event => {
  if (event.button !== 0 || !state.detail) return;
  const rect = event.currentTarget.getBoundingClientRect();
  const projection = mapProjection(rect.width, rect.height);
  if (!projection) return;
  state.mapGesture = {id: event.pointerId, startX: event.clientX, startY: event.clientY,
    centerX: projection.centerX, centerZ: projection.centerZ, moved: false};
  event.currentTarget.setPointerCapture(event.pointerId);
  event.currentTarget.classList.add("dragging");
  $("mapTooltip").hidden = true;
});
$("mapCanvas").addEventListener("pointermove", event => {
  const canvas = event.currentTarget;
  const gesture = state.mapGesture;
  if (gesture && gesture.id === event.pointerId) {
    const rect = canvas.getBoundingClientRect();
    const projection = mapProjection(rect.width, rect.height);
    const dx = event.clientX - gesture.startX;
    const dz = event.clientY - gesture.startY;
    if (Math.hypot(dx, dz) > 2) gesture.moved = true;
    state.mapView.centerX = gesture.centerX - dx / projection.scale;
    state.mapView.centerZ = gesture.centerZ - dz / projection.scale;
    drawMap();
    return;
  }
  const hit = mapUnitAt(event.clientX, event.clientY);
  const tooltip = $("mapTooltip");
  if (!hit) {
    tooltip.hidden = true;
    return;
  }
  const unit = hit.unit;
  tooltip.innerHTML = `<strong>${escapeHtml(unit.name)}</strong><small>${escapeHtml(roleText(unit))}</small><small>${escapeHtml(playerName(unit.owner_player_id))} · ${teamName(unit.team_id)}</small>`;
  const rect = canvas.getBoundingClientRect();
  const viewport = tooltip.parentElement.getBoundingClientRect();
  const offsetX = rect.left - viewport.left;
  const offsetY = rect.top - viewport.top;
  tooltip.style.left = `${clampNumber(offsetX + hit.x + 13, 4, Math.max(4, viewport.width - 270))}px`;
  tooltip.style.top = `${clampNumber(offsetY + hit.y + 13, 4, Math.max(4, viewport.height - 85))}px`;
  tooltip.hidden = false;
});
$("mapCanvas").addEventListener("pointerup", event => {
  const gesture = state.mapGesture;
  if (gesture && gesture.id === event.pointerId) {
    state.mapGesture = null;
    event.currentTarget.classList.remove("dragging");
    if (event.currentTarget.hasPointerCapture(event.pointerId)) event.currentTarget.releasePointerCapture(event.pointerId);
    if (gesture.moved) return;
    if ($("siteKind").value === "sight") {
      const rect = event.currentTarget.getBoundingClientRect();
      const projection = mapProjection(rect.width, rect.height);
      if (!projection) return;
      const p = projection.toWorld(event.clientX - rect.left, event.clientY - rect.top);
      const b = projection.bounds;
      if (p.x < b.xmin || p.x > b.xmax || p.z < b.zmin || p.z > b.zmax) return;
      state.sightPoint = p;
      loadSites();
      return;
    }
  } else return;
  const hit = mapUnitAt(event.clientX, event.clientY);
  if (hit) {
    const unit = hit.unit;
    state.focus = {t: state.t, point: point(unit.map_x, unit.map_z), members: [unit.net_id],
      label: `${unit.name} · ${playerName(unit.owner_player_id)}`};
    drawAll();
  }
});
$("mapCanvas").addEventListener("pointercancel", event => {
  state.mapGesture = null;
  event.currentTarget.classList.remove("dragging");
});
$("mapCanvas").addEventListener("pointerleave", event => {
  if (!state.mapGesture) $("mapTooltip").hidden = true;
});
$("timelineCanvas").onclick = event => {
  const {left, width} = event.currentTarget.getBoundingClientRect();
  const min = Number($("timeSlider").min);
  const max = Number($("timeSlider").max);
  seek(min + (event.clientX - left) / width * (max - min));
};
$("bookmarkForm").onsubmit = event => {
  event.preventDefault();
  if (!state.detail) return;
  const atFocus = hasNumber(state.focus?.t) && Math.abs(state.focus.t - state.t) < 0.11;
  const draft = state.bookmarkDraft ?? (atFocus ? {...state.focus, t: state.t} : {t: state.t});
  const entry = {
    ...draft, id: state.editing ?? (crypto.randomUUID?.() ?? `${Date.now()}-${Math.random()}`),
    player: Object.hasOwn(draft, "player") ? draft.player : state.player, note: $("bookmarkNote").value.trim(),
  };
  state.notes.bookmarks = [...state.notes.bookmarks.filter(bookmark => bookmark.id !== entry.id), entry];
  resetBookmarkForm();
  saveNotes();
};
$("cancelBookmark").onclick = resetBookmarkForm;
$("exportNotes").onclick = exportNotes;
$("zeroList").onchange = event => {
  const control = event.target.closest("select[data-feedback]");
  if (!control) return;
  const unit = state.unitById.get(Number(control.dataset.unit));
  if (control.value) {
    state.notes.feedback[control.dataset.feedback] = {
      unit_net_id: unit.net_id, unit_name: unit.name, player_id: unit.owner_player_id, role: unit.role,
      value: control.value, label: control.selectedOptions[0].textContent.trim(),
    };
  } else delete state.notes.feedback[control.dataset.feedback];
  saveNotes();
};
$("unitSearch").oninput = () => {
  if (!state.detail) return;
  renderLosses();
  renderSurvival();
  renderROI();
};
$("replayFile").onchange = event => importReplays(event.target.files);
$("importDrop").ondragover = event => {
  event.preventDefault();
  $("importDrop").classList.add("dragging");
};
$("importDrop").ondragleave = () => $("importDrop").classList.remove("dragging");
$("importDrop").ondrop = event => {
  event.preventDefault();
  $("importDrop").classList.remove("dragging");
  importReplays(event.dataTransfer.files);
};
setInterval(() => {
  if (!document.hidden) refreshMatches(null, {keepCurrent: true}).catch(() => {});
}, 10000);
window.addEventListener("resize", () => {
  if (state.detail) drawAll();
});

async function init() {
  try {
    const health = await api("/api/health");
    $("health").textContent = `本地数据库已连接 · 字典 ${health.catalog_version || "未接入"}`;
    await refreshMatches();
  } catch (error) {
    $("health").textContent = "本地数据库不可用";
    showError(`无法连接本地服务 · ${error.message}`);
  }
}
init();
