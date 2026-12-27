/* 1k Star Repos — Interactive Color-Coded Tree Explorer (Zero Dependencies) */
(() => {
  "use strict";

  const DATA_BASES = ["../data/", "./data/"];
  const PAGE_SIZE = 50;
  const TREE_INITIAL_LEAF_LIMIT = 50;
  const TREE_LOAD_STEP = 100;
  const TREE_INITIAL_BRANCH_LIMIT = 60;
  const SEARCH_DEBOUNCE_MS = 140;
  const SAVED_KEY = "stars1k_saved_v1";
  const THEME_KEY = "stars1k_theme_v1";

  const STAR_TIERS = [
    { key: "100k", label: "100k+", min: 100000, max: Infinity, color: "#fbbf24" },
    { key: "50k", label: "50k–99k", min: 50000, max: 99999, color: "#fb923c" },
    { key: "20k", label: "20k–49k", min: 20000, max: 49999, color: "#a78bfa" },
    { key: "10k", label: "10k–19k", min: 10000, max: 19999, color: "#60a5fa" },
    { key: "5k", label: "5k–9k", min: 5000, max: 9999, color: "#22d3ee" },
    { key: "2k", label: "2k–4k", min: 2000, max: 4999, color: "#34d399" },
    { key: "1k", label: "1k–1.9k", min: 1000, max: 1999, color: "#94a3b8" },
  ];

  const DEFAULT_LANG_COLORS = {
    Python: "#3572A5",
    JavaScript: "#f1e05a",
    TypeScript: "#3178c6",
    Java: "#b07219",
    C: "#8b95a5",
    "C++": "#f34b7d",
    "C#": "#178600",
    Go: "#00ADD8",
    Rust: "#dea584",
    Ruby: "#cc342d",
    PHP: "#6c7bbd",
    Swift: "#F05138",
    Kotlin: "#A97BFF",
    Dart: "#00B4AB",
    Scala: "#c22d40",
    Shell: "#89e051",
    HTML: "#e34c26",
    CSS: "#7e57c2",
    Vue: "#41b883",
    Svelte: "#ff3e00",
    "Jupyter Notebook": "#DA5B0B",
    Markdown: "#60a5fa",
    Lua: "#6875f5",
    R: "#198CE7",
    Elixir: "#9b59b6",
    Clojure: "#db5855",
    Haskell: "#7d6bb3",
    Zig: "#ec915c",
    Nix: "#7e7eff",
    HCL: "#844FBA",
    Solidity: "#a78bfa",
    Unknown: "#64748b",
  };

  const numFmt = new Intl.NumberFormat("en-US");
  const compactFmt = new Intl.NumberFormat("en-US", {
    notation: "compact",
    maximumFractionDigits: 1,
  });
  const dateFmt = new Intl.DateTimeFormat("en-US", {
    year: "numeric",
    month: "short",
    day: "numeric",
    timeZone: "UTC",
  });
  const updatedFmt = new Intl.DateTimeFormat("en-US", {
    year: "numeric",
    month: "short",
    day: "numeric",
    timeZone: "UTC",
  });

  const nowMs = Date.now();
  const pushedCache = new WeakMap();
  const ownerColorCache = new Map();
  const topicColorCache = new Map();

  let langColors = { ...DEFAULT_LANG_COLORS };
  let toastTimer = null;

  const state = {
    base: null,
    meta: null,
    allRepos: [],
    fullLoaded: false,
    loadingFull: false,
    shardFallbackUsed: false,
    view: "tree",
    groupBy: "lang-tier",
    query: "",
    language: "",
    minStars: 1000,
    tierFilter: "",
    license: "",
    activityDays: 0,
    sort: "stars",
    hideArchived: true,
    hideForks: false,
    savedOnly: false,
    page: 1,
    savedIds: loadSavedIds(),
    openBranches: new Set(),
    expandedLimits: new Map(),
    branchLimit: TREE_INITIAL_BRANCH_LIMIT,
    autoExpandedOnce: false,
    visibleCache: [],
    searchTimer: null,
  };

  const els = {};

  /* ---------- DOM & Format Helpers ---------- */

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function fmtNum(n) {
    const v = Number(n);
    return Number.isFinite(v) ? numFmt.format(v) : "0";
  }

  function fmtCompact(n) {
    const v = Number(n);
    if (!Number.isFinite(v)) return "0";
    return v >= 1000 ? compactFmt.format(v) : String(v);
  }

  function fmtDate(iso) {
    if (typeof iso !== "string" || !iso) return "—";
    const d = new Date(iso);
    return Number.isNaN(d.getTime()) ? "—" : dateFmt.format(d);
  }

  function toMs(repo) {
    if (pushedCache.has(repo)) return pushedCache.get(repo);
    const ms = typeof repo.pushed_at === "string" ? Date.parse(repo.pushed_at) : NaN;
    const val = Number.isFinite(ms) ? ms : 0;
    pushedCache.set(repo, val);
    return val;
  }

  function hashColor(str, cache, sat = 72, light = 64) {
    if (cache.has(str)) return cache.get(str);
    let h = 0;
    for (let i = 0; i < str.length; i += 1) {
      h = (h * 31 + str.charCodeAt(i)) >>> 0;
    }
    const color = `hsl(${h % 360}, ${sat}%, ${light}%)`;
    cache.set(str, color);
    return color;
  }

  function getLangColor(lang) {
    const name = lang || "Unknown";
    if (langColors[name]) return langColors[name];
    return hashColor(name, ownerColorCache, 65, 62);
  }

  function getTier(stars) {
    for (const tier of STAR_TIERS) {
      if (stars >= tier.min && stars <= tier.max) return tier;
    }
    return STAR_TIERS[STAR_TIERS.length - 1];
  }

  function getOwner(repo) {
    const idx = repo.full_name.indexOf("/");
    return idx > 0 ? repo.full_name.slice(0, idx) : repo.full_name;
  }

  function getRepoShort(repo) {
    const idx = repo.full_name.indexOf("/");
    return idx > 0 ? repo.full_name.slice(idx + 1) : repo.full_name;
  }

  function activityInfo(repo) {
    if (repo.archived) return { cls: "activity-archived", label: "Archived" };
    const ms = toMs(repo);
    if (!ms) return { cls: "activity-stale", label: "Unknown activity" };
    const days = (nowMs - ms) / 86400000;
    if (days <= 30) return { cls: "activity-hot", label: "Active (pushed within 30d)" };
    if (days <= 180) return { cls: "activity-warm", label: "Recent (pushed within 6m)" };
    if (days <= 365) return { cls: "activity-cool", label: "Updated within 1y" };
    return { cls: "activity-stale", label: "Inactive (>1y since push)" };
  }

  function safeRepoUrl(repo) {
    const raw = typeof repo.html_url === "string" ? repo.html_url.trim() : "";
    if (/^https:\/\/github\.com\/[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+\/?$/.test(raw)) {
      return raw.replace(/\/$/, "");
    }
    const parts = String(repo.full_name || "").split("/");
    if (parts.length === 2) {
      return `https://github.com/${encodeURIComponent(parts[0])}/${encodeURIComponent(parts[1])}`;
    }
    return "https://github.com/";
  }

  function appendHighlighted(parent, text, query) {
    if (!query || !text) {
      parent.append(document.createTextNode(text || ""));
      return;
    }
    const lower = text.toLowerCase();
    const q = query.toLowerCase();
    let idx = 0;
    let found = lower.indexOf(q, idx);
    if (found === -1) {
      parent.append(document.createTextNode(text));
      return;
    }
    let count = 0;
    while (found !== -1 && count < 8) {
      if (found > idx) parent.append(document.createTextNode(text.slice(idx, found)));
      parent.append(el("mark", null, text.slice(found, found + q.length)));
      idx = found + q.length;
      found = lower.indexOf(q, idx);
      count += 1;
    }
    if (idx < text.length) parent.append(document.createTextNode(text.slice(idx)));
  }

  function showToast(msg) {
    els.toast.textContent = msg;
    els.toast.hidden = false;
    if (toastTimer) clearTimeout(toastTimer);
    toastTimer = setTimeout(() => {
      els.toast.hidden = true;
    }, 2000);
  }

  /* ---------- Local Storage ---------- */

  function loadSavedIds() {
    try {
      const raw = localStorage.getItem(SAVED_KEY);
      const arr = raw ? JSON.parse(raw) : [];
      return new Set(Array.isArray(arr) ? arr.filter((x) => typeof x === "number") : []);
    } catch {
      return new Set();
    }
  }

  function persistSavedIds() {
    try {
      localStorage.setItem(SAVED_KEY, JSON.stringify([...state.savedIds]));
    } catch {
      // ignore storage quota errors
    }
    els.savedCount.textContent = fmtNum(state.savedIds.size);
  }

  function toggleSaved(repo) {
    if (state.savedIds.has(repo.id)) {
      state.savedIds.delete(repo.id);
      showToast(`Removed ${repo.full_name} from Saved`);
    } else {
      state.savedIds.add(repo.id);
      showToast(`Saved ${repo.full_name}`);
    }
    persistSavedIds();
    if (state.savedOnly) render();
  }

  function initTheme() {
    let saved = "dark";
    try {
      saved = localStorage.getItem(THEME_KEY) || "dark";
    } catch {
      saved = "dark";
    }
    applyTheme(saved === "light" ? "light" : "dark");
  }

  function applyTheme(theme) {
    document.documentElement.dataset.theme = theme;
    const meta = document.getElementById("theme-color-meta");
    if (meta) meta.content = theme === "light" ? "#f4f7fb" : "#090d16";
    try {
      localStorage.setItem(THEME_KEY, theme);
    } catch {
      // ignore
    }
  }

  /* ---------- URL State Sync ---------- */

  function readUrlState() {
    const params = new URLSearchParams(window.location.search);
    const v = params.get("view");
    if (v === "tree" || v === "cards" || v === "table") state.view = v;
    const g = params.get("group");
    if (g === "lang-tier" || g === "tier-lang" || g === "owner" || g === "topic") state.groupBy = g;
    if (params.get("q")) state.query = params.get("q").trim().toLowerCase();
    if (params.get("lang")) state.language = params.get("lang");
    if (params.get("stars")) {
      const n = Number(params.get("stars"));
      if (Number.isFinite(n) && n >= 1000) state.minStars = n;
    }
    if (params.get("tier")) state.tierFilter = params.get("tier");
    if (params.get("lic")) state.license = params.get("lic");
    if (params.get("act")) state.activityDays = Number(params.get("act")) || 0;
    const s = params.get("sort");
    if (s === "stars" || s === "forks" || s === "pushed" || s === "name") state.sort = s;
    if (params.get("archived") === "0") state.hideArchived = false;
    if (params.get("forks") === "1") state.hideForks = true;
    if (params.get("saved") === "1") state.savedOnly = true;
  }

  function syncUrlState() {
    if (window.location.protocol === "file:") return;
    const p = new URLSearchParams();
    if (state.view !== "tree") p.set("view", state.view);
    if (state.groupBy !== "lang-tier") p.set("group", state.groupBy);
    if (state.query) p.set("q", state.query);
    if (state.language) p.set("lang", state.language);
    if (state.minStars !== 1000) p.set("stars", String(state.minStars));
    if (state.tierFilter) p.set("tier", state.tierFilter);
    if (state.license) p.set("lic", state.license);
    if (state.activityDays) p.set("act", String(state.activityDays));
    if (state.sort !== "stars") p.set("sort", state.sort);
    if (!state.hideArchived) p.set("archived", "0");
    if (state.hideForks) p.set("forks", "1");
    if (state.savedOnly) p.set("saved", "1");
    const qs = p.toString();
    const target = `${window.location.pathname}${qs ? "?" + qs : ""}${window.location.hash}`;
    window.history.replaceState(null, "", target);
  }

  /* ---------- Clipboard & Export ---------- */

  async function copyText(text) {
    if (navigator.clipboard && window.isSecureContext) {
      try {
        await navigator.clipboard.writeText(text);
        return true;
      } catch {
        // fallback below
      }
    }
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.style.position = "fixed";
    ta.style.left = "-9999px";
    document.body.append(ta);
    ta.select();
    let ok = false;
    try {
      ok = document.execCommand("copy");
    } catch {
      ok = false;
    }
    ta.remove();
    return ok;
  }

  function triggerDownload(filename, content, mime) {
    const blob = new Blob([content], { type: mime });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    document.body.append(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  function exportFiltered(format) {
    const list = state.visibleCache;
    if (!list.length) {
      showToast("Nothing to export.");
      return;
    }
    if (format === "json") {
      triggerDownload("1k-star-repos-filtered.json", JSON.stringify(list, null, 2), "application/json");
    } else if (format === "csv") {
      const esc = (v) => `"${String(v ?? "").replace(/"/g, '""')}"`;
      const header = ["full_name", "html_url", "stars", "forks", "language", "license", "pushed_at", "archived", "fork", "topics", "description"];
      const rows = [header.join(",")];
      for (const r of list) {
        rows.push([
          r.full_name,
          r.html_url,
          r.stars,
          r.forks,
          r.language || "",
          r.license || "",
          r.pushed_at || "",
          r.archived,
          r.fork,
          (r.topics || []).join(" "),
          r.description || "",
        ].map(esc).join(","));
      }
      triggerDownload("1k-star-repos-filtered.csv", rows.join("\n"), "text/csv");
    } else if (format === "md") {
      const capped = list.slice(0, 5000);
      const lines = [
        `# GitHub 1k+ Star Repos Export (${fmtNum(list.length)} matches)`,
        "",
        ...capped.map((r) => {
          const lang = r.language ? ` \`${r.language}\`` : "";
          const desc = r.description ? ` — ${r.description}` : "";
          return `- [${r.full_name}](${safeRepoUrl(r)}) ★ ${fmtNum(r.stars)}${lang}${desc}`;
        }),
      ];
      if (list.length > capped.length) {
        lines.push("", `*(Truncated at ${fmtNum(capped.length)} rows for Markdown readability.)*`);
      }
      triggerDownload("1k-star-repos-filtered.md", lines.join("\n"), "text/markdown");
    }
    showToast(`Exported ${fmtNum(list.length)} repos (${format.toUpperCase()})`);
  }

  /* ---------- Network & Streaming Gzip Decompression ---------- */

  async function fetchJson(url) {
    const res = await fetch(url, { cache: "no-cache" });
    if (!res.ok) throw new Error(`HTTP ${res.status} loading ${url}`);
    return res.json();
  }

  async function loadInitialData() {
    const errors = [];
    for (const base of DATA_BASES) {
      try {
        const [meta, top] = await Promise.all([
          fetchJson(`${base}meta.json`),
          fetchJson(`${base}repos-top.json`),
        ]);
        if (!meta || !Array.isArray(top)) throw new Error("Unexpected data format");
        return { base, meta, top };
      } catch (err) {
        errors.push(`${base}: ${err.message}`);
      }
    }
    throw new Error(`Unable to fetch index data (${errors.join("; ")})`);
  }

  function sanitizeRepo(r) {
    if (!r || typeof r !== "object" || typeof r.full_name !== "string") return null;
    return r;
  }

  async function loadFullNdjsonGz() {
    if (state.loadingFull || state.fullLoaded) return;
    if (typeof ReadableStream !== "function") {
      setDatasetStatus("Browser lacks streaming support; showing top 5,000.", "ready");
      els.datasetProgressWrap.hidden = true;
      state.shardFallbackUsed = true;
      return;
    }

    state.loadingFull = true;
    els.btnLoadFull.hidden = true;
    els.datasetProgressWrap.hidden = false;
    setDatasetStatus(`Streaming complete index (${fmtNum(state.meta.total_repos)} repos)…`, "loading");

    try {
      const url = `${state.base}repos.ndjson.gz`;
      const res = await fetch(url, { cache: "default" });
      if (!res.ok || !res.body) throw new Error(`HTTP ${res.status}`);

      const expectedBytes = Number(res.headers.get("content-length")) || state.meta?.stats?.all_file_bytes || 0;
      let receivedBytes = 0;

      // Peek first 2 bytes to detect gzip magic header (0x1f 0x8b). Some servers/proxies
      // transparently decompress .gz responses, so handle both raw NDJSON and gzip safely.
      const rawReader = res.body.getReader();
      const firstRead = await rawReader.read();
      if (firstRead.done || !firstRead.value || !firstRead.value.byteLength) {
        throw new Error("Empty dataset");
      }
      const firstChunk = firstRead.value;
      const isGzip = firstChunk.byteLength >= 2 && firstChunk[0] === 0x1f && firstChunk[1] === 0x8b;

      const replayStream = new ReadableStream({
        start(controller) {
          receivedBytes += firstChunk.byteLength;
          controller.enqueue(firstChunk);
        },
        async pull(controller) {
          const { done, value } = await rawReader.read();
          if (done) {
            controller.close();
            return;
          }
          receivedBytes += value.byteLength;
          if (expectedBytes > 0) {
            const pct = Math.min(99, Math.round((receivedBytes / expectedBytes) * 100));
            els.datasetProgressFill.style.width = `${pct}%`;
            els.datasetProgressPct.textContent = `${pct}%`;
          }
          controller.enqueue(value);
        },
      });

      const finalStream = isGzip
        ? (typeof DecompressionStream === "function"
            ? replayStream.pipeThrough(new DecompressionStream("gzip"))
            : (() => { throw new Error("Browser lacks DecompressionStream for gzip"); })())
        : replayStream;
      const reader = finalStream.getReader();
      const decoder = new TextDecoder("utf-8");
      const repos = [];
      let leftover = "";

      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        leftover += decoder.decode(value, { stream: true });
        const lines = leftover.split("\n");
        leftover = lines.pop() || "";
        for (const line of lines) {
          if (!line) continue;
          try {
            const parsed = sanitizeRepo(JSON.parse(line));
            if (parsed) repos.push(parsed);
          } catch {
            // skip malformed line
          }
        }
      }
      leftover += decoder.decode();
      if (leftover.trim()) {
        try {
          const parsed = sanitizeRepo(JSON.parse(leftover));
          if (parsed) repos.push(parsed);
        } catch {
          // ignore
        }
      }

      if (repos.length === 0) throw new Error("Empty dataset");
      state.allRepos = repos;
      state.fullLoaded = true;
      state.loadingFull = false;
      els.datasetProgressFill.style.width = "100%";
      els.datasetProgressPct.textContent = "100%";
      els.datasetProgressWrap.hidden = true;
      setDatasetStatus(`All ${fmtNum(repos.length)} repositories with 1,000+ stars loaded and ready.`, "ready");

      populateFilterDropdowns();
      renderOverviewStrip();
      render();
    } catch (err) {
      state.loadingFull = false;
      els.datasetProgressWrap.hidden = true;
      els.btnLoadFull.hidden = false;
      setDatasetStatus(`Showing top ${fmtNum(state.allRepos.length)} repos (full load failed: ${err.message}).`, "error");
    }
  }

  function setDatasetStatus(text, mode) {
    els.datasetStatus.textContent = text;
    els.datasetDot.classList.remove("is-loading", "is-error");
    els.datasetBar.classList.remove("is-ready", "is-error");
    if (mode === "loading") {
      els.datasetDot.classList.add("is-loading");
    } else if (mode === "ready") {
      els.datasetBar.classList.add("is-ready");
    } else if (mode === "error") {
      els.datasetDot.classList.add("is-error");
      els.datasetBar.classList.add("is-error");
    }
  }

  /* ---------- UI Population ---------- */

  function populateStats() {
    const meta = state.meta;
    const stats = meta.stats || {};
    els.statTotal.textContent = fmtNum(meta.total_repos);
    els.statStars.textContent = stats.total_stars ? fmtCompact(stats.total_stars) : "—";
    els.statLangs.textContent = fmtNum((meta.languages || []).length);
    const d = new Date(meta.updated_at);
    els.statUpdated.textContent = Number.isNaN(d.getTime()) ? meta.updated_at : updatedFmt.format(d);
    els.statUpdated.dateTime = meta.updated_at;
    els.downloadTop.href = `${state.base}repos-top.json`;
    els.downloadAll.href = `${state.base}repos.ndjson.gz`;
  }

  function populateFilterDropdowns() {
    // Languages
    const prevLang = state.language;
    els.languageSelect.replaceChildren(new Option("All languages", ""));
    const langs = state.meta.languages || [];
    for (const l of langs) {
      els.languageSelect.append(new Option(`${l.name} (${fmtNum(l.count)})`, l.name));
    }
    if (prevLang && !langs.some((l) => l.name === prevLang)) {
      els.languageSelect.append(new Option(prevLang, prevLang));
    }
    els.languageSelect.value = prevLang;

    // Licenses
    const prevLic = state.license;
    els.licenseSelect.replaceChildren(new Option("Any license", ""));
    const licenses = state.meta.stats?.top_licenses || [];
    if (licenses.length) {
      for (const lic of licenses) {
        els.licenseSelect.append(new Option(`${lic.name} (${fmtNum(lic.count)})`, lic.name));
      }
    } else {
      const counts = new Map();
      for (const r of state.allRepos) {
        if (r.license && r.license !== "NOASSERTION") {
          counts.set(r.license, (counts.get(r.license) || 0) + 1);
        }
      }
      [...counts.entries()]
        .sort((a, b) => b[1] - a[1])
        .slice(0, 20)
        .forEach(([name, count]) => {
          els.licenseSelect.append(new Option(`${name} (${fmtNum(count)})`, name));
        });
    }
    els.licenseSelect.value = prevLic;
  }

  function renderOverviewStrip() {
    const langs = state.meta.languages || [];
    const total = state.meta.total_repos || state.allRepos.length || 1;
    const topLangs = langs.slice(0, 12);
    let shown = 0;

    els.langBar.replaceChildren();
    els.langLegend.replaceChildren();

    for (const l of topLangs) {
      shown += l.count;
      const color = getLangColor(l.name);
      const pct = Math.max(0.8, (l.count / total) * 100);
      const seg = el("button", `lang-seg${state.language === l.name ? " is-active" : ""}`);
      seg.type = "button";
      seg.style.width = `${pct}%`;
      seg.style.background = color;
      seg.title = `${l.name}: ${fmtNum(l.count)} repos (${((l.count / total) * 100).toFixed(1)}%)`;
      seg.addEventListener("click", () => toggleLanguageFilter(l.name));
      els.langBar.append(seg);

      const item = el("button", `legend-item${state.language === l.name ? " is-active" : ""}`);
      item.type = "button";
      const dot = el("span", "legend-dot");
      dot.style.background = color;
      item.append(dot, el("span", null, l.name), el("span", "legend-count", fmtCompact(l.count)));
      item.addEventListener("click", () => toggleLanguageFilter(l.name));
      els.langLegend.append(item);
    }

    const rest = Math.max(0, total - shown);
    if (rest > 0) {
      const seg = el("div", "lang-seg");
      seg.style.width = `${(rest / total) * 100}%`;
      seg.style.background = "var(--border-strong)";
      seg.title = `Other languages: ${fmtNum(rest)} repos`;
      els.langBar.append(seg);
    }

    // Star tier quick filter pills
    els.tierPills.replaceChildren();
    const tierStats = new Map((state.meta.stats?.star_tiers || []).map((t) => [t.label, t.count]));
    if (!tierStats.size) {
      for (const r of state.allRepos) {
        const t = getTier(r.stars);
        tierStats.set(t.label, (tierStats.get(t.label) || 0) + 1);
      }
    }
    for (const tier of STAR_TIERS) {
      const pill = el("button", `tier-pill${state.tierFilter === tier.key ? " is-active" : ""}`);
      pill.type = "button";
      pill.style.setProperty("--tier-color", tier.color);
      pill.append(
        el("span", "tier-dot"),
        el("span", null, `★ ${tier.label}`),
        el("span", "tier-count", fmtCompact(tierStats.get(tier.label) || 0))
      );
      pill.addEventListener("click", () => {
        state.tierFilter = state.tierFilter === tier.key ? "" : tier.key;
        state.page = 1;
        state.autoExpandedOnce = false;
        renderOverviewStrip();
        render();
      });
      els.tierPills.append(pill);
    }
  }

  function toggleLanguageFilter(name) {
    state.language = state.language === name ? "" : name;
    els.languageSelect.value = state.language;
    state.page = 1;
    state.autoExpandedOnce = false;
    if (state.language) {
      state.openBranches.add(`L1:${state.language}`);
    }
    renderOverviewStrip();
    render();
  }

  function renderActiveChips() {
    els.activeChips.replaceChildren();
    const addChip = (label, onRemove) => {
      const chip = el("button", "filter-chip", `${label} ×`);
      chip.type = "button";
      chip.addEventListener("click", () => {
        onRemove();
        state.page = 1;
        renderOverviewStrip();
        render();
      });
      els.activeChips.append(chip);
    };
    if (state.query) addChip(`"${state.query}"`, () => { state.query = ""; els.searchInput.value = ""; });
    if (state.language) addChip(state.language, () => { state.language = ""; els.languageSelect.value = ""; });
    if (state.tierFilter) {
      const t = STAR_TIERS.find((x) => x.key === state.tierFilter);
      addChip(`Tier ${t ? t.label : state.tierFilter}`, () => { state.tierFilter = ""; });
    }
    if (state.license) addChip(state.license, () => { state.license = ""; els.licenseSelect.value = ""; });
    if (state.activityDays) addChip(`≤${state.activityDays}d`, () => { state.activityDays = 0; els.activitySelect.value = ""; });
    if (state.savedOnly) addChip("Saved only", () => { state.savedOnly = false; els.btnSavedToggle.classList.remove("is-active"); els.btnSavedToggle.setAttribute("aria-pressed", "false"); });
  }

  /* ---------- Filtering & Sorting ---------- */

  function getFilteredRepos() {
    const q = state.query;
    const lang = state.language;
    const minStars = state.minStars;
    const tierObj = state.tierFilter ? STAR_TIERS.find((t) => t.key === state.tierFilter) : null;
    const lic = state.license;
    const cutoffMs = state.activityDays ? nowMs - state.activityDays * 86400000 : 0;
    const hideArch = state.hideArchived;
    const hideFork = state.hideForks;
    const savedOnly = state.savedOnly;
    const savedIds = state.savedIds;

    const out = [];
    for (const r of state.allRepos) {
      if (hideArch && r.archived) continue;
      if (hideFork && r.fork) continue;
      if (savedOnly && !savedIds.has(r.id)) continue;
      const stars = r.stars || 0;
      if (stars < minStars) continue;
      if (tierObj && (stars < tierObj.min || stars > tierObj.max)) continue;
      if (lang && (r.language || "Unknown") !== lang) continue;
      if (lic && r.license !== lic) continue;
      if (cutoffMs && toMs(r) < cutoffMs) continue;
      if (q) {
        const hit =
          r.full_name.toLowerCase().includes(q) ||
          (r.description && r.description.toLowerCase().includes(q)) ||
          (r.language && r.language.toLowerCase().includes(q)) ||
          (Array.isArray(r.topics) && r.topics.some((t) => t.toLowerCase().includes(q)));
        if (!hit) continue;
      }
      out.push(r);
    }

    const mode = state.sort;
    if (mode === "forks") {
      out.sort((a, b) => (b.forks || 0) - (a.forks || 0) || (b.stars || 0) - (a.stars || 0));
    } else if (mode === "pushed") {
      out.sort((a, b) => toMs(b) - toMs(a) || (b.stars || 0) - (a.stars || 0));
    } else if (mode === "name") {
      out.sort((a, b) => a.full_name.localeCompare(b.full_name, "en", { sensitivity: "base" }));
    } else {
      out.sort((a, b) => (b.stars || 0) - (a.stars || 0) || a.id - b.id);
    }
    return out;
  }

  /* ---------- Tree Building ---------- */

  function buildTreeGroups(repos) {
    const map = new Map();
    const ensure = (key, label, color, isRound = true) => {
      let g = map.get(key);
      if (!g) {
        g = { key, label, color, isRound, count: 0, totalStars: 0, totalForks: 0, repos: [], subMap: new Map() };
        map.set(key, g);
      }
      return g;
    };

    const gMode = state.groupBy;
    for (const r of repos) {
      const lang = r.language || "Unknown";
      const tier = getTier(r.stars || 0);
      if (gMode === "lang-tier") {
        const g = ensure(lang, lang, getLangColor(lang), true);
        g.count += 1;
        g.totalStars += r.stars || 0;
        g.totalForks += r.forks || 0;
        let sub = g.subMap.get(tier.key);
        if (!sub) {
          sub = { key: `${lang}::${tier.key}`, label: `★ ${tier.label}`, color: tier.color, order: tier.min, repos: [], totalStars: 0 };
          g.subMap.set(tier.key, sub);
        }
        sub.repos.push(r);
        sub.totalStars += r.stars || 0;
      } else if (gMode === "tier-lang") {
        const g = ensure(tier.key, `★ ${tier.label}`, tier.color, false);
        g.order = tier.min;
        g.count += 1;
        g.totalStars += r.stars || 0;
        g.totalForks += r.forks || 0;
        let sub = g.subMap.get(lang);
        if (!sub) {
          sub = { key: `${tier.key}::${lang}`, label: lang, color: getLangColor(lang), repos: [], totalStars: 0 };
          g.subMap.set(lang, sub);
        }
        sub.repos.push(r);
        sub.totalStars += r.stars || 0;
      } else if (gMode === "owner") {
        const owner = getOwner(r);
        const g = ensure(owner, owner, hashColor(owner, ownerColorCache, 68, 62), false);
        g.count += 1;
        g.totalStars += r.stars || 0;
        g.totalForks += r.forks || 0;
        g.repos.push(r);
      } else {
        const topics = Array.isArray(r.topics) && r.topics.length ? r.topics : ["untagged"];
        const primary = topics[0];
        const g = ensure(primary, `#${primary}`, primary === "untagged" ? "#64748b" : hashColor(primary, topicColorCache, 72, 62), true);
        g.count += 1;
        g.totalStars += r.stars || 0;
        g.totalForks += r.forks || 0;
        g.repos.push(r);
      }
    }

    const groups = [...map.values()];
    if (gMode === "tier-lang") {
      groups.sort((a, b) => (b.order || 0) - (a.order || 0));
    } else {
      groups.sort((a, b) => b.count - a.count || b.totalStars - a.totalStars);
    }

    for (const g of groups) {
      if (g.subMap.size) {
        const subs = [...g.subMap.values()];
        if (gMode === "lang-tier") {
          subs.sort((a, b) => (b.order || 0) - (a.order || 0));
        } else {
          subs.sort((a, b) => b.repos.length - a.repos.length || b.totalStars - a.totalStars);
        }
        g.subGroups = subs;
      } else {
        g.subGroups = null;
      }
    }
    return groups;
  }

  function chevronSvg() {
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("width", "14");
    svg.setAttribute("height", "14");
    svg.setAttribute("fill", "none");
    svg.setAttribute("stroke", "currentColor");
    svg.setAttribute("stroke-width", "2.6");
    svg.setAttribute("stroke-linecap", "round");
    svg.setAttribute("stroke-linejoin", "round");
    const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
    path.setAttribute("d", "m9 6 6 6-6 6");
    svg.append(path);
    return svg;
  }

  function makeIconBtn(svgPath, title, onClick, extraClass = "") {
    const btn = el("button", `row-icon-btn${extraClass ? " " + extraClass : ""}`);
    btn.type = "button";
    btn.title = title;
    btn.setAttribute("aria-label", title);
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("width", "13");
    svg.setAttribute("height", "13");
    svg.setAttribute("fill", extraClass.includes("is-saved") ? "currentColor" : "none");
    svg.setAttribute("stroke", "currentColor");
    svg.setAttribute("stroke-width", "2");
    svg.setAttribute("stroke-linecap", "round");
    svg.setAttribute("stroke-linejoin", "round");
    const p = document.createElementNS("http://www.w3.org/2000/svg", "path");
    p.setAttribute("d", svgPath);
    svg.append(p);
    btn.append(svg);
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      onClick(btn);
    });
    return btn;
  }

  const ICON_BOOKMARK = "M19 21l-7-5-7 5V5a2 2 0 0 1 2-2h10a2 2 0 0 1 2 2z";
  const ICON_COPY = "M9 9h11v11H9z M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1";
  const ICON_INFO = "M12 22a10 10 0 1 0 0-20 10 10 0 0 0 0 20z M12 16v-4 M12 8h.01";

  function createRepoLeaf(repo) {
    const lang = repo.language || "Unknown";
    const langColor = getLangColor(lang);
    const leaf = el("div", "tree-leaf");
    leaf.style.setProperty("--lang-color", langColor);

    const main = el("div", "leaf-main");
    const titleRow = el("div", "leaf-title-row");

    const act = activityInfo(repo);
    const actDot = el("span", `activity-dot ${act.cls}`);
    actDot.title = act.label;

    const link = el("a", "leaf-link");
    link.href = safeRepoUrl(repo);
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    const ownerSpan = el("span", "leaf-owner");
    appendHighlighted(ownerSpan, getOwner(repo), state.query);
    const nameSpan = el("span", "leaf-name");
    appendHighlighted(nameSpan, getRepoShort(repo), state.query);
    link.append(ownerSpan, el("span", "leaf-slash", "/"), nameSpan);

    titleRow.append(actDot, link);
    if (repo.archived) titleRow.append(el("span", "pill pill-archived", "Archived"));
    if (repo.fork) titleRow.append(el("span", "pill pill-fork", "Fork"));

    main.append(titleRow);

    if (repo.description) {
      const desc = el("p", "leaf-desc");
      appendHighlighted(desc, repo.description, state.query);
      desc.title = repo.description;
      main.append(desc);
    }

    const meta = el("div", "leaf-meta");
    if (state.groupBy !== "lang-tier") {
      const lp = el("span", "pill pill-lang");
      lp.style.setProperty("--pill-color", langColor);
      lp.append(el("span", "pill-dot"), el("span", null, lang));
      meta.append(lp);
    }
    if (repo.license && repo.license !== "NOASSERTION") {
      meta.append(el("span", "pill pill-license", repo.license));
    }
    if (Array.isArray(repo.topics)) {
      for (const topic of repo.topics.slice(0, 3)) {
        const chip = el("button", "topic-tag", `#${topic}`);
        chip.type = "button";
        chip.title = `Filter by topic #${topic}`;
        chip.addEventListener("click", (e) => {
          e.stopPropagation();
          state.query = topic.toLowerCase();
          els.searchInput.value = topic;
          state.page = 1;
          state.autoExpandedOnce = false;
          render();
        });
        meta.append(chip);
      }
    }
    if (meta.childNodes.length) main.append(meta);

    const right = el("div", "leaf-right");
    const metrics = el("div", "leaf-metrics");
    const starEl = el("span", "metric-stars", `★ ${fmtNum(repo.stars)}`);
    starEl.title = `${fmtNum(repo.stars)} stars`;
    const forkEl = el("span", "metric-forks", `⑂ ${fmtCompact(repo.forks)}`);
    forkEl.title = `${fmtNum(repo.forks)} forks`;
    const dateEl = el("span", "metric-date", fmtDate(repo.pushed_at));
    dateEl.title = repo.pushed_at ? `Last pushed: ${repo.pushed_at}` : "";
    metrics.append(starEl, forkEl, dateEl);

    const actions = el("div", "leaf-actions");
    const saved = state.savedIds.has(repo.id);
    actions.append(
      makeIconBtn(ICON_BOOKMARK, saved ? "Remove bookmark" : "Save bookmark", (btn) => {
        toggleSaved(repo);
        const isNow = state.savedIds.has(repo.id);
        btn.classList.toggle("is-saved", isNow);
        const svg = btn.querySelector("svg");
        if (svg) svg.setAttribute("fill", isNow ? "currentColor" : "none");
      }, saved ? "is-saved" : ""),
      makeIconBtn(ICON_COPY, "Copy git clone command", async (btn) => {
        const ok = await copyText(`git clone ${safeRepoUrl(repo)}.git`);
        btn.classList.toggle("is-copied", ok);
        showToast(ok ? `Copied git clone for ${repo.full_name}` : "Copy failed");
        setTimeout(() => btn.classList.remove("is-copied"), 1300);
      }),
      makeIconBtn(ICON_INFO, "Inspect repository details", () => openDrawer(repo))
    );

    right.append(metrics, actions);
    leaf.append(main, right);
    return leaf;
  }

  function renderLeafBatch(container, repos, limitKey) {
    const limit = state.expandedLimits.get(limitKey) || TREE_INITIAL_LEAF_LIMIT;
    const shown = repos.slice(0, limit);
    const frag = document.createDocumentFragment();
    for (const r of shown) frag.append(createRepoLeaf(r));

    const remaining = repos.length - shown.length;
    if (remaining > 0) {
      const moreRow = el("div", "tree-more-row");
      const nextStep = Math.min(remaining, TREE_LOAD_STEP);
      const btnMore = el("button", "tree-more-btn", `Show ${fmtNum(nextStep)} more (${fmtNum(remaining)} remaining)`);
      btnMore.type = "button";
      btnMore.addEventListener("click", () => {
        state.expandedLimits.set(limitKey, limit + TREE_LOAD_STEP);
        renderLeafBatch(container, repos, limitKey);
      });
      moreRow.append(btnMore);
      if (remaining > TREE_LOAD_STEP && remaining <= 1500) {
        const btnAll = el("button", "tree-more-btn", `Show all ${fmtNum(remaining)}`);
        btnAll.type = "button";
        btnAll.addEventListener("click", () => {
          state.expandedLimits.set(limitKey, repos.length);
          renderLeafBatch(container, repos, limitKey);
        });
        moreRow.append(btnAll);
      }
      frag.append(moreRow);
    }
    container.replaceChildren(frag);
  }

  function renderTreeView(repos) {
    if (!repos.length) {
      els.resultsContainer.replaceChildren(createEmptyState());
      return;
    }

    const groups = buildTreeGroups(repos);
    const maxCount = Math.max(1, ...groups.map((g) => g.count));
    const totalStars = repos.reduce((s, r) => s + (r.stars || 0), 0);
    const totalForks = repos.reduce((s, r) => s + (r.forks || 0), 0);

    // Sensible auto-expand on initial load or active search/filter
    if (!state.autoExpandedOnce) {
      state.openBranches.clear();
      const autoCount = state.query || state.language || state.tierFilter ? Math.min(5, groups.length) : 2;
      for (let i = 0; i < autoCount; i += 1) {
        const g = groups[i];
        const l1Key = `L1:${g.key}`;
        state.openBranches.add(l1Key);
        if (g.subGroups && g.subGroups.length) {
          state.openBranches.add(`L2:${g.subGroups[0].key}`);
          if (state.query && g.subGroups.length > 1) {
            state.openBranches.add(`L2:${g.subGroups[1].key}`);
          }
        }
      }
      state.autoExpandedOnce = true;
    }

    const root = el("div", "tree-root");
    const head = el("div", "tree-root-header");
    const title = el("div", "tree-root-title");
    title.append(
      el("span", null, "🌳"),
      el("span", null, "github"),
      el("span", "tree-root-slash", "/"),
      el("span", null, "1k-star-repos"),
      el("span", "tree-root-slash", `· ${groups.length} groups`)
    );
    const meta = el("div", "tree-root-meta");
    meta.append(
      el("span", null, `${fmtNum(repos.length)} repos`),
      el("span", null, `★ ${fmtCompact(totalStars)} stars`),
      el("span", null, `⑂ ${fmtCompact(totalForks)} forks`)
    );
    head.append(title, meta);

    const body = el("div", "tree-body");
    const visibleGroups = groups.slice(0, state.branchLimit);

    for (const g of visibleGroups) {
      const l1Key = `L1:${g.key}`;
      const isOpen = state.openBranches.has(l1Key);
      const branch = el("div", `tree-branch${isOpen ? " is-open" : ""}`);
      branch.style.setProperty("--node-color", g.color);

      const row = el("button", "tree-branch-row");
      row.type = "button";
      row.setAttribute("aria-expanded", String(isOpen));

      const chev = el("span", "tree-chevron");
      chev.append(chevronSvg());
      const dot = el("span", `tree-node-dot${g.isRound ? " is-round" : ""}`);
      const label = el("span", "tree-branch-label", g.label);
      const subText = el("span", "tree-branch-sub", g.subGroups ? `${g.subGroups.length} tiers` : "repos");

      const bar = el("span", "tree-branch-bar");
      const fill = el("span", "tree-branch-bar-fill");
      fill.style.width = `${Math.max(4, (g.count / maxCount) * 100)}%`;
      bar.append(fill);

      const stats = el("span", "tree-branch-stats");
      stats.append(
        el("span", "tree-count-badge", fmtNum(g.count)),
        el("span", "tree-stars-badge", `★ ${fmtCompact(g.totalStars)}`)
      );

      row.append(chev, dot, label, subText, bar, stats);

      const children = el("div", "tree-children");
      children.hidden = !isOpen;

      const populateChildren = () => {
        if (children.dataset.rendered === "1") return;
        children.dataset.rendered = "1";
        if (g.subGroups) {
          for (const sub of g.subGroups) {
            const l2Key = `L2:${sub.key}`;
            const subOpen = state.openBranches.has(l2Key);
            const subBranch = el("div", `tree-branch tree-branch-subnode${subOpen ? " is-open" : ""}`);
            subBranch.style.setProperty("--node-color", sub.color);

            const subRow = el("button", "tree-branch-row");
            subRow.type = "button";
            subRow.setAttribute("aria-expanded", String(subOpen));
            const sChev = el("span", "tree-chevron");
            sChev.append(chevronSvg());
            const sDot = el("span", "tree-node-dot is-round");
            const sLabel = el("span", "tree-branch-label", sub.label);
            const sStats = el("span", "tree-branch-stats");
            sStats.style.marginLeft = "auto";
            sStats.append(
              el("span", "tree-count-badge", fmtNum(sub.repos.length)),
              el("span", "tree-stars-badge", `★ ${fmtCompact(sub.totalStars)}`)
            );
            subRow.append(sChev, sDot, sLabel, sStats);

            const leafWrap = el("div", "tree-children");
            leafWrap.hidden = !subOpen;
            if (subOpen) {
              leafWrap.dataset.rendered = "1";
              renderLeafBatch(leafWrap, sub.repos, l2Key);
            }

            subRow.addEventListener("click", () => {
              const nowOpen = !subBranch.classList.contains("is-open");
              subBranch.classList.toggle("is-open", nowOpen);
              subRow.setAttribute("aria-expanded", String(nowOpen));
              leafWrap.hidden = !nowOpen;
              if (nowOpen) {
                state.openBranches.add(l2Key);
                if (leafWrap.dataset.rendered !== "1") {
                  leafWrap.dataset.rendered = "1";
                  renderLeafBatch(leafWrap, sub.repos, l2Key);
                }
              } else {
                state.openBranches.delete(l2Key);
              }
            });

            subBranch.append(subRow, leafWrap);
            children.append(subBranch);
          }
        } else {
          renderLeafBatch(children, g.repos, l1Key);
        }
      };

      if (isOpen) populateChildren();

      row.addEventListener("click", () => {
        const nowOpen = !branch.classList.contains("is-open");
        branch.classList.toggle("is-open", nowOpen);
        row.setAttribute("aria-expanded", String(nowOpen));
        children.hidden = !nowOpen;
        if (nowOpen) {
          state.openBranches.add(l1Key);
          populateChildren();
        } else {
          state.openBranches.delete(l1Key);
        }
      });

      branch.append(row, children);
      body.append(branch);
    }

    if (groups.length > visibleGroups.length) {
      const rem = groups.length - visibleGroups.length;
      const moreRow = el("div", "tree-more-row");
      const btn = el("button", "tree-more-btn", `Show ${Math.min(rem, 60)} more groups (${fmtNum(rem)} remaining)`);
      btn.type = "button";
      btn.addEventListener("click", () => {
        state.branchLimit += 60;
        renderTreeView(state.visibleCache);
      });
      moreRow.append(btn);
      body.append(moreRow);
    }

    root.append(head, body);
    els.resultsContainer.replaceChildren(root);
    els.pagination.replaceChildren();
  }

  /* ---------- Cards & Table Views ---------- */

  function renderCardsView(repos) {
    if (!repos.length) {
      els.resultsContainer.replaceChildren(createEmptyState());
      els.pagination.replaceChildren();
      return;
    }
    const totalPages = Math.max(1, Math.ceil(repos.length / PAGE_SIZE));
    state.page = Math.min(Math.max(1, state.page), totalPages);
    const slice = repos.slice((state.page - 1) * PAGE_SIZE, state.page * PAGE_SIZE);

    const grid = el("div", "repo-grid");
    for (const r of slice) {
      const lang = r.language || "Unknown";
      const color = getLangColor(lang);
      const card = el("article", "repo-card");
      card.style.setProperty("--lang-color", color);

      const head = el("div", "repo-card-head");
      const title = el("h3", "repo-card-title");
      const link = el("a", "leaf-link");
      link.href = safeRepoUrl(r);
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      appendHighlighted(link, r.full_name, state.query);
      title.append(link);

      const acts = el("div", "leaf-actions");
      const saved = state.savedIds.has(r.id);
      acts.append(
        makeIconBtn(ICON_BOOKMARK, saved ? "Remove bookmark" : "Save bookmark", (btn) => {
          toggleSaved(r);
          const isNow = state.savedIds.has(r.id);
          btn.classList.toggle("is-saved", isNow);
          const svg = btn.querySelector("svg");
          if (svg) svg.setAttribute("fill", isNow ? "currentColor" : "none");
        }, saved ? "is-saved" : ""),
        makeIconBtn(ICON_INFO, "Inspect", () => openDrawer(r))
      );
      head.append(title, acts);

      const badges = el("div", "leaf-meta");
      const lp = el("span", "pill pill-lang");
      lp.style.setProperty("--pill-color", color);
      lp.append(el("span", "pill-dot"), el("span", null, lang));
      badges.append(lp);
      if (r.license && r.license !== "NOASSERTION") badges.append(el("span", "pill pill-license", r.license));
      if (r.archived) badges.append(el("span", "pill pill-archived", "Archived"));

      const desc = el("p", "repo-card-desc");
      appendHighlighted(desc, r.description || "No description provided.", state.query);

      const footer = el("div", "repo-card-footer");
      const metrics = el("div", "leaf-metrics");
      metrics.append(
        el("span", "metric-stars", `★ ${fmtNum(r.stars)}`),
        el("span", "metric-forks", `⑂ ${fmtCompact(r.forks)}`),
        el("span", "metric-date", fmtDate(r.pushed_at))
      );
      const cloneBtn = el("button", "mini-btn", "Copy clone");
      cloneBtn.type = "button";
      cloneBtn.addEventListener("click", async () => {
        const ok = await copyText(`git clone ${safeRepoUrl(r)}.git`);
        showToast(ok ? `Copied git clone for ${r.full_name}` : "Copy failed");
      });
      footer.append(metrics, cloneBtn);

      card.append(head, badges, desc, footer);
      grid.append(card);
    }

    els.resultsContainer.replaceChildren(grid);
    renderPagination(totalPages);
  }

  function renderTableView(repos) {
    if (!repos.length) {
      els.resultsContainer.replaceChildren(createEmptyState());
      els.pagination.replaceChildren();
      return;
    }
    const totalPages = Math.max(1, Math.ceil(repos.length / PAGE_SIZE));
    state.page = Math.min(Math.max(1, state.page), totalPages);
    const slice = repos.slice((state.page - 1) * PAGE_SIZE, state.page * PAGE_SIZE);

    const wrap = el("div", "table-wrap");
    const table = el("table", "repo-table");
    const thead = el("thead");
    const hr = el("tr");
    for (const [label, cls] of [
      ["Repository", ""],
      ["Language", ""],
      ["Stars", "num"],
      ["Forks", "num"],
      ["License", ""],
      ["Pushed", "num"],
      ["Actions", "num"],
    ]) {
      hr.append(el("th", cls, label));
    }
    thead.append(hr);

    const tbody = el("tbody");
    for (const r of slice) {
      const lang = r.language || "Unknown";
      const color = getLangColor(lang);
      const tr = el("tr");

      const tdRepo = el("td", "table-repo-cell");
      const link = el("a", "leaf-link");
      link.href = safeRepoUrl(r);
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      appendHighlighted(link, r.full_name, state.query);
      tdRepo.append(link);
      if (r.description) tdRepo.append(el("div", "table-desc", r.description));

      const tdLang = el("td");
      const lp = el("span", "pill pill-lang");
      lp.style.setProperty("--pill-color", color);
      lp.append(el("span", "pill-dot"), el("span", null, lang));
      tdLang.append(lp);

      const tdStars = el("td", "num metric-stars", fmtNum(r.stars));
      const tdForks = el("td", "num", fmtCompact(r.forks));
      const tdLic = el("td", null, r.license && r.license !== "NOASSERTION" ? r.license : "—");
      const tdDate = el("td", "num", fmtDate(r.pushed_at));

      const tdAct = el("td", "num");
      const acts = el("div", "leaf-actions");
      const saved = state.savedIds.has(r.id);
      acts.append(
        makeIconBtn(ICON_BOOKMARK, saved ? "Remove bookmark" : "Save", (btn) => {
          toggleSaved(r);
          const isNow = state.savedIds.has(r.id);
          btn.classList.toggle("is-saved", isNow);
          const svg = btn.querySelector("svg");
          if (svg) svg.setAttribute("fill", isNow ? "currentColor" : "none");
        }, saved ? "is-saved" : ""),
        makeIconBtn(ICON_COPY, "Copy clone", async () => {
          const ok = await copyText(`git clone ${safeRepoUrl(r)}.git`);
          showToast(ok ? `Copied git clone for ${r.full_name}` : "Copy failed");
        }),
        makeIconBtn(ICON_INFO, "Details", () => openDrawer(r))
      );
      tdAct.append(acts);

      tr.append(tdRepo, tdLang, tdStars, tdForks, tdLic, tdDate, tdAct);
      tbody.append(tr);
    }

    table.append(thead, tbody);
    wrap.append(table);
    els.resultsContainer.replaceChildren(wrap);
    renderPagination(totalPages);
  }

  function renderPagination(totalPages) {
    els.pagination.replaceChildren();
    if (totalPages <= 1) return;
    const nav = el("nav", "pagination");
    nav.setAttribute("aria-label", "Pagination");

    const addBtn = (label, page, disabled, active) => {
      const b = el("button", `page-btn${active ? " is-active" : ""}`, label);
      b.type = "button";
      b.disabled = disabled;
      b.addEventListener("click", () => {
        state.page = page;
        render();
        els.resultsSection.scrollIntoView({ behavior: "smooth", block: "start" });
      });
      nav.append(b);
    };

    addBtn("Prev", state.page - 1, state.page <= 1, false);
    const pages = new Set([1, totalPages, state.page, state.page - 1, state.page + 1]);
    let prev = 0;
    for (const p of [...pages].filter((x) => x >= 1 && x <= totalPages).sort((a, b) => a - b)) {
      if (prev && p - prev > 1) nav.append(el("span", "page-ellipsis", "…"));
      addBtn(fmtNum(p), p, false, p === state.page);
      prev = p;
    }
    addBtn("Next", state.page + 1, state.page >= totalPages, false);
    els.pagination.append(nav);
  }

  function createEmptyState() {
    const box = el("div", "empty-state");
    box.append(
      el("div", "empty-icon", "☆"),
      el("h3", "empty-title", "No matching repositories"),
      el("p", "empty-text", "Try clearing your search, lowering the star threshold, or switching off filters.")
    );
    const btn = el("button", "mini-btn", "Reset all filters");
    btn.type = "button";
    btn.addEventListener("click", resetFilters);
    box.append(btn);
    return box;
  }

  /* ---------- Detail Drawer ---------- */

  function openDrawer(repo) {
    const lang = repo.language || "Unknown";
    const color = getLangColor(lang);
    const url = safeRepoUrl(repo);
    els.drawerAccentBar.style.background = color;
    els.drawerOwner.textContent = getOwner(repo);
    els.drawerRepo.textContent = getRepoShort(repo);

    els.drawerBody.replaceChildren();
    els.drawerBody.append(el("p", "drawer-desc", repo.description || "No description provided."));

    const pills = el("div", "leaf-meta");
    const lp = el("span", "pill pill-lang");
    lp.style.setProperty("--pill-color", color);
    lp.append(el("span", "pill-dot"), el("span", null, lang));
    pills.append(lp);
    const tier = getTier(repo.stars || 0);
    const tp = el("span", "pill pill-lang");
    tp.style.setProperty("--pill-color", tier.color);
    tp.append(el("span", null, `Tier ${tier.label}`));
    pills.append(tp);
    if (repo.license) pills.append(el("span", "pill pill-license", repo.license));
    if (repo.archived) pills.append(el("span", "pill pill-archived", "Archived"));
    if (repo.fork) pills.append(el("span", "pill pill-fork", "Fork"));
    els.drawerBody.append(pills);

    const grid = el("div", "drawer-stats-grid");
    for (const [label, val] of [
      ["Stars", fmtNum(repo.stars)],
      ["Forks", fmtNum(repo.forks)],
      ["Last Push", fmtDate(repo.pushed_at)],
    ]) {
      const box = el("div", "drawer-stat");
      box.append(el("div", "drawer-stat-label", label), el("div", "drawer-stat-val", val));
      grid.append(box);
    }
    els.drawerBody.append(grid);

    if (Array.isArray(repo.topics) && repo.topics.length) {
      const tWrap = el("div");
      tWrap.append(el("p", "drawer-section-label", "Topics"));
      const tList = el("div", "leaf-meta");
      for (const topic of repo.topics) {
        const chip = el("button", "topic-tag", `#${topic}`);
        chip.type = "button";
        chip.addEventListener("click", () => {
          closeDrawer();
          state.query = topic.toLowerCase();
          els.searchInput.value = topic;
          state.autoExpandedOnce = false;
          render();
        });
        tList.append(chip);
      }
      tWrap.append(tList);
      els.drawerBody.append(tWrap);
    }

    const cmdWrap = el("div");
    cmdWrap.append(el("p", "drawer-section-label", "Quick Copy Commands"));
    for (const cmd of [
      `git clone ${url}.git`,
      `gh repo clone ${repo.full_name}`,
      url,
    ]) {
      const row = el("div", "copy-cmd-row");
      row.append(el("code", null, cmd));
      const b = el("button", "mini-btn", "Copy");
      b.type = "button";
      b.addEventListener("click", async () => {
        const ok = await copyText(cmd);
        b.textContent = ok ? "Copied!" : "Failed";
        setTimeout(() => (b.textContent = "Copy"), 1200);
      });
      row.append(b);
      cmdWrap.append(row);
    }
    els.drawerBody.append(cmdWrap);

    const links = el("div", "drawer-links");
    const mainLink = el("a", "drawer-link-btn is-primary", "Open on GitHub ↗");
    mainLink.href = url;
    mainLink.target = "_blank";
    mainLink.rel = "noopener noreferrer";
    const issuesLink = el("a", "drawer-link-btn", "Issues");
    issuesLink.href = `${url}/issues`;
    issuesLink.target = "_blank";
    issuesLink.rel = "noopener noreferrer";
    const saveBtn = el("button", "drawer-link-btn", state.savedIds.has(repo.id) ? "★ Saved" : "☆ Save Repo");
    saveBtn.type = "button";
    saveBtn.addEventListener("click", () => {
      toggleSaved(repo);
      saveBtn.textContent = state.savedIds.has(repo.id) ? "★ Saved" : "☆ Save Repo";
    });
    links.append(mainLink, issuesLink, saveBtn);
    els.drawerBody.append(links);

    els.drawerBackdrop.hidden = false;
    els.repoDrawer.hidden = false;
    els.repoDrawer.setAttribute("aria-hidden", "false");
  }

  function closeDrawer() {
    els.drawerBackdrop.hidden = true;
    els.repoDrawer.hidden = true;
    els.repoDrawer.setAttribute("aria-hidden", "true");
  }

  /* ---------- Main Render ---------- */

  function render() {
    if (!state.meta) return;
    const visible = getFilteredRepos();
    state.visibleCache = visible;

    els.searchClear.hidden = !els.searchInput.value;
    els.groupControl.hidden = state.view !== "tree";
    els.treeOnlyBtns.hidden = state.view !== "tree";
    renderActiveChips();
    syncUrlState();

    const scopeText = state.fullLoaded
      ? "across the complete index"
      : `across top ${fmtNum(state.allRepos.length)} loaded so far`;
    els.resultCount.textContent = `${fmtNum(visible.length)} matching ${visible.length === 1 ? "repository" : "repositories"} ${scopeText}`;

    if (state.view === "tree") {
      renderTreeView(visible);
    } else if (state.view === "cards") {
      renderCardsView(visible);
    } else {
      renderTableView(visible);
    }
  }

  function resetFilters() {
    state.query = "";
    state.language = "";
    state.minStars = 1000;
    state.tierFilter = "";
    state.license = "";
    state.activityDays = 0;
    state.sort = "stars";
    state.hideArchived = true;
    state.hideForks = false;
    state.savedOnly = false;
    state.page = 1;
    state.branchLimit = TREE_INITIAL_BRANCH_LIMIT;
    state.autoExpandedOnce = false;

    els.searchInput.value = "";
    els.languageSelect.value = "";
    els.minStarsSelect.value = "1000";
    els.licenseSelect.value = "";
    els.activitySelect.value = "";
    els.sortSelect.value = "stars";
    els.hideArchived.checked = true;
    els.hideForks.checked = false;
    els.btnSavedToggle.classList.remove("is-active");
    els.btnSavedToggle.setAttribute("aria-pressed", "false");

    renderOverviewStrip();
    render();
  }

  /* ---------- Events & Boot ---------- */

  function cacheElements() {
    const ids = [
      "loading-panel", "error-panel", "error-title", "error-message", "error-details", "error-help",
      "workspace", "stat-total", "stat-stars", "stat-langs", "stat-updated",
      "btn-saved-toggle", "saved-count", "btn-export-menu", "export-menu",
      "download-top", "download-all", "btn-theme",
      "dataset-bar", "dataset-dot", "dataset-status", "dataset-progress-wrap",
      "dataset-progress-fill", "dataset-progress-pct", "btn-load-full",
      "lang-bar", "lang-legend", "tier-pills",
      "search-input", "search-clear", "group-control", "group-select",
      "language-select", "min-stars-select", "license-select", "activity-select",
      "sort-select", "hide-archived", "hide-forks", "active-chips",
      "tree-only-btns", "btn-expand-all", "btn-collapse-all", "btn-reset-filters",
      "notice", "results-section", "result-count", "results-container", "pagination",
      "drawer-backdrop", "repo-drawer", "drawer-accent-bar", "drawer-owner",
      "drawer-repo", "drawer-close", "drawer-body", "toast",
    ];
    for (const id of ids) {
      els[id.replace(/-([a-z])/g, (_, c) => c.toUpperCase())] = document.getElementById(id);
    }
  }

  function bindEvents() {
    els.btnTheme.addEventListener("click", () => {
      applyTheme(document.documentElement.dataset.theme === "dark" ? "light" : "dark");
    });

    els.btnSavedToggle.addEventListener("click", () => {
      state.savedOnly = !state.savedOnly;
      els.btnSavedToggle.classList.toggle("is-active", state.savedOnly);
      els.btnSavedToggle.setAttribute("aria-pressed", String(state.savedOnly));
      state.page = 1;
      state.autoExpandedOnce = false;
      render();
    });

    els.btnExportMenu.addEventListener("click", (e) => {
      e.stopPropagation();
      const open = els.exportMenu.hidden;
      els.exportMenu.hidden = !open;
      els.btnExportMenu.setAttribute("aria-expanded", String(open));
    });
    document.addEventListener("click", () => {
      els.exportMenu.hidden = true;
      els.btnExportMenu.setAttribute("aria-expanded", "false");
    });
    els.exportMenu.addEventListener("click", (e) => {
      const btn = e.target.closest("button[data-export]");
      if (btn) exportFiltered(btn.dataset.export);
      els.exportMenu.hidden = true;
    });

    els.btnLoadFull.addEventListener("click", loadFullNdjsonGz);

    els.searchInput.addEventListener("input", () => {
      els.searchClear.hidden = !els.searchInput.value;
      clearTimeout(state.searchTimer);
      state.searchTimer = setTimeout(() => {
        state.query = els.searchInput.value.trim().toLowerCase();
        state.page = 1;
        state.autoExpandedOnce = false;
        render();
      }, SEARCH_DEBOUNCE_MS);
    });
    els.searchClear.addEventListener("click", () => {
      els.searchInput.value = "";
      state.query = "";
      state.page = 1;
      state.autoExpandedOnce = false;
      render();
      els.searchInput.focus();
    });

    document.querySelectorAll(".view-tab").forEach((tab) => {
      tab.addEventListener("click", () => {
        state.view = tab.dataset.view;
        document.querySelectorAll(".view-tab").forEach((t) => {
          const active = t === tab;
          t.classList.toggle("is-active", active);
          t.setAttribute("aria-selected", String(active));
        });
        state.page = 1;
        render();
      });
    });

    els.groupSelect.addEventListener("change", () => {
      state.groupBy = els.groupSelect.value;
      state.branchLimit = TREE_INITIAL_BRANCH_LIMIT;
      state.autoExpandedOnce = false;
      render();
    });
    els.languageSelect.addEventListener("change", () => {
      state.language = els.languageSelect.value;
      state.page = 1;
      state.autoExpandedOnce = false;
      renderOverviewStrip();
      render();
    });
    els.minStarsSelect.addEventListener("change", () => {
      state.minStars = Number(els.minStarsSelect.value) || 1000;
      state.page = 1;
      state.autoExpandedOnce = false;
      render();
    });
    els.licenseSelect.addEventListener("change", () => {
      state.license = els.licenseSelect.value;
      state.page = 1;
      state.autoExpandedOnce = false;
      render();
    });
    els.activitySelect.addEventListener("change", () => {
      state.activityDays = Number(els.activitySelect.value) || 0;
      state.page = 1;
      state.autoExpandedOnce = false;
      render();
    });
    els.sortSelect.addEventListener("change", () => {
      state.sort = els.sortSelect.value;
      state.page = 1;
      render();
    });
    els.hideArchived.addEventListener("change", () => {
      state.hideArchived = els.hideArchived.checked;
      state.page = 1;
      render();
    });
    els.hideForks.addEventListener("change", () => {
      state.hideForks = els.hideForks.checked;
      state.page = 1;
      render();
    });

    els.btnExpandAll.addEventListener("click", () => {
      const groups = buildTreeGroups(state.visibleCache).slice(0, state.branchLimit);
      for (const g of groups.slice(0, 15)) {
        state.openBranches.add(`L1:${g.key}`);
        if (g.subGroups) {
          for (const sub of g.subGroups.slice(0, 2)) {
            state.openBranches.add(`L2:${sub.key}`);
          }
        }
      }
      renderTreeView(state.visibleCache);
    });
    els.btnCollapseAll.addEventListener("click", () => {
      state.openBranches.clear();
      renderTreeView(state.visibleCache);
    });
    els.btnResetFilters.addEventListener("click", resetFilters);

    els.drawerClose.addEventListener("click", closeDrawer);
    els.drawerBackdrop.addEventListener("click", closeDrawer);

    document.addEventListener("keydown", (e) => {
      const tag = document.activeElement?.tagName;
      const inInput = tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT";
      if (e.key === "Escape") {
        if (!els.repoDrawer.hidden) closeDrawer();
        else if (!els.exportMenu.hidden) els.exportMenu.hidden = true;
        else if (inInput && document.activeElement === els.searchInput) els.searchInput.blur();
      } else if (e.key === "/" && !inInput) {
        e.preventDefault();
        els.searchInput.focus();
      } else if (!inInput && state.view === "tree" && (e.key === "e" || e.key === "E")) {
        els.btnExpandAll.click();
      } else if (!inInput && state.view === "tree" && (e.key === "c" || e.key === "C")) {
        els.btnCollapseAll.click();
      }
    });
  }

  function applyControlsFromState() {
    els.searchInput.value = state.query;
    els.groupSelect.value = state.groupBy;
    els.minStarsSelect.value = String(state.minStars);
    els.activitySelect.value = state.activityDays ? String(state.activityDays) : "";
    els.sortSelect.value = state.sort;
    els.hideArchived.checked = state.hideArchived;
    els.hideForks.checked = state.hideForks;
    els.savedCount.textContent = fmtNum(state.savedIds.size);
    els.btnSavedToggle.classList.toggle("is-active", state.savedOnly);
    els.btnSavedToggle.setAttribute("aria-pressed", String(state.savedOnly));
    document.querySelectorAll(".view-tab").forEach((t) => {
      const active = t.dataset.view === state.view;
      t.classList.toggle("is-active", active);
      t.setAttribute("aria-selected", String(active));
    });
  }

  function showFatalError(title, message, details, showHelp) {
    els.loadingPanel.hidden = true;
    els.workspace.hidden = true;
    els.errorPanel.hidden = false;
    els.errorTitle.textContent = title;
    els.errorMessage.textContent = message;
    if (details) {
      els.errorDetails.textContent = details;
      els.errorDetails.hidden = false;
    }
    els.errorHelp.hidden = !showHelp;
  }

  async function init() {
    initTheme();
    cacheElements();
    readUrlState();
    bindEvents();

    if (window.location.protocol === "file:") {
      showFatalError(
        "Open this site through a local web server",
        "Modern browsers block fetch() calls when index.html is opened directly from disk (file://).",
        "GitHub Pages serves this automatically over HTTPS. For local viewing, run python3 -m http.server 8000.",
        true
      );
      return;
    }

    try {
      const { base, meta, top } = await loadInitialData();
      state.base = base;
      state.meta = meta;
      state.allRepos = top.map(sanitizeRepo).filter(Boolean);
      if (meta.stats?.language_colors) {
        langColors = { ...DEFAULT_LANG_COLORS, ...meta.stats.language_colors };
      }

      populateStats();
      populateFilterDropdowns();
      applyControlsFromState();
      renderOverviewStrip();

      els.loadingPanel.hidden = true;
      els.workspace.hidden = false;
      render();

      // Automatically stream the full repos.ndjson.gz so ALL 1k+ star repos populate the tree
      if (meta.total_repos > state.allRepos.length) {
        loadFullNdjsonGz();
      } else {
        state.fullLoaded = true;
        els.datasetProgressWrap.hidden = true;
        setDatasetStatus(`All ${fmtNum(state.allRepos.length)} indexed repositories loaded.`, "ready");
      }
    } catch (err) {
      showFatalError("Could not load repository index", err.message, "Check that data/ and docs/data/ contain meta.json, repos-top.json, and repos.ndjson.gz.", true);
    }
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init, { once: true });
  } else {
    init();
  }
})();
