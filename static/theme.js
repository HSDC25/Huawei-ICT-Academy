(function () {
  var key = "yanlink-theme";
  var allowed = ["lime", "porcelain", "teal"];
  var legacy = { forest: "lime", huawei: "lime", amber: "lime", ocean: "teal" };
  var theme = "lime";
  try {
    var saved = window.localStorage.getItem(key);
    if (saved && legacy[saved]) saved = legacy[saved];
    if (saved && allowed.indexOf(saved) !== -1) theme = saved;
  } catch {
    theme = "lime";
  }
  document.documentElement.dataset.theme = theme;
  var colors = { lime: "#0b0d0a", porcelain: "#f4f1ea", teal: "#071417" };
  var meta = document.querySelector('meta[name="theme-color"]');
  if (meta) meta.setAttribute("content", colors[theme]);
})();