/* Show only the block that belongs to the chosen amount mode (FR-25).
 * The two blocks hold different fields; the server validates them again. */
(function () {
  "use strict";
  var select = document.querySelector("[data-amount-mode]");
  if (!select) return;
  var blocks = document.querySelectorAll("[data-mode-block]");

  function update() {
    var mode = select.value;
    blocks.forEach(function (block) {
      block.hidden = block.getAttribute("data-mode-block") !== mode;
    });
  }

  select.addEventListener("change", update);
  update();
})();
