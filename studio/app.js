/* Devlog Audio Studio: vanilla ES module, no build step.
 * Reads ../outputs/devlog_bundle.json and ../outputs/devlog.mp3 (served from the repo root).
 * Falls back to an embedded demo fixture when the bundle is missing (or when ?demo is in the URL). */
"use strict";

const BUNDLE_URL = "../outputs/devlog_bundle.json";
const AUDIO_URL = "../outputs/devlog.mp3";
const SPEEDS = [0.9, 1.0, 1.15, 1.35];
const SPEED_LABELS = ["0.9x", "1.0x", "1.15x", "1.35x"];
const SKIP_SEC = 5;
const COLORS = {
  paper: "#F4F2EE",
  ink: "#141414",
  rule: "#DCD7CE",
  panel: "#FAF9F6",
  stone: "#57534E",
  stone2: "#8A857C",
  accent: "#FF5B1F",
  bar: "#C9C2B6",
  divider: "rgba(20, 20, 20, 0.4)",
};
const SANS = 'Inter, "Segoe UI", system-ui, -apple-system, sans-serif';
const MONO = '"JetBrains Mono", Consolas, ui-monospace, monospace';

const $ = (id) => document.getElementById(id);
const audio = $("audio");

const DEMO_PEAKS = Array.from({ length: 144 }, (_, i) => {
  const env = 0.55 + 0.45 * Math.sin(i / 9.5) * Math.cos(i / 23);
  const burst = i % 17 < 4 ? 0.35 : 0;
  return Math.max(0.06, Math.min(1, Math.abs(env) * 0.8 + burst * 0.4));
});

/* Demo fixture: illustrative values only, used when no live bundle exists. */
const DEMO_BUNDLE = {
  mode: "demo",
  created_at: "2025-01-08T12:00:00Z",
  repo: {
    name: "example-api",
    branch: "main",
    commit_count: 3,
    date_start: "2025-01-06",
    date_end: "2025-01-08",
    total_files_touched: 5,
    total_insertions: 142,
    total_deletions: 37,
    unique_files: ["src/cache.py", "src/api/routes.py", "tests/test_cache.py", "README.md", "src/config.py"],
    commits: [
      {
        hash: "3f1a9c2d7e0b4a1c9d8e7f6a5b4c3d2e1f0a9b8c",
        short_hash: "3f1a9c2",
        date: "2025-01-06T10:12:00Z",
        subject: "Add LRU cache for route lookups",
        category: "feat",
        files_changed: 2,
        insertions: 88,
        deletions: 4,
        files: [
          { path: "src/cache.py", insertions: 70, deletions: 0, binary: false },
          { path: "src/api/routes.py", insertions: 18, deletions: 4, binary: false },
        ],
      },
      {
        hash: "9b2e7d4a1c0f3e5b6a7d8c9e0f1a2b3c4d5e6f70",
        short_hash: "9b2e7d4",
        date: "2025-01-07T15:40:00Z",
        subject: "Cover cache eviction with tests",
        category: "test",
        files_changed: 1,
        insertions: 41,
        deletions: 0,
        files: [{ path: "tests/test_cache.py", insertions: 41, deletions: 0, binary: false }],
      },
      {
        hash: "c4d5e6f70a1b2c3d4e5f60718293a4b5c6d7e8f9",
        short_hash: "c4d5e6f",
        date: "2025-01-08T09:05:00Z",
        subject: "Document cache settings and defaults",
        category: "docs",
        files_changed: 2,
        insertions: 13,
        deletions: 33,
        files: [
          { path: "README.md", insertions: 9, deletions: 30, binary: false },
          { path: "src/config.py", insertions: 4, deletions: 3, binary: false },
        ],
      },
    ],
  },
  script: {
    title: "Three commits, one cache",
    hook: "One cache, one set of tests, one honest README. Here is what changed, commit by commit.",
    full_narration: "Demo fixture narration.",
    narration_chars: 486,
    chapters: [
      {
        id: 1,
        heading: "A cache for route lookups",
        spoken_text: "First, the route lookups got a small least-recently-used cache. Most of the change lives in the cache module, with a short hook in the routes file.",
        commit_refs: ["3f1a9c2"],
        cited_files: ["src/cache.py", "src/api/routes.py"],
        start_sec: 0,
        end_sec: 21.6,
      },
      {
        id: 2,
        heading: "Tests for eviction",
        spoken_text: "Next, the eviction path got its own tests. Forty-one new lines check that the oldest entry leaves first when the cache is full.",
        commit_refs: ["9b2e7d4"],
        cited_files: ["tests/test_cache.py"],
        start_sec: 21.6,
        end_sec: 41.0,
      },
      {
        id: 3,
        heading: "Docs catch up",
        spoken_text: "Last, the README and the config defaults were brought in line with the cache size, and the stale notes were removed.",
        commit_refs: ["c4d5e6f"],
        cited_files: ["README.md", "src/config.py"],
        start_sec: 41.0,
        end_sec: 58.4,
      },
    ],
  },
  verification: {
    passed: true,
    grounded_commit_count: 3,
    total_repo_commits: 3,
    grounded_file_count: 5,
    narration_chars: 486,
    checks: [
      { name: "commit_grounding", passed: true, detail: "3/3 commits cited in narration exist in repo.commits" },
      { name: "file_grounding", passed: true, detail: "5/5 cited files exist in repo.unique_files" },
      { name: "numeric_claims", passed: true, detail: "All numeric claims match diff stats" },
      { name: "spoken_hygiene", passed: true, detail: "No raw hashes, code fences, or markdown in spoken_text" },
      { name: "character_budget", passed: true, detail: "486 chars recorded" },
    ],
    errors: [],
    warnings: ["Demo fixture: values are illustrative, not from a live run."],
  },
  audio: {
    file: "devlog.mp3",
    file_bytes: 1184000,
    sha256: null,
    duration_seconds: 58.4,
    sample_rate_hz: 32000,
    bitrate_kbps: 128,
    channel_mode: "mono",
    frame_count: 1867,
    voice_id: "demo-voice-id",
    waveform_source: "devlog.mp3",
    waveform_peaks: DEMO_PEAKS,
  },
  gmi_run: {
    pricing_basis: "GMI-hosted list price, not invoiced",
    total_list_price_micro_usd: 1234,
    total_list_price_usd: 0.001234,
    total_elapsed_seconds: 9.8,
    stages: [
      {
        step: 1,
        name: "script",
        label: "Narration script",
        model_id: "Qwen/Qwen3.6-35B-A3B",
        request_id: "demo-req-stage1-0001",
        status: "succeeded",
        elapsed_seconds: 4.1,
        prompt_tokens: 812,
        completion_tokens: 264,
        list_price_micro_usd: 310,
        list_price_usd: 0.00031,
      },
      {
        step: 2,
        name: "tts",
        label: "Speech synthesis",
        model_id: "minimax-tts-speech-2.8-turbo",
        request_id: "demo-req-stage2-0002",
        status: "succeeded",
        elapsed_seconds: 5.7,
        narration_chars: 486,
        list_price_micro_usd: 924,
        list_price_usd: 0.000924,
      },
    ],
  },
};

const state = {
  live: false,
  chapters: [],
  commits: [],
  peaks: [],
  duration: 0,
  speedIndex: 1,
  audioError: false,
  pendingSeek: null,
  graphTried: false,
  audioCtx: null,
  analyser: null,
  analyserBuf: null,
  activeChapter: -2,
  selectedCommit: null,
  dragging: false,
  layout: { w: 0, h: 0, dpr: 1 },
  baseCanvas: null,
  playedCanvas: null,
  rafId: 0,
  vuLevel: 0,
};

/* ---------- helpers ---------- */
function arr(x) { return Array.isArray(x) ? x : []; }
function num(v, fallback = 0) { const n = Number(v); return Number.isFinite(n) ? n : fallback; }
function hasValue(v) { return v !== null && v !== undefined && v !== "" && Number.isFinite(Number(v)); }
function clamp(v, lo, hi) { return Math.min(hi, Math.max(lo, v)); }
function pad2(n) { return String(n).padStart(2, "0"); }
function fmtInt(v) { return hasValue(v) ? Number(v).toLocaleString("en-US") : "\u2013"; }
function fmtUsd(v, digits = 6) { return hasValue(v) ? `$${Number(v).toFixed(digits)}` : "\u2013"; }
function fmtSec(v) { return hasValue(v) ? `${Number(v).toFixed(2)} s` : "\u2013"; }
function fmtClock(sec) {
  const s = Math.max(0, Math.floor(num(sec)));
  return `${pad2(Math.floor(s / 60))}:${pad2(s % 60)}`;
}
function fmtPrecise(sec) {
  const t = Math.max(0, num(sec));
  const whole = Math.floor(t);
  return `${fmtClock(whole)}.${Math.floor((t - whole) * 10)}`;
}
function shortHash(h) { return String(h || "").slice(0, 7); }

/* Safe element builder: text goes through textContent, never innerHTML. */
function el(tag, attrs = {}, children = []) {
  const node = document.createElement(tag);
  Object.entries(attrs).forEach(([key, value]) => {
    if (value === undefined || value === null || value === false) return;
    if (key === "text") node.textContent = String(value);
    else if (key === "class") node.className = String(value);
    else if (key === "dataset") Object.assign(node.dataset, value);
    else if (key.startsWith("on") && typeof value === "function") node.addEventListener(key.slice(2), value);
    else node.setAttribute(key, value === true ? "" : String(value));
  });
  const list = Array.isArray(children) ? children : [children];
  list.forEach((child) => {
    if (child === null || child === undefined || child === false) return;
    node.append(child instanceof Node ? child : document.createTextNode(String(child)));
  });
  return node;
}

function sameCommitRef(ref, commit) {
  const r = String(ref || "").trim().toLowerCase();
  if (!r) return false;
  const full = String(commit.hash || "").toLowerCase();
  const short = String(commit.short_hash || "").toLowerCase();
  return r === full || (short !== "" && r === short) || (r.length >= 7 && full.startsWith(r));
}
function findCommit(ref) { return state.commits.find((c) => sameCommitRef(ref, c)) || null; }
function chapterIndexForCommit(commit) {
  return state.chapters.findIndex((ch) => arr(ch.commit_refs).some((r) => sameCommitRef(r, commit)));
}
function chapterIndexAt(t) {
  const list = state.chapters;
  if (!list.length) return -1;
  for (let i = 0; i < list.length; i++) {
    if (t < num(list[i].end_sec, Infinity)) return i;
  }
  return list.length - 1;
}
function duration() {
  if (Number.isFinite(audio.duration) && audio.duration > 0) return audio.duration;
  return state.duration || 0;
}
function currentTime() {
  return state.pendingSeek !== null ? state.pendingSeek : audio.currentTime || 0;
}
function setStatus(message) { $("status-line").textContent = message; }
function showError(message) {
  const banner = $("error-banner");
  banner.textContent = message;
  banner.hidden = false;
}

function normalizePeaks(raw) {
  const values = arr(raw).map((p) => Math.abs(num(p)));
  if (!values.length) return DEMO_PEAKS.slice();
  const max = values.reduce((m, v) => (v > m ? v : m), 0) || 1;
  return values.map((v) => v / max);
}

/* Scroll a node into view inside its nearest scrollable ancestor only (never the page). */
function revealIn(node) {
  if (!node) return;
  let box = node.parentElement;
  while (box && box !== document.body) {
    const overflowY = getComputedStyle(box).overflowY;
    if ((overflowY === "auto" || overflowY === "scroll") && box.scrollHeight > box.clientHeight + 1) break;
    box = box.parentElement;
  }
  if (!box || box === document.body) return;
  const b = box.getBoundingClientRect();
  const r = node.getBoundingClientRect();
  if (r.top < b.top + 16 || r.bottom > b.bottom - 16) {
    box.scrollTo({ top: box.scrollTop + (r.top - b.top) - 40, behavior: "smooth" });
  }
}

/* ---------- loading ---------- */
async function loadBundle() {
  if (new URLSearchParams(location.search).has("demo")) {
    return { bundle: DEMO_BUNDLE, live: false, error: null };
  }
  let response;
  try {
    response = await fetch(BUNDLE_URL, { cache: "no-store" });
  } catch (err) {
    return { bundle: DEMO_BUNDLE, live: false, error: `Could not reach ${BUNDLE_URL} (${err.message}). Showing demo fixture.` };
  }
  if (response.status === 404) return { bundle: DEMO_BUNDLE, live: false, error: null };
  if (!response.ok) {
    return { bundle: DEMO_BUNDLE, live: false, error: `HTTP ${response.status} loading ${BUNDLE_URL}. Showing demo fixture.` };
  }
  try {
    const json = await response.json();
    if (!json || typeof json !== "object" || !json.repo || !json.script) {
      throw new Error("missing repo or script section");
    }
    return { bundle: json, live: true, error: null };
  } catch (err) {
    return { bundle: DEMO_BUNDLE, live: false, error: `Bundle parse failed: ${err.message}. Showing demo fixture.` };
  }
}

/* ---------- rendering: masthead, chapters ---------- */
function renderMasthead(b) {
  const repo = b.repo || {};
  const script = b.script || {};
  const title = script.title || repo.name || "Devlog";
  document.title = `${title} \u00b7 Devlog Audio Studio`;
  $("repo-title").textContent = title;
  $("hook-line").textContent = script.hook || "";
  $("repo-meta").textContent = [
    `${repo.name || "repo"} @ ${repo.branch || "?"}`,
    `${fmtInt(repo.commit_count)} commits`,
    `${repo.date_start || "?"} \u2192 ${repo.date_end || "?"}`,
    `${fmtInt(repo.total_files_touched)} files`,
    `+${fmtInt(repo.total_insertions)} / -${fmtInt(repo.total_deletions)}`,
  ].join("  \u00b7  ");
  const badge = $("badge-mode");
  badge.textContent = state.live ? "LIVE GMI RUN" : "DEMO PREVIEW MODE (run devlog.py --live)";
  badge.className = `badge ${state.live ? "badge-live" : "badge-demo"}`;
}

function commitPill(c) {
  return el("button", {
    class: "pill",
    type: "button",
    dataset: { hash: String(c.hash || "") },
    title: `${c.hash || ""}\n${c.subject || ""}`,
    "aria-label": `Show diff for ${c.short_hash || shortHash(c.hash)}`,
    onclick: () => selectCommit(c.hash, { switchTab: true }),
  }, [
    el("span", { class: "pill-hash mono", text: c.short_hash || shortHash(c.hash) }),
    el("span", { class: "pill-subject", text: c.subject || "(no subject)" }),
    el("span", { class: "pill-diff mono", text: `+${fmtInt(c.insertions)} / -${fmtInt(c.deletions)}` }),
  ]);
}

function renderChapters() {
  const list = $("chapter-list");
  list.replaceChildren();
  $("chapter-count").textContent = `${state.chapters.length} chapters \u00b7 ${state.commits.length} commits`;
  if (!state.chapters.length) {
    list.append(el("li", { class: "empty", text: "No chapters in this bundle." }));
    return;
  }
  state.chapters.forEach((ch, i) => {
    const pills = arr(ch.commit_refs).map((ref) => {
      const commit = findCommit(ref);
      if (!commit) return el("span", { class: "pill pill-missing mono", title: "Not found in repo.commits", text: String(ref || "unknown ref") });
      return commitPill(commit);
    });
    const files = arr(ch.cited_files).map((p) => el("span", { class: "file-tag mono", text: p }));
    const li = el("li", { class: "chapter", id: `chapter-${i}`, dataset: { index: String(i) } }, [
      el("button", { class: "chapter-head", type: "button", "aria-label": `Play chapter ${i + 1}: ${ch.heading || ""}` }, [
        el("span", { class: "chapter-num mono", text: pad2(i + 1) }),
        el("span", { class: "chapter-time mono", text: `${fmtClock(ch.start_sec)} \u2013 ${fmtClock(ch.end_sec)}` }),
        el("span", { class: "chapter-title", text: ch.heading || `Chapter ${i + 1}` }),
        el("span", { class: "chapter-play", "aria-hidden": "true", text: "\u25b6" }),
      ]),
      el("p", { class: "spoken", text: ch.spoken_text || "" }),
      pills.length ? el("div", { class: "pills" }, pills) : null,
      files.length ? el("div", { class: "files" }, files) : null,
    ]);
    li.addEventListener("click", (e) => {
      if (e.target instanceof Element && e.target.closest(".pill")) return;
      playChapter(i);
    });
    list.append(li);
  });
}

/* ---------- rendering: fact gate ---------- */
function renderIssues(id, items, emptyText) {
  const list = $(id);
  list.replaceChildren();
  if (!items.length) {
    list.append(el("li", { class: "none mono", text: emptyText }));
    return;
  }
  items.forEach((item) => {
    list.append(el("li", { text: typeof item === "string" ? item : JSON.stringify(item) }));
  });
}

function renderFact(b) {
  const v = b.verification || {};
  const repo = b.repo || {};
  const passed = v.passed === true;
  const status = $("fact-status");
  status.textContent = passed ? "PASSED \u00b7 pre-TTS gate" : "FAILED \u00b7 do not publish";
  status.className = `badge ${passed ? "badge-pass" : "badge-fail"}`;

  $("fact-commits").textContent = `${fmtInt(v.grounded_commit_count)}/${fmtInt(v.total_repo_commits)} commits`;
  $("fact-files").textContent = `${fmtInt(v.grounded_file_count)} files`;
  const chars = hasValue(v.narration_chars) ? v.narration_chars : (b.script || {}).narration_chars;
  $("fact-chars").textContent = `${fmtInt(chars)} chars`;

  const total = num(v.total_repo_commits);
  const grounded = num(v.grounded_commit_count);
  const ratio = total > 0 ? clamp(grounded / total, 0, 1) : 0;
  $("fact-ratio-fill").style.transform = `scaleX(${ratio.toFixed(3)})`;
  $("fact-ratio-label").textContent = `Grounded commit ratio: ${Math.round(ratio * 100)}%`;

  // Client-side cross-check against the bundle itself, independent of the Python gate.
  const refs = state.chapters.flatMap((ch) => arr(ch.commit_refs));
  const unresolved = refs.filter((r) => !state.commits.some((c) => sameCommitRef(r, c)));
  const known = new Set(arr(repo.unique_files));
  const files = state.chapters.flatMap((ch) => arr(ch.cited_files));
  const unknownFiles = files.filter((p) => !known.has(p));
  const checks = [
    ...arr(v.checks),
    {
      name: "client: chapter commit refs resolve",
      passed: unresolved.length === 0,
      detail: unresolved.length ? `unresolved: ${unresolved.join(", ")}` : `${refs.length} refs resolve to repo.commits`,
    },
    {
      name: "client: cited files exist in repo",
      passed: unknownFiles.length === 0,
      detail: unknownFiles.length ? `unknown: ${unknownFiles.join(", ")}` : `${files.length} cited files exist in repo.unique_files`,
    },
  ];

  const list = $("fact-checks");
  list.replaceChildren();
  checks.forEach((c) => {
    const ok = c.passed === true;
    list.append(el("li", {}, [
      el("span", { class: "check-mark", text: ok ? "\u2713" : "\u2715", "aria-label": ok ? "passed" : "failed" }),
      el("span", { class: "check-name", text: c.name || "check" }),
      el("span", { class: "check-detail mono", text: c.detail || "" }),
    ]));
  });
  if (!checks.length) list.append(el("li", { class: "muted", text: "No checks recorded." }));

  renderIssues("fact-errors", arr(v.errors), "None");
  renderIssues("fact-warnings", arr(v.warnings), "None");
}

/* ---------- rendering: commit diffs ---------- */
function churnBar(ins, del, max) {
  const wrap = el("span", {
    class: "churn",
    role: "img",
    "aria-label": `${fmtInt(ins)} insertions, ${fmtInt(del)} deletions`,
  });
  const insBar = el("span", { class: "churn-ins" });
  insBar.style.width = `${clamp((ins / max) * 100, 0, 100)}%`;
  const delBar = el("span", { class: "churn-del" });
  delBar.style.width = `${clamp((del / max) * 100, 0, 100)}%`;
  wrap.append(insBar, delBar);
  return wrap;
}

function fileRow(f, max) {
  const ins = num(f.insertions);
  const del = num(f.deletions);
  return el("li", { class: "file-row" }, [
    el("span", { class: "mono file-path", text: f.path || "(unknown path)" }),
    f.binary ? el("span", { class: "small muted mono", text: "binary" }) : churnBar(ins, del, max),
    el("span", { class: "mono small", text: f.binary ? "\u2013" : `+${fmtInt(ins)} / -${fmtInt(del)}` }),
  ]);
}

function renderDiffs() {
  const list = $("diff-list");
  list.replaceChildren();
  const commits = state.commits;
  const maxChurn = commits.reduce((m, c) => Math.max(m, num(c.insertions) + num(c.deletions)), 1);
  $("diff-summary").textContent = `${commits.length} commits, oldest first \u00b7 bars scaled to the largest commit (${fmtInt(maxChurn)} lines)`;
  if (!commits.length) {
    list.append(el("li", { class: "muted", text: "No commits in this bundle." }));
    return;
  }
  commits.forEach((c) => {
    const ins = num(c.insertions);
    const del = num(c.deletions);
    const files = arr(c.files);
    const maxFile = files.reduce((m, f) => Math.max(m, num(f.insertions) + num(f.deletions)), 1);
    const chIdx = chapterIndexForCommit(c);
    const shortRef = c.short_hash || shortHash(c.hash);

    const detail = el("div", { class: "diff-detail", hidden: true }, [
      el("div", { class: "detail-head" }, [
        el("span", { class: "mono", text: `${fmtInt(c.files_changed ?? files.length)} files \u00b7 +${fmtInt(ins)} / -${fmtInt(del)}` }),
        chIdx >= 0
          ? el("button", {
            class: "btn btn-ghost btn-tiny mono",
            type: "button",
            text: `Play Ch ${pad2(chIdx + 1)} \u25b6`,
            onclick: () => playChapter(chIdx),
          })
          : el("span", { class: "small muted", text: "Not covered by narration" }),
      ]),
      el("ul", { class: "file-churn" }, files.map((f) => fileRow(f, maxFile))),
    ]);

    const row = el("button", {
      class: "diff-row",
      type: "button",
      "aria-expanded": "false",
      onclick: () => selectCommit(c.hash),
    }, [
      el("span", { class: "diff-top" }, [
        el("span", { class: "mono diff-hash", text: shortRef }),
        el("span", { class: "mono", text: String(c.date || "").slice(0, 10) }),
        el("span", { class: "mono diff-cover", text: chIdx >= 0 ? `Ch ${pad2(chIdx + 1)}` : "not in audio" }),
      ]),
      el("span", { class: "diff-subject", text: c.subject || "(no subject)" }),
      churnBar(ins, del, maxChurn),
    ]);

    list.append(el("li", { class: "diff-item", dataset: { hash: String(c.hash || "") } }, [row, detail]));
  });
}

function selectCommit(hash, { switchTab = false } = {}) {
  const commit = state.commits.find((c) => c.hash === hash);
  if (!commit) return;
  state.selectedCommit = hash;
  if (switchTab) selectTab("diffs");

  let row = null;
  document.querySelectorAll(".diff-item").forEach((li) => {
    const on = li.dataset.hash === hash;
    li.classList.toggle("is-selected", on);
    li.querySelector(".diff-row").setAttribute("aria-expanded", String(on));
    li.querySelector(".diff-detail").hidden = !on;
    if (on) row = li;
  });
  document.querySelectorAll(".pill[data-hash]").forEach((p) => {
    p.classList.toggle("is-selected", p.dataset.hash === hash);
  });

  const covering = chapterIndexForCommit(commit);
  document.querySelectorAll(".chapter").forEach((li) => {
    li.classList.toggle("is-linked", Number(li.dataset.index) === covering);
  });

  if (row) revealIn(row);
  if (covering >= 0) revealIn(document.getElementById(`chapter-${covering}`));
}

/* ---------- rendering: GMI receipt ---------- */
function copyText(value, btn) {
  const flash = (ok) => {
    const original = btn.dataset.label || btn.textContent;
    btn.dataset.label = original;
    btn.dataset.copied = ok ? "yes" : "no";
    btn.textContent = ok ? "Copied" : "Copy failed";
    setTimeout(() => {
      btn.textContent = original;
      delete btn.dataset.copied;
    }, 1400);
  };
  const fallback = () => {
    const ta = el("textarea", { readonly: true });
    ta.value = value;
    ta.style.position = "fixed";
    ta.style.opacity = "0";
    document.body.append(ta);
    ta.select();
    let ok = false;
    try { ok = document.execCommand("copy"); } catch { ok = false; }
    ta.remove();
    flash(ok);
  };
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(value).then(() => flash(true), fallback);
  } else {
    fallback();
  }
}

function copyableId(value) {
  const text = String(value || "");
  const btn = el("button", {
    class: "copy-id mono",
    type: "button",
    title: "Click to copy",
    "aria-label": `Copy ${text}`,
    text: text || "\u2013",
  });
  if (text) btn.addEventListener("click", () => copyText(text, btn));
  return btn;
}

function stageCard(s, audioInfo) {
  const isTts = /tts|speech/i.test(String(s.model_id || ""));
  const ok = String(s.status || "").toLowerCase() === "succeeded";
  const rows = [
    ["Model", el("span", { class: "mono", text: s.model_id || "\u2013" })],
    ["Status", el("span", { class: `badge ${ok ? "badge-pass" : "badge-neutral"}`, text: String(s.status || "unknown").toUpperCase() })],
    ["Latency", el("span", { class: "mono", text: fmtSec(s.elapsed_seconds) })],
  ];
  if (hasValue(s.prompt_tokens) || hasValue(s.completion_tokens)) {
    rows.push(["Tokens", el("span", { class: "mono", text: `${fmtInt(s.prompt_tokens)} in / ${fmtInt(s.completion_tokens)} out` })]);
  }
  if (hasValue(s.narration_chars)) {
    rows.push(["Input chars", el("span", { class: "mono", text: `${fmtInt(s.narration_chars)} chars` })]);
  }
  if (isTts) {
    rows.push(["Voice ID", el("span", { class: "mono", text: s.voice_id || audioInfo.voice_id || "\u2013" })]);
  }
  rows.push(["List cost", el("span", { class: "mono", text: `${fmtUsd(s.list_price_usd, 6)}  \u00b7  ${fmtInt(s.list_price_micro_usd)} \u00b5USD` })]);
  rows.push(["Request ID", copyableId(s.request_id)]);

  const dl = el("dl", { class: "kv" });
  rows.forEach(([k, v]) => dl.append(el("dt", { text: k }), el("dd", {}, [v])));

  return el("article", { class: "stage" }, [
    el("header", { class: "stage-head" }, [
      el("span", { class: "stage-step mono", text: `Stage ${s.step ?? "?"}` }),
      el("h3", { class: "stage-title", text: s.label || s.name || "Stage" }),
    ]),
    dl,
  ]);
}

function renderAudioSpecs(a) {
  const box = $("gmi-audio-specs");
  box.replaceChildren();
  box.append(el("h3", { class: "sub-head", text: "Audio output" }));
  const rows = [
    ["File", a.file || "devlog.mp3"],
    ["Size", hasValue(a.file_bytes) ? `${fmtInt(a.file_bytes)} bytes` : "\u2013"],
    ["Duration", hasValue(a.duration_seconds) ? `${Number(a.duration_seconds).toFixed(2)} s` : "\u2013"],
    ["Sample rate", hasValue(a.sample_rate_hz) ? `${fmtInt(a.sample_rate_hz)} Hz` : "\u2013"],
    ["Bitrate", hasValue(a.bitrate_kbps) ? `${fmtInt(a.bitrate_kbps)} kbps` : "\u2013"],
    ["Channels", a.channel_mode || "\u2013"],
    ["Frames", fmtInt(a.frame_count)],
    ["Voice ID", a.voice_id || "\u2013"],
    ["Waveform source", a.waveform_source || "\u2013"],
  ];
  const dl = el("dl", { class: "kv" });
  rows.forEach(([k, v]) => dl.append(el("dt", { text: k }), el("dd", { class: "mono", text: v })));
  if (a.sha256) dl.append(el("dt", { text: "SHA-256" }), el("dd", {}, [copyableId(a.sha256)]));
  box.append(dl);
}

function renderGmi(b) {
  const g = b.gmi_run || {};
  const audioInfo = b.audio || {};
  $("gmi-total-usd").textContent = fmtUsd(g.total_list_price_usd, 6);
  $("gmi-total-micro").textContent = `${fmtInt(g.total_list_price_micro_usd)} \u00b5USD`;
  $("gmi-total-elapsed").textContent = fmtSec(g.total_elapsed_seconds);
  $("gmi-pricing").textContent = `Pricing basis: ${g.pricing_basis || "not recorded"}`;
  const stages = arr(g.stages);
  const wrap = $("gmi-stages");
  wrap.replaceChildren();
  if (!stages.length) wrap.append(el("p", { class: "muted", text: "No GMI stages recorded in this bundle." }));
  stages.forEach((s) => wrap.append(stageCard(s, audioInfo)));
  renderAudioSpecs(audioInfo);
}

/* ---------- waveform canvas ---------- */
function layoutWaveform() {
  const canvas = $("wave-canvas");
  const rect = canvas.getBoundingClientRect();
  const dpr = window.devicePixelRatio || 1;
  const w = Math.max(1, Math.round(rect.width));
  const h = Math.max(1, Math.round(rect.height));
  if (w === state.layout.w && h === state.layout.h && dpr === state.layout.dpr) return false;
  state.layout = { w, h, dpr };
  canvas.width = Math.round(w * dpr);
  canvas.height = Math.round(h * dpr);
  return true;
}

/* Paints bars and chapter dividers in CSS-pixel coordinates on the given context. */
function paintWaveform(g, w, h, barColor, dividerColor, dur) {
  const peaks = state.peaks;
  const n = peaks.length;
  if (n) {
    const slot = w / n;
    const barW = Math.max(1, slot * 0.62);
    const mid = h / 2;
    g.fillStyle = barColor;
    for (let i = 0; i < n; i++) {
      const amp = Math.max(0.04, peaks[i]) * h * 0.44;
      g.fillRect(i * slot + (slot - barW) / 2, mid - amp, barW, amp * 2);
    }
  }
  g.fillStyle = dividerColor;
  if (dur > 0) {
    state.chapters.forEach((ch, i) => {
      if (i === 0) return;
      const x = clamp(num(ch.start_sec) / dur, 0, 1) * w;
      g.fillRect(Math.round(x), 0, 1, h);
    });
  }
}

/* Pre-render the idle and played layers once per resize; each frame only blits them. */
function buildCanvases() {
  const { w, h, dpr } = state.layout;
  if (!w || !h) return;
  const dur = duration();
  const make = (barColor, dividerColor) => {
    const c = document.createElement("canvas");
    c.width = Math.round(w * dpr);
    c.height = Math.round(h * dpr);
    const g = c.getContext("2d");
    g.scale(dpr, dpr);
    paintWaveform(g, w, h, barColor, dividerColor, dur);
    return c;
  };
  state.baseCanvas = make(COLORS.bar, COLORS.divider);
  state.playedCanvas = make(COLORS.accent, COLORS.ink);
}

function buildWaveLabels() {
  const host = $("wave-labels");
  host.replaceChildren();
  const dur = duration();
  if (!dur) return;
  state.chapters.forEach((ch, i) => {
    const label = el("span", { class: "wave-label mono", text: pad2(i + 1) });
    label.style.left = `${clamp(num(ch.start_sec) / dur, 0, 1) * 100}%`;
    host.append(label);
  });
}

function drawFrame() {
  const canvas = $("wave-canvas");
  const g = canvas.getContext("2d");
  const W = canvas.width;
  const H = canvas.height;
  g.setTransform(1, 0, 0, 1, 0, 0);
  g.clearRect(0, 0, W, H);
  if (!state.baseCanvas || !state.playedCanvas) return;
  g.drawImage(state.baseCanvas, 0, 0, W, H);

  const dur = duration();
  const frac = dur > 0 ? clamp(currentTime() / dur, 0, 1) : 0;
  const px = Math.round(frac * W);
  const dpr = state.layout.dpr;

  g.save();
  g.beginPath();
  g.rect(0, 0, px, H);
  g.clip();
  g.drawImage(state.playedCanvas, 0, 0, W, H);
  g.restore();

  if (state.vuLevel > 0.01) {
    g.globalAlpha = 0.15 + 0.5 * state.vuLevel;
    g.fillStyle = COLORS.accent;
    g.fillRect(px - 3 * dpr, 0, 6 * dpr, H);
    g.globalAlpha = 1;
  }
  g.fillStyle = COLORS.accent;
  g.fillRect(px - dpr, 0, 2 * dpr, H);
  g.beginPath();
  g.arc(px, 8 * dpr, (4 + 6 * state.vuLevel) * dpr, 0, Math.PI * 2);
  g.fill();
}

function seekFromPointer(e) {
  const rect = $("wave-canvas").getBoundingClientRect();
  if (!rect.width) return;
  seekTo(clamp((e.clientX - rect.left) / rect.width, 0, 1) * duration());
}

/* ---------- sync, playhead, VU ---------- */
function setActiveChapter(idx) {
  state.activeChapter = idx;
  document.querySelectorAll(".chapter").forEach((li) => {
    const on = Number(li.dataset.index) === idx;
    li.classList.toggle("is-active", on);
    if (on) li.setAttribute("aria-current", "true");
    else li.removeAttribute("aria-current");
  });
  const ch = state.chapters[idx];
  $("live-chapter-label").textContent = ch ? `Ch ${pad2(idx + 1)} \u00b7 ${ch.heading || "Untitled"}` : "Ready";
  if (ch && !audio.paused) revealIn(document.getElementById(`chapter-${idx}`));
}

function sync() {
  const t = currentTime();
  const dur = duration();
  $("time-current").textContent = fmtPrecise(t);
  $("time-total").textContent = fmtClock(dur);
  const canvas = $("wave-canvas");
  canvas.setAttribute("aria-valuemax", String(Math.round(dur)));
  canvas.setAttribute("aria-valuenow", String(Math.round(t)));
  const idx = chapterIndexAt(t);
  if (idx !== state.activeChapter) setActiveChapter(idx);
}

function updateVu() {
  $("vu-fill").style.transform = `scaleX(${clamp(state.vuLevel, 0, 1).toFixed(3)})`;
}

function readLevel() {
  if (state.analyser && state.analyserBuf) {
    state.analyser.getByteTimeDomainData(state.analyserBuf);
    let sum = 0;
    for (let i = 0; i < state.analyserBuf.length; i++) {
      const x = (state.analyserBuf[i] - 128) / 128;
      sum += x * x;
    }
    return clamp(Math.sqrt(sum / state.analyserBuf.length) * 3.5, 0, 1);
  }
  // Fallback when no AnalyserNode is attached: follow the waveform envelope at the playhead.
  const dur = duration();
  if (!dur || !state.peaks.length) return 0;
  const idx = Math.floor(clamp(audio.currentTime / dur, 0, 0.9999) * state.peaks.length);
  const shimmer = 0.85 + 0.15 * Math.sin(performance.now() / 90);
  return clamp(state.peaks[idx] * 0.7 * shimmer, 0, 1);
}

function refresh() {
  sync();
  drawFrame();
  updateVu();
}

function requestFrame() {
  if (!state.rafId) state.rafId = requestAnimationFrame(frame);
}

function frame() {
  state.rafId = 0;
  const playing = !audio.paused && !audio.ended;
  state.vuLevel = playing ? readLevel() : 0;
  refresh();
  if (playing) requestFrame();
}

/* ---------- transport ---------- */
function setPlayUi(on) {
  $("play-label").textContent = on ? "Pause" : "Play";
  $("btn-play").setAttribute("aria-pressed", String(on));
}

function setSpeed(index) {
  state.speedIndex = ((index % SPEEDS.length) + SPEEDS.length) % SPEEDS.length;
  audio.playbackRate = SPEEDS[state.speedIndex];
  const label = SPEED_LABELS[state.speedIndex];
  $("btn-speed").textContent = label;
  $("btn-speed").setAttribute("aria-label", `Playback speed ${label}, click to change`);
}

function seekTo(t) {
  const dur = duration();
  if (!dur) return;
  const target = clamp(num(t), 0, dur);
  if (audio.readyState >= 1) {
    try { audio.currentTime = target; } catch { /* ignore invalid seek */ }
    state.pendingSeek = null;
  } else {
    state.pendingSeek = target;
  }
  refresh();
}

/* Optional Web Audio graph. Built only after the AudioContext is confirmed running,
 * because routing the element through a suspended context would silence playback. */
async function ensureAudioGraph() {
  if (state.graphTried) {
    if (state.audioCtx && state.audioCtx.state === "suspended") state.audioCtx.resume().catch(() => {});
    return;
  }
  state.graphTried = true;
  const Ctx = window.AudioContext || window.webkitAudioContext;
  if (!Ctx) return;
  let ctx = null;
  try {
    ctx = new Ctx();
    await Promise.race([ctx.resume(), new Promise((resolve) => setTimeout(resolve, 800))]);
    if (ctx.state !== "running") {
      ctx.close().catch(() => {});
      return;
    }
    const source = ctx.createMediaElementSource(audio);
    const analyser = ctx.createAnalyser();
    analyser.fftSize = 256;
    source.connect(analyser);
    analyser.connect(ctx.destination);
    state.audioCtx = ctx;
    state.analyser = analyser;
    state.analyserBuf = new Uint8Array(analyser.fftSize);
  } catch {
    if (ctx && !state.audioCtx) ctx.close().catch(() => {});
  }
}

async function startPlayback() {
  if (state.audioError) {
    setStatus("No narration audio yet. Run devlog.py --live to render ../outputs/devlog.mp3.");
    return;
  }
  await ensureAudioGraph();
  try {
    await audio.play();
  } catch (err) {
    if (err && err.name !== "AbortError") setStatus(`Playback was blocked (${err.name}). Press Play again.`);
  }
}

async function togglePlay() {
  if (audio.paused) await startPlayback();
  else audio.pause();
}

function playChapter(i) {
  const ch = state.chapters[i];
  if (!ch) return;
  seekTo(num(ch.start_sec));
  void startPlayback();
}

function prevChapter() {
  const t = currentTime();
  const idx = Math.max(0, chapterIndexAt(t));
  const start = num(state.chapters[idx] && state.chapters[idx].start_sec);
  if (t - start > 2 || idx === 0) seekTo(start);
  else seekTo(num(state.chapters[idx - 1].start_sec));
}

function nextChapter() {
  const idx = chapterIndexAt(currentTime());
  const next = state.chapters[idx + 1];
  if (next) seekTo(num(next.start_sec));
}

function selectTab(name) {
  ["fact", "diffs", "gmi"].forEach((n) => {
    const on = n === name;
    const tab = $(`tab-${n}`);
    tab.setAttribute("aria-selected", String(on));
    tab.tabIndex = on ? 0 : -1;
    tab.classList.toggle("is-selected", on);
    $(`panel-${n}`).hidden = !on;
  });
}

function onKeyDown(e) {
  if (e.metaKey || e.ctrlKey || e.altKey) return;
  const target = e.target instanceof Element ? e.target : null;
  if (target && (target.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(target.tagName))) return;
  if (target && target.closest('[role="tablist"]') && (e.key === "ArrowLeft" || e.key === "ArrowRight")) return;
  switch (e.key) {
    case " ":
    case "Spacebar":
      e.preventDefault();
      if (!e.repeat) void togglePlay();
      break;
    case "ArrowLeft":
      e.preventDefault();
      seekTo(currentTime() - SKIP_SEC);
      break;
    case "ArrowRight":
      e.preventDefault();
      seekTo(currentTime() + SKIP_SEC);
      break;
    case "[":
      prevChapter();
      break;
    case "]":
      nextChapter();
      break;
    default:
      break;
  }
}

/* ---------- audiogram export ---------- */
function wrapLines(g, text, maxW, maxLines) {
  const words = String(text || "").split(/\s+/).filter(Boolean);
  const out = [];
  let line = "";
  words.forEach((word) => {
    const test = line ? `${line} ${word}` : word;
    if (!line || g.measureText(test).width <= maxW) line = test;
    else {
      out.push(line);
      line = word;
    }
  });
  if (line) out.push(line);
  if (out.length > maxLines) {
    const kept = out.slice(0, maxLines);
    kept[maxLines - 1] = `${kept[maxLines - 1].replace(/\s*\S*$/, "")}\u2026`;
    return kept;
  }
  return out;
}

function exportPng() {
  const W = 1600;
  const H = 900;
  const b = state.bundle || DEMO_BUNDLE;
  const repo = b.repo || {};
  const script = b.script || {};
  const v = b.verification || {};
  const gmi = b.gmi_run || {};
  const c = document.createElement("canvas");
  c.width = W;
  c.height = H;
  const g = c.getContext("2d");

  g.fillStyle = COLORS.paper;
  g.fillRect(0, 0, W, H);
  g.fillStyle = COLORS.panel;
  g.fillRect(72, 72, W - 144, H - 144);
  g.strokeStyle = COLORS.rule;
  g.lineWidth = 2;
  g.strokeRect(72, 72, W - 144, H - 144);

  g.fillStyle = COLORS.accent;
  g.fillRect(120, 116, 16, 16);
  g.fillStyle = COLORS.stone;
  g.font = `600 22px ${MONO}`;
  g.fillText(`SYNCED-COMMIT DEVLOG  \u00b7  ${state.live ? "LIVE GMI RUN" : "DEMO PREVIEW"}`, 152, 132);

  g.fillStyle = COLORS.ink;
  g.font = `700 64px ${SANS}`;
  const titleLines = wrapLines(g, script.title || repo.name || "Devlog", 1360, 2);
  titleLines.forEach((ln, i) => g.fillText(ln, 120, 232 + i * 74));
  const afterTitle = 232 + Math.max(0, titleLines.length - 1) * 74;

  g.fillStyle = COLORS.stone;
  g.font = `400 26px ${SANS}`;
  const hookLines = wrapLines(g, script.hook || "", 1360, 2);
  hookLines.forEach((ln, i) => g.fillText(ln, 120, afterTitle + 60 + i * 38));

  const wx = 120;
  const wy = 440;
  const ww = 1360;
  const wh = 220;
  g.save();
  g.translate(wx, wy);
  g.fillStyle = "#FFFFFF";
  g.fillRect(0, 0, ww, wh);
  g.strokeStyle = COLORS.rule;
  g.lineWidth = 1;
  g.strokeRect(0.5, 0.5, ww - 1, wh - 1);
  paintWaveform(g, ww, wh, COLORS.bar, COLORS.divider, duration());
  g.restore();

  const stats = [
    ["Commits", fmtInt(repo.commit_count)],
    ["Files touched", fmtInt(repo.total_files_touched)],
    ["Duration", fmtClock(duration())],
    ["List cost", fmtUsd(gmi.total_list_price_usd, 4)],
    ["Verification", v.passed === true ? "PASSED" : "FAILED"],
  ];
  const colW = ww / stats.length;
  stats.forEach(([label, value], i) => {
    const x = wx + i * colW;
    g.fillStyle = COLORS.stone;
    g.font = `500 16px ${MONO}`;
    g.fillText(label.toUpperCase(), x, 712);
    g.fillStyle = COLORS.ink;
    g.font = `700 36px ${MONO}`;
    g.fillText(value, x, 758);
  });

  g.strokeStyle = COLORS.rule;
  g.beginPath();
  g.moveTo(wx, 800.5);
  g.lineTo(wx + ww, 800.5);
  g.stroke();
  g.fillStyle = COLORS.stone;
  g.font = `400 18px ${MONO}`;
  g.textAlign = "left";
  g.fillText(`${repo.name || "repo"} @ ${repo.branch || "?"}  \u00b7  ${repo.date_start || "?"} \u2192 ${repo.date_end || "?"}`, wx, 840);
  g.textAlign = "right";
  g.fillText("GMI-hosted models only, not the whole market", wx + ww, 840);
  g.textAlign = "left";

  c.toBlob((blob) => {
    if (!blob) {
      setStatus("Export failed: the canvas could not encode a PNG.");
      return;
    }
    const url = URL.createObjectURL(blob);
    const a = el("a", { href: url, download: "devlog-audiogram.png" });
    document.body.append(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 4000);
    setStatus("Exported devlog-audiogram.png (1600 x 900).");
  }, "image/png");
}

/* ---------- wiring ---------- */
function wireEvents() {
  $("btn-play").addEventListener("click", () => { void togglePlay(); });
  $("btn-back").addEventListener("click", () => seekTo(currentTime() - SKIP_SEC));
  $("btn-fwd").addEventListener("click", () => seekTo(currentTime() + SKIP_SEC));
  $("btn-prev-ch").addEventListener("click", prevChapter);
  $("btn-next-ch").addEventListener("click", nextChapter);
  $("btn-speed").addEventListener("click", () => setSpeed(state.speedIndex + 1));
  $("btn-export").addEventListener("click", exportPng);

  const tabs = ["fact", "diffs", "gmi"].map((n) => $(`tab-${n}`));
  tabs.forEach((tab, i) => {
    tab.addEventListener("click", () => selectTab(tab.id.slice(4)));
    tab.addEventListener("keydown", (e) => {
      if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
      e.preventDefault();
      const next = tabs[(i + (e.key === "ArrowRight" ? 1 : tabs.length - 1)) % tabs.length];
      selectTab(next.id.slice(4));
      next.focus();
    });
  });

  const canvas = $("wave-canvas");
  canvas.addEventListener("pointerdown", (e) => {
    state.dragging = true;
    canvas.setPointerCapture(e.pointerId);
    seekFromPointer(e);
  });
  canvas.addEventListener("pointermove", (e) => {
    if (state.dragging) seekFromPointer(e);
  });
  const endDrag = (e) => {
    state.dragging = false;
    if (canvas.hasPointerCapture(e.pointerId)) canvas.releasePointerCapture(e.pointerId);
  };
  canvas.addEventListener("pointerup", endDrag);
  canvas.addEventListener("pointercancel", endDrag);

  audio.addEventListener("loadedmetadata", () => {
    state.audioError = false;
    if (state.pendingSeek !== null) {
      try { audio.currentTime = clamp(state.pendingSeek, 0, duration()); } catch { /* ignore */ }
      state.pendingSeek = null;
    }
    buildWaveLabels();
    buildCanvases();
    refresh();
  });
  audio.addEventListener("error", () => {
    state.audioError = true;
    setPlayUi(false);
    setStatus("Could not load ../outputs/devlog.mp3. Run devlog.py --live to render the narration.");
    refresh();
  });
  audio.addEventListener("play", () => {
    setPlayUi(true);
    requestFrame();
  });
  audio.addEventListener("pause", () => {
    setPlayUi(false);
    state.vuLevel = 0;
    refresh();
  });
  audio.addEventListener("ended", () => {
    setPlayUi(false);
    state.vuLevel = 0;
    refresh();
  });
  audio.addEventListener("seeked", refresh);
  audio.addEventListener("timeupdate", sync);

  document.addEventListener("keydown", onKeyDown);
  document.addEventListener("keyup", (e) => {
    // Stop Space from also firing a click on a focused button (keydown already toggled playback).
    if (e.key === " " && e.target instanceof Element && e.target.tagName === "BUTTON") e.preventDefault();
  });

  if ("ResizeObserver" in window) {
    new ResizeObserver(() => {
      if (layoutWaveform()) {
        buildCanvases();
        buildWaveLabels();
      }
      refresh();
    }).observe($("wave-wrap"));
  } else {
    window.addEventListener("resize", () => {
      if (layoutWaveform()) buildCanvases();
      refresh();
    });
  }
}

/* ---------- boot ---------- */
async function init() {
  const loaded = await loadBundle();
  const b = loaded.bundle;
  state.live = loaded.live;
  state.chapters = arr(b.script && b.script.chapters)
    .slice()
    .sort((x, y) => num(x.start_sec) - num(y.start_sec));
  state.commits = arr(b.repo && b.repo.commits)
    .slice()
    .sort((x, y) => String(x.date || "").localeCompare(String(y.date || "")));
  state.peaks = normalizePeaks(b.audio && b.audio.waveform_peaks);
  const lastEnd = state.chapters.length ? num(state.chapters[state.chapters.length - 1].end_sec) : 0;
  state.duration = num(b.audio && b.audio.duration_seconds) || lastEnd;

  renderMasthead(b);
  renderChapters();
  renderFact(b);
  renderDiffs();
  renderGmi(b);
  if (loaded.error) showError(loaded.error);

  audio.src = AUDIO_URL;
  wireEvents();
  layoutWaveform();
  buildCanvases();
  buildWaveLabels();
  setSpeed(state.speedIndex);
  refresh();
  setStatus(state.live
    ? "Live GMI run loaded. Press Space to play."
    : "Demo fixture loaded. Narration audio appears after devlog.py --live.");

  window.__STUDIO_READY = true;
  document.body.dataset.studioReady = "true";
}

init().catch((err) => {
  showError(`Studio failed to start: ${err && err.message ? err.message : err}`);
  setStatus("");
});
