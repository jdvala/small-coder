document.querySelectorAll(".copy-btn").forEach((btn) => {
  btn.addEventListener("click", async () => {
    const text = btn.getAttribute("data-copy") || "";
    try {
      await navigator.clipboard.writeText(text);
      const prev = btn.textContent;
      btn.textContent = "Copied";
      setTimeout(() => {
        btn.textContent = prev;
      }, 1500);
    } catch {
      btn.textContent = "Copy";
    }
  });
});

const dialog = document.getElementById("shortcuts-dialog");
const openBtn = document.getElementById("open-shortcuts");
const closeBtn = document.getElementById("close-shortcuts");
if (dialog && openBtn && closeBtn) {
  openBtn.addEventListener("click", () => dialog.showModal());
  closeBtn.addEventListener("click", () => dialog.close());
}

const tabs = document.querySelectorAll(".tab");
const cards = document.querySelectorAll("#feature-cards .card");
tabs.forEach((tab) => {
  tab.addEventListener("click", () => {
    const filter = tab.getAttribute("data-filter") || "all";
    cards.forEach((card) => {
      const match = filter === "all" || card.getAttribute("data-category") === filter;
      card.hidden = !match;
    });
  });
});
