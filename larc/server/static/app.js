const state = {
  plans: [],
  races: [],
  currentPlan: null,
  skills: [],
  account: { nickname: "我的账号", server: "简中服", trainees: [], supports: [], parents: [], friends: [], notes: "" },
  previewTimer: null,
};

const $ = (id) => document.getElementById(id);

function toast(msg) {
  const el = $("toast");
  el.textContent = msg;
  el.classList.add("show");
  setTimeout(() => el.classList.remove("show"), 2600);
}

async function api(url, opts = {}) {
  const res = await fetch(url, {
    headers: { "Content-Type": "application/json" },
    ...opts,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
  return data;
}

// --- Navigation ---
document.querySelectorAll(".nav-btn").forEach((btn) => {
  btn.addEventListener("click", () => {
    document.querySelectorAll(".nav-btn").forEach((b) => b.classList.remove("active"));
    document.querySelectorAll(".tab").forEach((t) => t.classList.remove("active"));
    btn.classList.add("active");
    $(`tab-${btn.dataset.tab}`).classList.add("active");
  });
});

// --- Devices & Benchmark ---
async function refreshDevices() {
  const data = await api("/api/devices");
  const sel = $("deviceSelect");
  sel.innerHTML = "";
  if (!data.devices.length) {
    sel.innerHTML = '<option value="0">未检测到雷电 9 实例</option>';
    return;
  }
  data.devices.forEach((d) => {
    const opt = document.createElement("option");
    opt.value = d.index;
    opt.textContent = `#${d.index} ${d.title} (${d.width}x${d.height} · ${d.adb_serial || "Win32"})`;
    sel.appendChild(opt);
  });
}

async function connectDevice() {
  try {
    const res = await api("/api/devices/select", {
      method: "POST",
      body: JSON.stringify({
        index: Number($("deviceSelect").value || 0),
        capture_backend: $("captureBackend").value,
        input_backend: $("inputBackend").value,
      }),
    });
    toast(`已绑定 ${res.active.title} (${res.capture_backend})`);
  } catch (e) {
    toast(e.message);
  }
}

async function runBenchmark() {
  try {
    await connectDevice();
    const res = await api("/api/devices/benchmark", { method: "POST" });
    $("mAvgMs").textContent = `${res.capture.avg_ms} ms`;
    $("mFps").textContent = `${res.capture.fps_cap} FPS`;
    $("mAptMs").textContent = `${res.zero_ocr_ops_ms.aptitude_grade} ms`;
    $("mBarMs").textContent = `${res.zero_ocr_ops_ms.energy_bar} ms`;
    $("latencyBadge").textContent = `抓帧：${res.capture.avg_ms} ms (${res.capture.backend})`;
    toast(`测速完成：平均 ${res.capture.avg_ms} ms / 帧`);
  } catch (e) {
    toast(e.message);
  }
}

function togglePreview() {
  if (state.previewTimer) {
    clearInterval(state.previewTimer);
    state.previewTimer = null;
    $("togglePreviewBtn").textContent = "开启实时画面";
    return;
  }
  $("togglePreviewBtn").textContent = "暂停实时画面";
  const img = $("previewImg");
  const ph = $("previewPlaceholder");
  const tick = () => {
    img.src = `/api/preview.jpg?t=${Date.now()}`;
    img.style.display = "block";
    ph.style.display = "none";
  };
  tick();
  state.previewTimer = setInterval(tick, 220);
}

// --- Plans & Visual Skill Picker ---
async function loadCatalogAndPlans() {
  const [raceData, planData] = await Promise.all([api("/api/catalog/races"), api("/api/plans")]);
  state.races = raceData.races;
  state.plans = planData.plans;

  const raceSel = $("presetRaceSelect");
  raceSel.innerHTML = '<option value="">-- 选择预设填充 --</option>';
  state.races.forEach((r) => {
    const opt = document.createElement("option");
    opt.value = r.id;
    opt.textContent = `${r.name} (${r.course}${r.meters}m)`;
    raceSel.appendChild(opt);
  });

  renderPlanList();
  if (state.plans.length && !state.currentPlan) {
    selectPlan(state.plans[0]);
  } else if (!state.plans.length) {
    createEmptyPlan();
  }
}

function renderPlanList() {
  const el = $("planList");
  el.innerHTML = "";
  state.plans.forEach((p) => {
    const div = document.createElement("div");
    div.className = "plan-item" + (state.currentPlan && state.currentPlan.id === p.id ? " active" : "");
    div.innerHTML = `<strong>${p.title || p.id}</strong><small>${p.character} · ${p.race.course}${p.race.meters}m · ${p.style}</small>`;
    div.onclick = () => selectPlan(p);
    el.appendChild(div);
  });
}

function createEmptyPlan() {
  const race = state.races[0] || { id: "custom-race", name: "自定义赛事", course: "阪神", meters: 1400, surface: "turf", turn: "顺·内", season: "春", weather: "", ground: "" };
  selectPlan({
    id: `plan-${Date.now().toString().slice(-4)}`,
    title: "新备赛单",
    scenario: "larc",
    character: "",
    costume: "",
    style: "pace",
    race: { ...race },
    targets: { speed: 1600, stamina: 700, power: 1250, guts: 1050, wisdom: 1100 },
    skill_policy: { core: [], fallback: [], extra: [], deny: [], reserve_sp: 450, buy_inherited_uniques: true, evolutions: [] },
    custom_skills: [],
    milestones: [],
    events: [],
    recipe: {},
    sources: [],
  });
}

function selectPlan(plan) {
  state.currentPlan = JSON.parse(JSON.stringify(plan));
  $("planId").value = plan.id || "";
  $("planTitle").value = plan.title || "";
  $("planChar").value = plan.character || "";
  $("planCostume").value = plan.costume || "";
  $("planStyle").value = plan.style || "pace";
  $("raceCourse").value = plan.race?.course || "";
  $("raceMeters").value = plan.race?.meters || 1400;
  $("raceSurface").value = plan.race?.surface || "turf";
  $("raceTurn").value = plan.race?.turn || "";
  $("raceSeason").value = plan.race?.season || "";
  $("raceWeatherGround").value = [plan.race?.weather, plan.race?.ground].filter(Boolean).join(" / ");
  $("tSpeed").value = plan.targets?.speed ?? 1600;
  $("tStamina").value = plan.targets?.stamina ?? 700;
  $("tPower").value = plan.targets?.power ?? 1200;
  $("tGuts").value = plan.targets?.guts ?? 1000;
  $("tWisdom").value = plan.targets?.wisdom ?? 1100;
  $("reserveSp").value = plan.skill_policy?.reserve_sp ?? 450;
  renderPlanList();
  refreshSkills();
}

function collectPlanForm() {
  const p = state.currentPlan;
  p.id = $("planId").value.trim() || "plan-custom";
  p.title = $("planTitle").value.trim() || p.id;
  p.character = $("planChar").value.trim() || "未指定";
  p.costume = $("planCostume").value.trim();
  p.style = $("planStyle").value;
  const wg = $("raceWeatherGround").value.split("/").map((s) => s.trim());
  p.race = {
    ...(p.race || { id: p.id, name: p.title }),
    course: $("raceCourse").value.trim(),
    meters: Number($("raceMeters").value || 1400),
    surface: $("raceSurface").value,
    turn: $("raceTurn").value.trim(),
    season: $("raceSeason").value.trim(),
    weather: wg[0] || "",
    ground: wg[1] || "",
  };
  p.targets = {
    speed: Number($("tSpeed").value || 1600),
    stamina: Number($("tStamina").value || 700),
    power: Number($("tPower").value || 1200),
    guts: Number($("tGuts").value || 1000),
    wisdom: Number($("tWisdom").value || 1100),
  };
  p.skill_policy.reserve_sp = Number($("reserveSp").value || 450);
  return p;
}

function skillGroupOf(name) {
  const sp = state.currentPlan.skill_policy;
  if (sp.core.includes(name)) return "core";
  if (sp.fallback.includes(name)) return "fallback";
  if (sp.extra.includes(name)) return "extra";
  if (sp.deny.includes(name)) return "deny";
  return "none";
}

function setSkillGroup(name, group) {
  const sp = state.currentPlan.skill_policy;
  ["core", "fallback", "extra", "deny"].forEach((g) => {
    sp[g] = sp[g].filter((n) => n !== name);
  });
  if (group !== "none") sp[group].push(name);
  renderSkills();
}

async function refreshSkills() {
  if (!state.currentPlan) return;
  const params = new URLSearchParams({
    plan_id: state.currentPlan.id,
    style: $("planStyle").value,
    only_eligible: String($("onlyEligibleChk").checked),
    q: $("skillSearch").value.trim(),
  });
  const data = await api(`/api/catalog/skills?${params}`);
  state.skills = data.skills;
  renderSkills();
}

function renderSkills() {
  const sp = state.currentPlan.skill_policy;
  $("skillSummary").innerHTML = `
    <span class="chip core">核心必买：${sp.core.length}</span>
    <span class="chip fallback">金白兜底：${sp.fallback.length}</span>
    <span class="chip extra">余点备选：${sp.extra.length}</span>
    <span class="chip deny">明确禁用：${sp.deny.length}</span>
  `;
  const tbody = $("skillTableBody");
  tbody.innerHTML = "";
  state.skills.slice(0, 120).forEach((s) => {
    const grp = skillGroupOf(s.name);
    const tr = document.createElement("tr");
    tr.innerHTML = `
      <td><strong>${s.name}</strong>${s.is_inherited_unique ? ' <small style="color:#fcd34d">[继承固有]</small>' : ""}</td>
      <td>${s.kind}${s.replaces ? ` · 替 ${s.replaces}` : ""}</td>
      <td>${s.score || "-"}</td>
      <td>
        <div class="seg-group">
          <button class="seg ${grp === "core" ? "on-core" : ""}" data-g="core">核心</button>
          <button class="seg ${grp === "fallback" ? "on-fallback" : ""}" data-g="fallback">兜底</button>
          <button class="seg ${grp === "extra" ? "on-extra" : ""}" data-g="extra">备选</button>
          <button class="seg ${grp === "deny" ? "on-deny" : ""}" data-g="deny">禁用</button>
        </div>
      </td>
    `;
    tr.querySelectorAll(".seg").forEach((btn) => {
      btn.onclick = () => {
        const next = btn.dataset.g === grp ? "none" : btn.dataset.g;
        setSkillGroup(s.name, next);
      };
    });
    tbody.appendChild(tr);
  });
}

// --- Account Box ---
async function loadAccount() {
  state.account = await api("/api/account");
  $("accNick").value = state.account.nickname || "";
  $("accServer").value = state.account.server || "简中服";
  $("accNotes").value = state.account.notes || "";
  renderAccountItems();
}

function renderAccountItems() {
  const sWrap = $("supportList");
  sWrap.innerHTML = "";
  state.account.supports.forEach((s, idx) => {
    const row = document.createElement("div");
    row.className = "item-row";
    row.innerHTML = `<div><strong>${s.name}</strong> · ${s.rarity} · ${s.card_type} · Lv.${s.level} (${s.limit_break}破)</div>
      <button class="btn sm danger">删</button>`;
    row.querySelector("button").onclick = () => { state.account.supports.splice(idx, 1); renderAccountItems(); };
    sWrap.appendChild(row);
  });

  const pWrap = $("parentList");
  pWrap.innerHTML = "";
  state.account.parents.forEach((p, idx) => {
    const blueTxt = (p.blue_lineage || []).map((b) => `${b.stat}${b.stars}★`).join("+") || "未填蓝谱";
    const row = document.createElement("div");
    row.className = "item-row";
    row.innerHTML = `<div><strong>${p.name}</strong> (${p.slot === "borrow" ? "借" : "自"}) · ${blueTxt} · 红:${p.red_trait}${p.red_total_stars}★</div>
      <button class="btn sm danger">删</button>`;
    row.querySelector("button").onclick = () => { state.account.parents.splice(idx, 1); renderAccountItems(); };
    pWrap.appendChild(row);
  });
}

// --- Daily ---
async function loadDailyConfig() {
  const cfg = await api("/api/daily/config");
  $("dDailyRace").checked = cfg.run_daily_race;
  $("dDailyLegend").checked = cfg.run_daily_legend;
  $("dLegendMode").value = cfg.legend_target_mode;
  $("dLegendGrade").value = cfg.legend_require_distance_grade;
  $("dLimitedLegend").checked = cfg.run_limited_legend;
  $("dLimitedCup").checked = cfg.run_limited_cup;
  $("dTeamTrials").checked = cfg.run_team_trials;
  $("dClaimRewards").checked = cfg.claim_rewards;
  $("dMaxVisits").value = cfg.limited_max_visits;
}

function collectDailyConfig() {
  return {
    run_daily_race: $("dDailyRace").checked,
    daily_cup: "jupiter",
    run_daily_legend: $("dDailyLegend").checked,
    legend_target_mode: $("dLegendMode").value,
    legend_manual_name: "",
    legend_require_distance_grade: $("dLegendGrade").value,
    run_limited_legend: $("dLimitedLegend").checked,
    run_limited_cup: $("dLimitedCup").checked,
    limited_skip_completed: true,
    limited_max_visits: Number($("dMaxVisits").value || 3),
    run_team_trials: $("dTeamTrials").checked,
    claim_rewards: $("dClaimRewards").checked,
  };
}

// --- WebSocket live telemetry ---
function startTelemetryWS() {
  const proto = location.protocol === "https:" ? "wss" : "ws";
  const ws = new WebSocket(`${proto}://${location.host}/ws/telemetry`);
  ws.onmessage = (ev) => {
    const data = JSON.parse(ev.data);
    $("ocrBadge").textContent = data.ocr_loaded ? "OCR 引擎：已按需加载（缓存中）" : "OCR 引擎：未加载（零开销）";
    if (data.capture_stats) {
      $("latencyBadge").textContent = `抓帧：${data.capture_stats.avg_ms} ms (${data.capture_stats.backend})`;
    }
    const task = data.task;
    $("taskStateBadge").textContent = `${task.state} · ${task.task_name || "空闲"}`;
    if (task.logs && task.logs.length) {
      $("logBox").innerHTML = task.logs.map((l) => `[${l.ts}] ${l.message}`).join("<br/>");
      $("logBox").scrollTop = $("logBox").scrollHeight;
    }
    const ftask = data.farm_task;
    if (ftask) {
      $("farmStateBadge").textContent = `${ftask.state} · ${ftask.task_name || "空闲"}`;
      if (ftask.logs && ftask.logs.length) {
        $("farmLogBox").innerHTML = ftask.logs.map((l) => `[${l.ts}] ${l.message}`).join("<br/>");
        $("farmLogBox").scrollTop = $("farmLogBox").scrollHeight;
      }
    }
  };
  ws.onclose = () => setTimeout(startTelemetryWS, 2000);
}

// --- Bind Events ---
$("refreshDevicesBtn").onclick = refreshDevices;
$("connectBtn").onclick = connectDevice;
$("benchBtn").onclick = runBenchmark;
$("togglePreviewBtn").onclick = togglePreview;
$("globalStopBtn").onclick = () => api("/api/tasks/stop", { method: "POST" }).then(() => toast("已触发停止"));
$("inspectCareerBtn").onclick = () => api("/api/tasks/career/inspect", { method: "POST" }).then(() => toast("已发起极速核对")).catch((e) => toast(e.message));
$("startCareerBtn").onclick = () => api("/api/tasks/career/start", {
  method: "POST",
  body: JSON.stringify({ plan_id: state.currentPlan?.id || "", exam_mode: true, device_index: Number($("deviceSelect").value || 0) }),
}).then(() => toast("已通过控制台启动自动养成")).catch((e) => toast(e.message));
$("settleCareerBtn").onclick = () => api("/api/tasks/career/settle", {
  method: "POST",
  body: JSON.stringify({ plan_id: state.currentPlan?.id || "", exam_mode: true, buy_skills: true, device_index: Number($("deviceSelect").value || 0) }),
}).then(() => toast("已启动自动购技、进化与结算")).catch((e) => toast(e.message));
$("migrateBtn").onclick = async () => {
  const res = await api("/api/plans/migrate-legacy", { method: "POST" });
  toast(`已导入 ${res.count} 份旧版备赛单`);
  loadCatalogAndPlans();
};
$("newPlanBtn").onclick = createEmptyPlan;
$("savePlanBtn").onclick = async () => {
  const p = collectPlanForm();
  await api(`/api/plans/${encodeURIComponent(p.id)}`, { method: "PUT", body: JSON.stringify(p) });
  toast(`已保存备赛单：${p.title}`);
  await loadCatalogAndPlans();
};
$("presetRaceSelect").onchange = (ev) => {
  const found = state.races.find((r) => r.id === ev.target.value);
  if (!found || !state.currentPlan) return;
  state.currentPlan.race = { ...found };
  selectPlan(state.currentPlan);
};
$("skillSearch").oninput = refreshSkills;
$("onlyEligibleChk").onchange = refreshSkills;
$("planStyle").onchange = refreshSkills;
$("jitaPreviewBtn").onclick = async () => {
  const p = collectPlanForm();
  await api(`/api/plans/${encodeURIComponent(p.id)}`, { method: "PUT", body: JSON.stringify(p) });
  const res = await api(`/api/plans/${encodeURIComponent(p.id)}/jita-preview`, { method: "POST" });
  toast(`姬塔映射：启用 ${res.enabled_count} 项，缺 ID ${res.missing_ids.length} 项`);
};
$("addSupportBtn").onclick = () => {
  const name = prompt("支援卡名称（如：北黑 / 佐岳五月）：");
  if (!name) return;
  const lb = Number(prompt("突破数 0-4：", "4") || 4);
  state.account.supports.push({ name: name.trim(), card_type: "speed", rarity: "SSR", level: 30 + lb * 5, limit_break: lb, owned: true });
  renderAccountItems();
};
$("addParentBtn").onclick = () => {
  const name = prompt("种马名称（如：星云天空）：");
  if (!name) return;
  const stat = prompt("9 蓝属性 (speed/stamina/power/guts/wisdom)：", "power") || "power";
  state.account.parents.push({
    name: name.trim(),
    slot: "own",
    red_trait: "short",
    red_stars: 3,
    red_total_stars: 6,
    blue_lineage: [{ stat, stars: 3 }, { stat, stars: 3 }, { stat, stars: 3 }],
    white_factors: [],
    verified: true,
  });
  renderAccountItems();
};
$("saveAccountBtn").onclick = async () => {
  state.account.nickname = $("accNick").value.trim();
  state.account.server = $("accServer").value.trim();
  state.account.notes = $("accNotes").value;
  await api("/api/account", { method: "PUT", body: JSON.stringify(state.account) });
  toast("账号档案已保存到 local/account.local.json");
};
$("rankParentsBtn").onclick = async () => {
  await $("saveAccountBtn").onclick();
  const res = await api("/api/account/rank-parents", {
    method: "POST",
    body: JSON.stringify({ preferred_blue: "power", wanted_whites: [], require_blue_nine: true }),
  });
  $("parentRankResult").textContent = `符合 3+3+3 蓝 9 门槛：${res.ranked.length} / ${res.total_parents} 位`;
};
$("saveDailyBtn").onclick = async () => {
  await api("/api/daily/config", { method: "PUT", body: JSON.stringify(collectDailyConfig()) });
  toast("日常与防死循环配置已保存");
};
$("startDailyBtn").onclick = async () => {
  try {
    await api("/api/daily/config", { method: "PUT", body: JSON.stringify(collectDailyConfig()) });
    await api("/api/tasks/daily/start", {
      method: "POST",
      body: JSON.stringify({ distance_hint: $("dDistanceHint").value, surface_hint: $("dSurfaceHint").value }),
    });
    toast("已启动日常与活动队列");
  } catch (e) {
    toast(e.message);
  }
};
$("startFarmBtn").onclick = async () => {
  try {
    await api("/api/tasks/farm/start", {
      method: "POST",
      body: JSON.stringify({
        device_index: Number($("fDeviceIdx").value || 1),
        config: {
          target_friend_name: $("fFriendName").value.trim(),
          total_rounds: Number($("fTotalRounds").value || 500),
          crown_rounds: Number($("fCrownRounds").value || 10),
          stop_after_crown: $("fStopAfterCrown").checked,
          borrow_support_every_round: $("fBorrowSupport").checked,
          fast_select_first_friend: $("fFastFirst").checked,
          tp_restore_mode: $("fTpMode").value,
        },
      }),
    });
    toast("已在副实例启动高速刷皇冠与友情点");
  } catch (e) {
    toast(e.message);
  }
};
$("stopFarmBtn").onclick = () => api("/api/tasks/farm/stop", { method: "POST" }).then(() => toast("已停止刷友情/皇冠任务"));

// Boot
Promise.all([refreshDevices(), loadCatalogAndPlans(), loadAccount(), loadDailyConfig()]).then(startTelemetryWS);
