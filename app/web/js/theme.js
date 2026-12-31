// 在页面画出来之前定好深浅色，避免闪一下
(() => {
  const dark = matchMedia("(prefers-color-scheme: dark)");
  window.setTheme = (t) => {
    window.themeChoice = t;
    document.documentElement.dataset.theme = t === "auto" ? (dark.matches ? "dark" : "light") : t;
    window.dispatchEvent(new Event("theme"));
  };
  dark.addEventListener("change", () => window.themeChoice === "auto" && window.setTheme("auto"));
  window.setTheme("auto");
})();
