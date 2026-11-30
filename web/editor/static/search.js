"use strict";

// Full-text search UI across all saved editor documents.
// Talks to /api/search and links directly into /doc/<id>?sentence=<sid>&q=<q>.

const FIELD_LABELS = {
  source: "текст",
  morphemes: "морфемы",
  glosses: "глоссы",
  lemmas: "леммы",
  translation: "перевод",
  notes: "примечания",
};

const PAGE_SIZE = 50;

const formEl = document.getElementById("search-form");
const qEl = document.getElementById("search-q");
const fieldEl = document.getElementById("search-field");
const docEl = document.getElementById("search-doc");
const foldEl = document.getElementById("search-fold");
const summaryEl = document.getElementById("search-summary");
const docChipsEl = document.getElementById("search-doc-chips");
const resultsEl = document.getElementById("search-results");
const moreWrapEl = document.getElementById("search-more-wrap");
const moreBtnEl = document.getElementById("search-more");

let activeRequest = 0;
let currentOffset = 0;
let currentTotal = 0;
let lastState = null;

function plural(n, one, few, many) {
  const m10 = n % 10;
  const m100 = n % 100;
  if (m10 === 1 && m100 !== 11) return one;
  if (m10 >= 2 && m10 <= 4 && (m100 < 12 || m100 > 14)) return few;
  return many;
}

function appendHighlighted(parent, text, spans) {
  if (!text) return;
  if (!spans || !spans.length) {
    parent.append(document.createTextNode(text));
    return;
  }
  let pos = 0;
  for (const [start, end] of spans) {
    if (start > pos) parent.append(document.createTextNode(text.slice(pos, start)));
    const mark = document.createElement("mark");
    mark.textContent = text.slice(start, end);
    parent.append(mark);
    pos = end;
  }
  if (pos < text.length) parent.append(document.createTextNode(text.slice(pos)));
}

function readStateFromControls() {
  return {
    q: qEl.value.trim(),
    field: fieldEl.value || "all",
    doc: docEl.value || "",
    fold: foldEl.checked,
  };
}

function syncUrl(state) {
  const params = new URLSearchParams();
  if (state.q) params.set("q", state.q);
  if (state.field && state.field !== "all") params.set("field", state.field);
  if (state.doc) params.set("doc", state.doc);
  if (!state.fold) params.set("fold", "0");
  const qs = params.toString();
  const next = qs ? `${window.location.pathname}?${qs}` : window.location.pathname;
  window.history.replaceState(null, "", next);
}

function buildDocLink(hit, state) {
  const params = new URLSearchParams();
  if (hit.sentence_id) params.set("sentence", hit.sentence_id);
  if (state.q) params.set("q", state.q);
  if (!state.fold) params.set("fold", "0");
  return `/doc/${hit.document_id}?${params.toString()}`;
}

function renderHitCard(hit, state) {
  const card = document.createElement("article");
  card.className = "search-hit";

  const head = document.createElement("div");
  head.className = "search-hit-head";

  const link = document.createElement("a");
  link.className = "search-hit-title";
  link.href = buildDocLink(hit, state);
  link.textContent = hit.title || "(без названия)";
  head.append(link);

  const loc = document.createElement("span");
  loc.className = "search-hit-loc muted";
  loc.textContent = `Блок ${hit.block}` + (hit.segnum ? ` · ${hit.segnum}` : "");
  head.append(loc);

  const badges = document.createElement("span");
  badges.className = "search-hit-badges";
  (hit.matched_fields || []).forEach((name) => {
    const badge = document.createElement("span");
    badge.className = "search-badge";
    badge.textContent = FIELD_LABELS[name] || name;
    badges.append(badge);
  });
  head.append(badges);

  const open = document.createElement("a");
  open.className = "search-hit-open";
  open.href = buildDocLink(hit, state);
  open.textContent = "Открыть →";
  head.append(open);

  card.append(head);

  const hl = hit.highlights || {};

  if (hit.source) {
    const src = document.createElement("p");
    src.className = "search-hit-source";
    appendHighlighted(src, hit.source, hl.source);
    card.append(src);
  }

  if (hit.translation) {
    const tr = document.createElement("p");
    tr.className = "search-hit-translation";
    appendHighlighted(tr, hit.translation, hl.translation);
    card.append(tr);
  }

  const showIgt =
    hl.morphemes || hl.glosses || hl.lemmas ||
    state.field === "morphemes" || state.field === "glosses" || state.field === "lemmas" ||
    hit.morphemes || hit.glosses;
  if (showIgt && (hit.morphemes || hit.glosses)) {
    const igt = document.createElement("div");
    igt.className = "search-hit-igt";
    if (hit.morphemes) {
      const mLine = document.createElement("div");
      mLine.className = "search-hit-morph";
      appendHighlighted(mLine, hit.morphemes, hl.morphemes);
      igt.append(mLine);
    }
    if (hit.glosses) {
      const gLine = document.createElement("div");
      gLine.className = "search-hit-gloss";
      appendHighlighted(gLine, hit.glosses, hl.glosses);
      igt.append(gLine);
    }
    if (hl.lemmas && hit.lemmas) {
      const lLine = document.createElement("div");
      lLine.className = "search-hit-lemmas";
      const lbl = document.createElement("span");
      lbl.className = "muted";
      lbl.textContent = "леммы: ";
      lLine.append(lbl);
      appendHighlighted(lLine, hit.lemmas, hl.lemmas);
      igt.append(lLine);
    }
    card.append(igt);
  }

  if (hit.notes && (hl.notes || state.field === "notes")) {
    const notes = document.createElement("div");
    notes.className = "search-hit-notes";
    const lbl = document.createElement("span");
    lbl.className = "muted";
    lbl.textContent = "Примечания: ";
    notes.append(lbl);
    appendHighlighted(notes, hit.notes, hl.notes);
    card.append(notes);
  }

  return card;
}

function renderDocChips(data, state) {
  docChipsEl.innerHTML = "";
  const docs = data.documents || [];
  if (!state.q || (!state.doc && docs.length <= 1)) {
    docChipsEl.hidden = true;
    return;
  }
  docChipsEl.hidden = false;

  if (state.doc) {
    const reset = document.createElement("button");
    reset.type = "button";
    reset.className = "search-doc-chip active";
    reset.textContent = "← Показать во всех текстах";
    reset.addEventListener("click", () => {
      docEl.value = "";
      runSearch(false);
    });
    docChipsEl.append(reset);
    return;
  }

  docs.slice(0, 14).forEach((d) => {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "search-doc-chip";
    btn.textContent = `${d.title} (${d.hits})`;
    btn.title = `Фильтровать по тексту «${d.title}»`;
    btn.addEventListener("click", () => {
      docEl.value = d.document_id;
      runSearch(false);
    });
    docChipsEl.append(btn);
  });
}

async function runSearch(append = false) {
  const state = readStateFromControls();
  if (!append) {
    currentOffset = 0;
    syncUrl(state);
  }
  lastState = state;

  if (!state.q) {
    activeRequest += 1;
    summaryEl.textContent = "Введите слово, часть слова, глоссу или фразу для поиска по корпусу.";
    docChipsEl.hidden = true;
    resultsEl.innerHTML = "";
    moreWrapEl.hidden = true;
    return;
  }

  const reqId = ++activeRequest;
  if (!append) {
    summaryEl.textContent = "Ищу…";
    moreWrapEl.hidden = true;
  } else {
    moreBtnEl.disabled = true;
    moreBtnEl.textContent = "Загрузка…";
  }

  const params = new URLSearchParams({
    q: state.q,
    field: state.field,
    fold: state.fold ? "true" : "false",
    limit: String(PAGE_SIZE),
    offset: String(currentOffset),
  });
  if (state.doc) params.set("doc", state.doc);

  let data;
  try {
    const res = await fetch(`/api/search?${params.toString()}`);
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    data = await res.json();
  } catch (err) {
    if (reqId !== activeRequest) return;
    summaryEl.textContent = `Ошибка поиска: ${err.message}`;
    moreBtnEl.disabled = false;
    moreBtnEl.textContent = "Показать ещё";
    return;
  }
  if (reqId !== activeRequest) return;

  currentTotal = data.total || 0;
  if (!append) {
    resultsEl.innerHTML = "";
    renderDocChips(data, state);
  }

  const hits = data.hits || [];
  const frag = document.createDocumentFragment();
  hits.forEach((hit) => frag.append(renderHitCard(hit, state)));
  resultsEl.append(frag);

  currentOffset += hits.length;

  if (currentTotal === 0) {
    summaryEl.textContent = `По запросу «${state.q}» ничего не найдено.`;
  } else {
    const blockWord = plural(currentTotal, "блок", "блока", "блоков");
    const docCount = data.documents_matched || 0;
    const docWord = plural(docCount, "тексте", "текстах", "текстах");
    summaryEl.textContent = `Найдено: ${currentTotal} ${blockWord} в ${docCount} ${docWord}.`;
  }

  const remaining = Math.max(0, currentTotal - currentOffset);
  if (remaining > 0) {
    moreWrapEl.hidden = false;
    moreBtnEl.disabled = false;
    moreBtnEl.textContent = `Показать ещё (осталось ${remaining})`;
  } else {
    moreWrapEl.hidden = true;
  }
}

let debounceTimer = null;
function scheduleSearch() {
  clearTimeout(debounceTimer);
  debounceTimer = setTimeout(() => runSearch(false), 220);
}

formEl.addEventListener("submit", (e) => {
  e.preventDefault();
  clearTimeout(debounceTimer);
  runSearch(false);
});
qEl.addEventListener("input", scheduleSearch);
fieldEl.addEventListener("change", () => runSearch(false));
docEl.addEventListener("change", () => runSearch(false));
foldEl.addEventListener("change", () => runSearch(false));
moreBtnEl.addEventListener("click", () => runSearch(true));

// Hydrate from URL query parameters on initial load.
(function boot() {
  const params = new URLSearchParams(window.location.search);
  const q = params.get("q") || "";
  const field = params.get("field") || "all";
  const doc = params.get("doc") || "";
  const fold = params.get("fold");

  if (q) qEl.value = q;
  if ([...fieldEl.options].some((o) => o.value === field)) fieldEl.value = field;
  if (doc && [...docEl.options].some((o) => o.value === doc)) docEl.value = doc;
  if (fold === "0" || fold === "false") foldEl.checked = false;

  runSearch(false);
})();
