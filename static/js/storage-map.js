// Enhance the table of ordinary record links as a single keyboard stop.
(function () {
  "use strict";
  const grid = document.querySelector(".vr-map-positions .vr-boxmap");
  if (!grid) return;
  const reading = document.querySelector(".vr-map-reading");
  const rows = grid.tBodies[0].rows;
  const links = grid.querySelectorAll(".vr-boxmap-cell");
  if (!links.length) return;
  const states = { occupied: "Occupied", held: "On hold", blocked: "Blocked", free: "Free" };
  let current;

  function inspect(link) {
    if (current === link) return;
    if (current) current.parentElement.classList.remove("is-current");
    current = link;
    const cell = link.parentElement;
    cell.classList.add("is-current");
    const state = cell.dataset.state;
    reading.querySelector("[data-well-label]").textContent = link.firstElementChild.textContent;
    reading.querySelector("[data-well-state]").textContent =
      [states[state], link.dataset.type].filter(Boolean).join(" · ");
    reading.querySelector("[data-well-specimen]").textContent = link.dataset.specimen || "";
  }

  grid.setAttribute("role", "grid");
  grid.style.setProperty("--vr-columns", rows[0].cells.length - 1);
  links.forEach(link => { link.tabIndex = -1; });
  const located = grid.querySelector('[aria-current="location"] .vr-boxmap-cell');
  let active = located || links[0];
  active.tabIndex = 0;
  inspect(active);
  reading.hidden = false;
  grid.addEventListener("focusin", event => {
    const link = event.target.closest(".vr-boxmap-cell");
    if (link) {
      active.tabIndex = -1;
      active = link;
      active.tabIndex = 0;
      inspect(link);
    }
  });
  grid.addEventListener("pointerover", event => {
    const link = event.target.closest(".vr-boxmap-cell");
    if (link && event.pointerType === "mouse") inspect(link);
  });
  grid.addEventListener("pointerleave", () => inspect(active));
  grid.addEventListener("keydown", event => {
    if (event.altKey || event.metaKey || event.shiftKey) return;
    const cell = event.target.closest("td");
    if (!cell) return;
    let row = cell.parentElement.sectionRowIndex;
    let column = cell.cellIndex; // the row header is cell zero
    switch (event.key) {
      case "ArrowLeft": column--; break;
      case "ArrowRight": column++; break;
      case "ArrowUp": row--; break;
      case "ArrowDown": row++; break;
      case "Home":
        if (event.ctrlKey) row = 0;
        column = 1;
        break;
      case "End":
        if (event.ctrlKey) row = rows.length - 1;
        column = rows[row].cells.length - 1;
        break;
      default: return;
    }
    event.preventDefault();
    rows[row]?.cells[column]?.querySelector("a")?.focus();
  });

  const firstFree = document.querySelector("[data-first-free]");
  firstFree?.addEventListener("click", event => {
    if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    grid.querySelector(firstFree.hash + " a").focus();
  });
  if (located) {
    // The link's offset parent can be its table cell. Scroll just the grid,
    // leaving the page and its storage path in place.
    const frame = grid.parentElement;
    const bounds = frame.getBoundingClientRect();
    const well = located.getBoundingClientRect();
    frame.scrollBy(
      well.left - bounds.left - (frame.clientWidth - well.width) / 2,
      well.top - bounds.top - (frame.clientHeight - well.height) / 2
    );
  }
})();
