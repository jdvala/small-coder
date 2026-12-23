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

const guardBtn = document.getElementById("demo-guard");
const guardBody = document.getElementById("demo-guard-body");
if (guardBtn && guardBody) {
  guardBtn.addEventListener("click", () => {
    const expanded = guardBtn.getAttribute("aria-expanded") === "true";
    guardBtn.setAttribute("aria-expanded", String(!expanded));
    guardBody.hidden = expanded;
  });
}

const tabs = document.querySelectorAll(".tab");
const cards = document.querySelectorAll("#feature-cards .card");
tabs.forEach((tab) => {
  tab.addEventListener("click", () => {
    const filter = tab.getAttribute("data-filter") || "all";
    tabs.forEach((item) => item.classList.toggle("active", item === tab));
    cards.forEach((card) => {
      const match = filter === "all" || card.getAttribute("data-category") === filter;
      card.hidden = !match;
    });
  });
});
