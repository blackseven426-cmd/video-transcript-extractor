chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  if (msg.action !== "getDouyinCookies") return;
  chrome.cookies.getAll({ domain: ".douyin.com" }, (cookies) => {
    const str = cookies.map((c) => c.name + "=" + c.value).join("; ");
    sendResponse({ cookie: str, count: cookies.length });
  });
  return true;
});
