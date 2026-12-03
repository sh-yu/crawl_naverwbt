const byId = (id) => document.getElementById(id);
const prefs = { selection: new Set(), source: "", sort: "DESC", loading: false, saving: false, limit: 50 };
const categories = { webtoon: "정식 웹툰", bestChallenge: "베스트도전", challenge: "도전만화" };
const example = "https://comic.naver.com/webtoon/list?titleId=651673";

function setError(id, message = "") {
  const target = byId(id);
  target.textContent = message;
  target.hidden = !message;
}

async function getJSON(url) {
  const response = await fetch(url);
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || "데이터를 읽지 못했습니다.");
  return data;
}

function currentMode() {
  return byId("export-form").elements.mode.value;
}

function availableOnPage() {
  return prefs.data?.episodes.filter((episode) => !episode.locked) ?? [];
}

function updateControls() {
  const selected = [...prefs.selection].sort((a, b) => a - b);
  const shortList = selected.slice(0, 5).map((number) => `#${number}`).join(", ");
  byId("selected-count").textContent = selected.length
    ? `${selected.length}개 선택 · ${shortList}${selected.length > 5 ? " 외" : ""}`
    : "선택한 회차 없음";
  byId("clear").disabled = !selected.length || prefs.saving;
  const isRange = currentMode() === "range";
  byId("selection").hidden = isRange;
  byId("range").hidden = !isRange;
  byId("first").disabled = !isRange;
  byId("last").disabled = !isRange;
  byId("first").required = isRange;
  byId("last").required = isRange;
  const selectionReady = isRange
    ? byId("first").value && byId("last").value
    : selected.length;
  byId("save").disabled = !prefs.data || !selectionReady || prefs.saving || prefs.loading;
  byId("save").firstChild.textContent = prefs.saving ? "저장 중 " : isRange ? "범위 저장 " : "선택 회차 저장 ";
  byId("lookup-button").disabled = prefs.loading || prefs.saving;
  byId("example").disabled = prefs.loading || prefs.saving;
  byId("export-options").disabled = prefs.saving;
  for (const input of byId("export-form").elements.format) input.disabled = prefs.saving;
  byId("library").setAttribute("aria-busy", String(prefs.loading));
  if (!prefs.data) return;

  const disabled = prefs.loading || prefs.saving;
  byId("sort").disabled = disabled;
  byId("previous").disabled = disabled || prefs.data.page <= 1;
  byId("next").disabled = disabled || prefs.data.page >= prefs.data.pages;
  const page = availableOnPage();
  const onPage = page.filter((episode) => prefs.selection.has(episode.no)).length;
  byId("page-select").disabled = disabled || !page.length;
  byId("page-select").checked = Boolean(page.length && onPage === page.length);
  byId("page-select").indeterminate = onPage > 0 && onPage < page.length;
  for (const checkbox of byId("episodes").querySelectorAll("input")) {
    checkbox.checked = prefs.selection.has(Number(checkbox.value));
    checkbox.disabled = disabled || checkbox.dataset.locked === "true";
  }
}

function renderLibrary(data) {
  byId("empty").hidden = true;
  byId("library-content").hidden = false;
  byId("total").hidden = false;
  byId("total").textContent = `총 ${data.total.toLocaleString("ko-KR")}개`;
  byId("category").textContent = categories[data.title.category];
  byId("title-name").textContent = data.title.name;
  byId("authors").textContent = data.title.authors.join(" · ");
  byId("synopsis").textContent = data.title.synopsis;
  byId("original").href = data.title.url;
  const cover = byId("cover");
  cover.hidden = !data.title.thumbnail;
  if (data.title.thumbnail) cover.src = data.title.thumbnail;
  else cover.removeAttribute("src");
  byId("sort").value = prefs.sort;
  byId("page-number").textContent = `${data.page} / ${data.pages}`;
  const rows = byId("episodes");
  rows.replaceChildren();
  for (const episode of data.episodes) {
    const row = document.createElement("li");
    const label = document.createElement("label");
    const checkbox = document.createElement("input");
    checkbox.type = "checkbox";
    checkbox.value = episode.no;
    checkbox.dataset.locked = episode.locked;
    checkbox.addEventListener("change", () => {
      setError("export-error");
      if (!checkbox.checked) prefs.selection.delete(episode.no);
      else if (prefs.selection.size < prefs.limit) prefs.selection.add(episode.no);
      else setError("export-error", `한 번에 최대 ${prefs.limit}개 회차를 선택할 수 있습니다.`);
      updateControls();
    });
    const frame = document.createElement("span");
    frame.className = "episode-thumb";
    if (episode.thumbnail) {
      const image = document.createElement("img");
      image.alt = "";
      image.loading = "lazy";
      image.src = episode.thumbnail;
      image.addEventListener("error", () => image.remove());
      frame.append(image);
    }
    const text = document.createElement("span");
    const name = document.createElement("strong");
    const meta = document.createElement("small");
    name.textContent = episode.name;
    meta.textContent = [`#${episode.no}`, episode.date].filter(Boolean).join(" · ");
    text.append(name, meta);
    label.append(checkbox, frame, text);
    row.append(label);
    if (episode.locked) {
      const status = document.createElement("span");
      status.className = "locked";
      status.textContent = "접근 제한";
      row.append(status);
    }
    const original = document.createElement("a");
    original.className = "episode-link";
    original.href = episode.url;
    original.target = "_blank";
    original.rel = "noopener noreferrer";
    original.setAttribute("aria-label", `${episode.name} 네이버에서 열기`);
    original.textContent = "↗";
    row.append(original);
    rows.append(row);
  }
  if (!data.episodes.length) {
    const item = document.createElement("li");
    item.className = "no-episodes";
    item.textContent = "이 페이지에 표시할 회차가 없습니다.";
    rows.append(item);
  }
}

async function openTitle(source, page = 1, sort = "DESC", newTitle = false) {
  if (prefs.loading || prefs.saving) return;
  prefs.loading = true;
  setError("lookup-error");
  setError("page-error");
  if (!prefs.data) {
    byId("empty-title").textContent = "작품을 불러오는 중";
    byId("empty-description").textContent = "네이버에서 작품 정보와 회차를 확인하고 있습니다.";
  }
  updateControls();
  try {
    const query = new URLSearchParams({ source, page, sort });
    const data = await getJSON(`/api/episodes?${query}`);
    if (newTitle) {
      setError("export-error");
      prefs.selection.clear();
      byId("first").value = "";
      byId("last").value = "";
      byId("export-form").elements.mode.value = "selection";
      const number = data.requestedEpisode;
      if (number && !data.episodes.some((episode) => episode.no === number && episode.locked)) {
        prefs.selection.add(number);
      }
    }
    for (const episode of data.episodes) {
      if (episode.locked) prefs.selection.delete(episode.no);
    }
    prefs.source = String(data.title.id);
    prefs.sort = sort;
    prefs.data = data;
    renderLibrary(data);
    if (newTitle) byId("title-name").focus({ preventScroll: true });
  } catch (error) {
    setError(newTitle ? "lookup-error" : "page-error", error.message || "작품을 불러오지 못했습니다.");
    byId("sort").value = prefs.sort;
    if (!prefs.data) {
      byId("empty-title").textContent = "작품을 먼저 열어 주세요";
      byId("empty-description").textContent = "작품을 조회하면 이곳에 회차 목록이 표시됩니다.";
    }
  } finally {
    prefs.loading = false;
    updateControls();
  }
}

function showResult(event) {
  const item = document.createElement("li");
  item.className = event.type;
  const name = document.createElement("strong");
  const detail = document.createElement("small");
  const state = { saved: "저장 완료", exists: "이미 저장됨", failed: "저장 실패" };
  name.textContent = `#${event.number} · ${state[event.type]}`;
  detail.textContent = event.path || event.message;
  item.append(name, detail);
  byId("results").append(item);
}

async function exportEpisodes(event) {
  event.preventDefault();
  if (prefs.saving || !prefs.data) return;
  setError("export-error");
  const payload = { titleId: prefs.data.title.id, format: event.target.elements.format.value };
  if (currentMode() === "range") {
    const first = byId("first").valueAsNumber;
    const last = byId("last").valueAsNumber;
    if (!Number.isInteger(first) || !Number.isInteger(last) || last < first || last - first >= prefs.limit) {
      setError("export-error", `범위는 시작 번호부터 최대 ${prefs.limit}개까지 지정할 수 있습니다.`);
      return;
    }
    payload.range = { first, last };
  } else {
    payload.episodes = [...prefs.selection];
    if (!payload.episodes.length) return;
  }
  prefs.saving = true;
  updateControls();
  const summary = { saved: 0, exists: 0, failed: 0 };
  const progress = byId("progress");
  const status = byId("progress-text");
  byId("results").replaceChildren();
  progress.hidden = false;
  progress.value = 0;
  status.textContent = "저장 요청을 확인하고 있습니다.";
  let done = false;
  try {
    const response = await fetch("/api/export", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    if (!response.ok) throw new Error((await response.json()).error);
    const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
    let pending = "";
    while (true) {
      const result = await reader.read();
      if (result.done) break;
      pending += result.value;
      const lines = pending.split("\n");
      pending = lines.pop();
      for (const line of lines) {
        const data = JSON.parse(line);
        if (data.type === "done") {
          done = true;
        } else if (data.type === "start") {
          status.textContent = `#${data.number} 불러오는 중 · ${data.index}/${data.total}회`;
          progress.value = (data.index - 1) / data.total;
        } else if (data.type === "progress") {
          progress.value = (data.index - 1 + 0.95 * data.panels / data.panelTotal) / data.total;
        } else if (Object.hasOwn(summary, data.type)) {
          summary[data.type]++;
          showResult(data);
          progress.value = data.index / data.total;
        }
      }
    }
    if (!done) throw new Error("저장 연결이 끊겼습니다. 목록에 표시된 회차까지 확인해 주세요.");
    status.textContent = `저장 ${summary.saved} · 기존 ${summary.exists} · 실패 ${summary.failed}`;
  } catch (error) {
    status.textContent = "저장이 중단되었습니다.";
    setError("export-error", error.message || "저장 중 연결이 끊겼습니다.");
  } finally {
    prefs.saving = false;
    updateControls();
  }
}

byId("lookup").addEventListener("submit", (event) => {
  event.preventDefault();
  const source = byId("source").value.trim();
  const sort = /[?&]no=/.test(source) ? "ASC" : "DESC";
  openTitle(source, 1, sort, true);
});
byId("example").addEventListener("click", () => {
  byId("source").value = example;
  openTitle(example, 1, "ASC", true);
});
byId("cover").addEventListener("error", () => { byId("cover").hidden = true; });
byId("previous").addEventListener("click", () => openTitle(prefs.source, prefs.data.page - 1, prefs.sort));
byId("next").addEventListener("click", () => openTitle(prefs.source, prefs.data.page + 1, prefs.sort));
byId("sort").addEventListener("change", (event) => openTitle(prefs.source, 1, event.target.value));
byId("page-select").addEventListener("change", (event) => {
  setError("export-error");
  const page = availableOnPage().map((episode) => episode.no);
  if (!event.target.checked) page.forEach((number) => prefs.selection.delete(number));
  else if (new Set([...prefs.selection, ...page]).size <= prefs.limit) {
    page.forEach((number) => prefs.selection.add(number));
  } else setError("export-error", `한 번에 최대 ${prefs.limit}개 회차를 선택할 수 있습니다.`);
  updateControls();
});
byId("clear").addEventListener("click", () => {
  prefs.selection.clear();
  setError("export-error");
  updateControls();
});
byId("export-form").addEventListener("input", () => {
  setError("export-error");
  updateControls();
});
byId("export-form").addEventListener("submit", exportEpisodes);
getJSON("/api/settings").then((settings) => {
  byId("output").textContent = settings.output;
  byId("version").textContent = `v${settings.version}`;
  byId("version").hidden = false;
  prefs.limit = settings.limit;
}).catch(() => setError("lookup-error", "로컬 작업실 연결을 확인해 주세요."));
