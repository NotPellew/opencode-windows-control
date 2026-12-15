// Keyboard play for the fixture games. Without JavaScript the buttons still work (plain form posts).
(function () {
  "use strict";
  var ARROWS = { ArrowUp: "up", ArrowDown: "down", ArrowLeft: "left", ArrowRight: "right" };
  var busy = false;

  function typing(target) {
    return target && /^(INPUT|TEXTAREA|SELECT)$/.test(target.tagName);
  }

  // 2048: send the move, then swap in the server-rendered board so focus stays on the page.
  function move2048(dir) {
    busy = true;
    fetch("/game/2048/move", {
      method: "POST",
      headers: { "Content-Type": "application/x-www-form-urlencoded", Accept: "application/json" },
      body: "dir=" + dir
    })
      .then(function () { return fetch("/game/2048/", { cache: "no-store" }); })
      .then(function (res) { return res.text(); })
      .then(function (text) {
        var doc = new DOMParser().parseFromString(text, "text/html");
        var fresh = doc.getElementById("game-2048");
        var current = document.getElementById("game-2048");
        if (fresh && current) current.replaceWith(fresh);
        document.title = doc.title;
      })
      .catch(function () { location.reload(); })
      .then(function () { busy = false; });
  }

  document.addEventListener("keydown", function (event) {
    if (typing(event.target) || event.altKey || event.ctrlKey || event.metaKey) return;
    if (document.getElementById("game-2048") && ARROWS[event.key]) {
      event.preventDefault();
      if (!busy) move2048(ARROWS[event.key]);
      return;
    }
    if (/^[1-9]$/.test(event.key)) {
      var cell = document.querySelector('.ttt button[name="cell"][value="' + event.key + '"]');
      if (cell && !cell.disabled) {
        event.preventDefault();
        cell.click();
      }
    }
  });
})();
