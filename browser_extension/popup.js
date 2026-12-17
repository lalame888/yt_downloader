const SYNC_BASE = "http://127.0.0.1:47891";
const EXT_VERSION = (chrome.runtime.getManifest && chrome.runtime.getManifest().version) || "";

const SITE_CONFIG = {
  twitcasting: {
    label: "TwitCasting",
    domains: ["twitcasting.tv"],
    urls: [
      "https://twitcasting.tv/",
      "http://twitcasting.tv/",
      "https://ssl.twitcasting.tv/",
    ],
  },
  youtube: {
    label: "YouTube",
    domains: ["youtube.com", "google.com", "youtu.be"],
    urls: [
      "https://www.youtube.com/",
      "https://accounts.google.com/",
    ],
  },
  x: {
    label: "X",
    domains: ["x.com", "twitter.com"],
    urls: [
      "https://x.com/",
      "https://twitter.com/",
      "https://api.x.com/",
    ],
  },
};

const verEl = document.getElementById("ver");
const connEl = document.getElementById("conn");
const msgEl = document.getElementById("msg");
const btnCurrent = document.getElementById("btnCurrent");
const btnTc = document.getElementById("btnTc");
const btnYt = document.getElementById("btnYt");
const btnX = document.getElementById("btnX");

if (verEl && EXT_VERSION) {
  verEl.textContent = `v${EXT_VERSION}`;
}

let currentTab = null;
let currentSite = null;

function showMsg(text, isOk) {
  msgEl.textContent = text;
  msgEl.className = isOk ? "ok" : "err";
}

function detectSiteFromUrl(url) {
  if (!url) return null;
  try {
    const host = new URL(url).hostname.toLowerCase();
    if (host === "twitcasting.tv" || host.endsWith(".twitcasting.tv")) {
      return "twitcasting";
    }
    if (
      host === "x.com" ||
      host.endsWith(".x.com") ||
      host === "twitter.com" ||
      host.endsWith(".twitter.com")
    ) {
      return "x";
    }
    if (
      host === "youtube.com" ||
      host.endsWith(".youtube.com") ||
      host === "youtu.be" ||
      host.endsWith(".youtu.be")
    ) {
      return "youtube";
    }
  } catch (_) {}
  return null;
}

async function checkServer() {
  try {
    const res = await fetch(`${SYNC_BASE}/ping`, { method: "GET" });
    if (!res.ok) throw new Error("status " + res.status);
    const data = await res.json();
    if (data && data.ok) {
      if (data.ext_version && EXT_VERSION && data.ext_version !== EXT_VERSION) {
        connEl.textContent = `已連線（擴充 v${EXT_VERSION}，新版 v${data.ext_version} 可更新）`;
      } else {
        connEl.textContent = "已連線到本機下載工具";
      }
      connEl.className = "pill ok";
      return true;
    }
  } catch (_) {}
  connEl.textContent = "尚未連線：請先打開「管理登入憑證」";
  connEl.className = "pill off";
  return false;
}

async function safeGetAll(query) {
  try {
    return (await chrome.cookies.getAll(query)) || [];
  } catch (_) {
    return [];
  }
}

async function collectCookies(site) {
  const cfg = SITE_CONFIG[site];
  if (!cfg) return [];

  const storeIds = new Set();
  if (currentTab && currentTab.cookieStoreId) {
    storeIds.add(currentTab.cookieStoreId);
  } else {
    storeIds.add(undefined);
  }

  const seen = new Map();
  const addItems = (items) => {
    for (const c of items) {
      const key = `${c.domain}\t${c.path}\t${c.name}`;
      seen.set(key, {
        domain: c.domain,
        name: c.name,
        value: c.value || "",
        path: c.path || "/",
        secure: Boolean(c.secure),
        httpOnly: Boolean(c.httpOnly),
        expires: c.expirationDate ? Math.floor(c.expirationDate) : 0,
      });
    }
  };

  for (const storeId of storeIds) {
    const base = storeId ? { storeId } : {};
    for (const domain of cfg.domains) {
      addItems(await safeGetAll({ ...base, domain }));
      addItems(await safeGetAll({ ...base, domain, partitionKey: {} }));
    }
    const urls = [...cfg.urls];
    if (currentSite === site && currentTab && currentTab.url) {
      urls.unshift(currentTab.url);
    }
    for (const url of urls) {
      addItems(await safeGetAll({ ...base, url }));
      addItems(await safeGetAll({ ...base, url, partitionKey: {} }));
    }
  }
  return Array.from(seen.values());
}

function setBusy(busy) {
  btnTc.disabled = busy;
  btnYt.disabled = busy;
  btnX.disabled = busy;
  btnCurrent.disabled = busy || !currentSite;
}

async function syncSite(site) {
  const cfg = SITE_CONFIG[site];
  const label = (cfg && cfg.label) || site;
  setBusy(true);
  showMsg(`正在讀取 ${label} 登入憑證…`, true);
  try {
    const cookies = await collectCookies(site);
    if (!cookies.length) {
      showMsg(
        `在目前這個瀏覽器視窗找不到任何 ${label} Cookie。\n請確認已先在此瀏覽器設定檔登入 ${label}。`,
        false
      );
      return;
    }
    const res = await fetch(`${SYNC_BASE}/sync`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ site, cookies, ext_version: EXT_VERSION }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok || !data.ok) {
      showMsg(data.error || `同步失敗（HTTP ${res.status}）`, false);
      return;
    }
    connEl.textContent = "已連線到本機下載工具";
    connEl.className = "pill ok";
    showMsg(
      `已成功同步 ${data.label || label}！\n更新時間：${data.updated_at}\n共存入 ${data.cookie_count} 筆 Cookie。`,
      true
    );
  } catch (err) {
    connEl.textContent = "尚未連線：請先打開「管理登入憑證」";
    connEl.className = "pill off";
    showMsg(
      "無法連線到本機下載工具。\n請先開啟下載工具 →「1. 下載影片」→ 點「管理登入憑證」，再按一次同步。",
      false
    );
  } finally {
    setBusy(false);
  }
}

async function init() {
  try {
    const tabs = await chrome.tabs.query({ active: true, currentWindow: true });
    currentTab = tabs && tabs[0];
    currentSite = detectSiteFromUrl(currentTab && currentTab.url);
    if (currentSite) {
      btnCurrent.textContent = `同步目前分頁（${SITE_CONFIG[currentSite].label}）`;
      btnCurrent.disabled = false;
    } else {
      btnCurrent.textContent = "目前分頁不是 TwitCasting / YouTube / X";
      btnCurrent.disabled = true;
    }
  } catch (_) {
    btnCurrent.textContent = "同步目前分頁網站";
    btnCurrent.disabled = true;
  }
  await checkServer();
}

btnCurrent.addEventListener("click", () => {
  if (currentSite) syncSite(currentSite);
});
btnTc.addEventListener("click", () => syncSite("twitcasting"));
btnYt.addEventListener("click", () => syncSite("youtube"));
btnX.addEventListener("click", () => syncSite("x"));

init();
