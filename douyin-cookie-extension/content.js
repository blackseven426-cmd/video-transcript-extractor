chrome.runtime.sendMessage({ action: "getDouyinCookies" }, (res) => {
  if (!res || !res.cookie) return;
  fetch("/api/cookies/douyin", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ cookie: res.cookie }),
  }).then((r) => {
    if (!r.ok) return;
    window.dispatchEvent(new CustomEvent("douyin-cookie-synced"));
  });
});
