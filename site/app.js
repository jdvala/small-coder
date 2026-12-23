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
