// Tapping anywhere on a pick toggles its tick box (links, buttons and the "More detail" fold keep working).
document.addEventListener("click", ev => {
  const card = ev.target.closest(".pick");
  if (!card || ev.target.closest("a, button, summary, details, input, label")) return;
  const box = card.querySelector("input[name=sel]");
  if (box) { box.checked = !box.checked; box.dispatchEvent(new Event("change", { bubbles: true })); }
});
