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

function wireDialog(dialogId, openId, closeId) {
  const dialog = document.getElementById(dialogId);
  const openBtn = document.getElementById(openId);
  const closeBtn = document.getElementById(closeId);
  if (dialog && openBtn && closeBtn) {
    openBtn.addEventListener("click", () => dialog.showModal());
    closeBtn.addEventListener("click", () => dialog.close());
  }
}

wireDialog("shortcuts-dialog", "open-shortcuts", "close-shortcuts");
wireDialog("builder-dialog", "open-builder", "close-builder");

let activeFilter = "all";
const tabs = document.querySelectorAll(".tab");
const cards = document.querySelectorAll("#feature-cards .card");
const searchInput = document.getElementById("feature-search");
const countOutput = document.getElementById("feature-count");

function applyFeatureFilters() {
  const query = (searchInput ? searchInput.value : "").trim().toLowerCase();
  let visible = 0;
  cards.forEach((card) => {
    const catMatch = activeFilter === "all" || card.getAttribute("data-category") === activeFilter;
    const textMatch = !query || card.textContent.toLowerCase().includes(query);
    const show = catMatch && textMatch;
    card.hidden = !show;
    if (show) visible += 1;
  });
  if (countOutput) {
    countOutput.textContent = String(visible);
  }
}

tabs.forEach((tab) => {
  tab.addEventListener("click", () => {
    activeFilter = tab.getAttribute("data-filter") || "all";
    applyFeatureFilters();
  });
});

if (searchInput) {
  searchInput.addEventListener("input", applyFeatureFilters);
}

const bModel = document.getElementById("b-model");
const bSandbox = document.getElementById("b-sandbox");
const bMode = document.getElementById("b-mode");
const bNoThink = document.getElementById("b-nothink");
const bResume = document.getElementById("b-resume");
const bDebug = document.getElementById("b-debug");
const bOutput = document.getElementById("b-output");
const bCopy = document.getElementById("b-copy");

function updateBuiltCommand() {
  if (!bOutput) return;
  const parts = ["uv run small-coder"];
  if (bModel && bModel.value) parts.push(`--model ${bModel.value}`);
  if (bSandbox && bSandbox.value) parts.push(`--sandbox ${bSandbox.value}`);
  if (bMode && bMode.value) {
    if (bMode.value === "yolo") {
      parts.push("--no-permission");
    } else {
      parts.push(`--mode ${bMode.value}`);
    }
  }
  if (bNoThink && bNoThink.checked) parts.push("--no-thinking");
  if (bResume && bResume.checked) parts.push("--resume");
  if (bDebug && bDebug.checked) parts.push("--debug");
  bOutput.textContent = parts.join(" ");
}

[bModel, bSandbox, bMode, bNoThink, bResume, bDebug].forEach((el) => {
  if (el) el.addEventListener("change", updateBuiltCommand);
});

if (bCopy && bOutput) {
  bCopy.addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(bOutput.textContent || "");
      bCopy.textContent = "Copied";
      setTimeout(() => {
        bCopy.textContent = "Copy";
      }, 1500);
    } catch {
      bCopy.textContent = "Copy";
    }
  });
}
