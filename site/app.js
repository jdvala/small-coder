import * as THREE from "https://esm.sh/three@0.170.0";
import { RoundedBoxGeometry } from "https://esm.sh/three@0.170.0/examples/jsm/geometries/RoundedBoxGeometry.js";
import { RoomEnvironment } from "https://esm.sh/three@0.170.0/examples/jsm/environments/RoomEnvironment.js";
import { animate, inView, spring, stagger } from "https://esm.sh/motion@12.0.0";

const TOOL_SCENES = [
  {
    prompt: " ▎ ❯ Inspect separable.py around _cstack and check bounds",
    guard: "  ● RepoSymbolMap · 42 symbols injected (turn 1) · dedup active",
    action: "  ● Ran read_file — astropy/modeling/separable.py (220–260)",
    lines: [
      { color: "#9a958c", text: "    238 │ def _cstack(left, right):" },
      { color: "#9a958c", text: "    242 │     cright = np.zeros((noutp, right.shape[1]))" },
      { color: "#e5a93c", text: "    243 │     cright[-right.shape[0]:, -right.shape[1]:] = 1" },
      { color: "#9a958c", text: "    244 │     return np.hstack([cleft, cright])" },
    ],
    answer: " ▎ ✦ Bug located at line 243 (2,418 / 12,000 char read cap).",
    ctx: "ctx ▓▓░░░░ 34% · ↑11.2k ↓0.4k",
  },
  {
    prompt: " ▎ ❯ Add regression test for nested CompoundModel separability",
    guard: "  ✓ ImmediateSyntaxCheck · ast.parse() passed in 2ms",
    action: "  ● Ran write_file — tests/test_separable_fix.py (+24 lines)",
    lines: [
      { color: "#3dd68c", text: "    + def test_nested_compound_separable():" },
      { color: "#3dd68c", text: "    +     cm = m.Linear1D(10) & m.Linear1D(5)" },
      { color: "#3dd68c", text: "    +     assert np.all(separability_matrix(cm) == expected)" },
      { color: "#9a958c", text: "    └─ RequireVerification: run pytest before finishing" },
    ],
    answer: " ▎ ✦ Created tests/test_separable_fix.py with syntax verified.",
    ctx: "ctx ▓▓▓░░░ 46% · ↑16.8k ↓0.9k",
  },
  {
    prompt: " ▎ ❯ Fix _cstack right-hand matrix assignment in separable.py",
    guard: "  ↻ Thinking bounded (8000 tok) -> thinking=off, temp=0",
    action: "  ● Ran edit_file — separable.py · normalized indent matched",
    lines: [
      { color: "#e06c75", text: "    -     cright[-right.shape[0]:, -right.shape[1]:] = 1" },
      { color: "#3dd68c", text: "    +     cright[-right.shape[0]:, -right.shape[1]:] = right" },
      { color: "#9a958c", text: "    └─ ImmediateSyntaxCheck: ast.parse() OK (+1 -1)" },
      { color: "#9a958c", text: "    └─ AdaptiveToolTemperature: 0.6 -> 0.2" },
    ],
    answer: " ▎ ✦ Applied normalized-indentation edit cleanly on first retry.",
    ctx: "ctx ▓▓▓░░░ 56% · ↑23.4k ↓1.2k",
  },
  {
    prompt: " ▎ ❯ Run the separable test suite to verify the patch",
    guard: "  ● RepeatedToolGuard · armed (threshold=2) · no loops detected",
    action: "  ● Ran run_command — pytest -q astropy/modeling/tests/test_separable.py",
    lines: [
      { color: "#9a958c", text: "    │ ...............................                  [100%]" },
      { color: "#3dd68c", text: "    │ 15 passed in 0.42s · exit code 0" },
      { color: "#9a958c", text: "    └─ BlockGitCommitAndMerge: host git history protected" },
      { color: "#9a958c", text: "    └─ Output capped at 16,000 chars" },
    ],
    answer: " ▎ ✦ All 15 tests pass. Ready for review.",
    ctx: "ctx ▓▓▓▓░░ 62% · ↑26.1k ↓1.5k",
  },
];

function makeTerminalTexture(activeToolIndex) {
  const canvas = document.createElement("canvas");
  canvas.width = 1024;
  canvas.height = 600;
  const ctx = canvas.getContext("2d");
  if (!ctx) return null;

  const sceneData = TOOL_SCENES[activeToolIndex] || TOOL_SCENES[2];

  ctx.fillStyle = "#111215";
  ctx.fillRect(0, 0, canvas.width, canvas.height);

  ctx.strokeStyle = "#2b2d34";
  ctx.lineWidth = 2;
  ctx.strokeRect(14, 14, canvas.width - 28, canvas.height - 28);

  ctx.font = "500 18px 'JetBrains Mono', monospace";
  ctx.fillStyle = "#e5a93c";
  ctx.fillText(" ▎ ╭─╮  small-coder  v0.1.0", 34, 56);
  ctx.fillStyle = "#9a958c";
  ctx.fillText(" ▎ │❯│  Coding Harness for 20B–35B Local Models", 34, 84);
  ctx.fillText(" ▎ ╰─╯  Tools: read · write · edit · shell", 34, 112);

  ctx.strokeStyle = "#262830";
  ctx.beginPath();
  ctx.moveTo(30, 134);
  ctx.lineTo(canvas.width - 30, 134);
  ctx.stroke();

  ctx.fillStyle = "#f2efe9";
  ctx.font = "500 19px 'JetBrains Mono', monospace";
  ctx.fillText(sceneData.prompt, 34, 174);

  ctx.fillStyle = "#8f8a9c";
  ctx.font = "italic 17px 'JetBrains Mono', monospace";
  ctx.fillText(sceneData.guard, 34, 214);

  ctx.fillStyle = "#3dd68c";
  ctx.font = "600 18px 'JetBrains Mono', monospace";
  ctx.fillText(sceneData.action, 34, 256);

  ctx.font = "400 16px 'JetBrains Mono', monospace";
  sceneData.lines.forEach((line, idx) => {
    ctx.fillStyle = line.color;
    ctx.fillText(line.text, 34, 292 + idx * 28);
  });

  ctx.fillStyle = "#7aa2f7";
  ctx.font = "500 18px 'JetBrains Mono', monospace";
  ctx.fillText(sceneData.answer, 34, 434);

  ctx.strokeStyle = "#262830";
  ctx.beginPath();
  ctx.moveTo(30, 488);
  ctx.lineTo(canvas.width - 30, 488);
  ctx.stroke();

  ctx.fillStyle = "#e5a93c";
  ctx.font = "600 19px 'JetBrains Mono', monospace";
  ctx.fillText(" ❯ _", 34, 526);

  ctx.fillStyle = "#9a958c";
  ctx.font = "400 16px 'JetBrains Mono', monospace";
  ctx.fillText(` Qwen4-35B-A3B-4bit · strict · ${sceneData.ctx}`, 34, 562);

  const tex = new THREE.CanvasTexture(canvas);
  tex.colorSpace = THREE.SRGBColorSpace;
  tex.anisotropy = 8;
  return tex;
}

function initHarness3D() {
  const canvas = document.getElementById("scene-canvas");
  if (!canvas) return;
  const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  let renderer;
  try {
    renderer = new THREE.WebGLRenderer({ canvas, antialias: true, alpha: true });
  } catch {
    return;
  }
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
  renderer.toneMapping = THREE.ACESFilmicToneMapping;
  renderer.toneMappingExposure = 1.1;
  renderer.shadowMap.enabled = true;
  renderer.shadowMap.type = THREE.PCFSoftShadowMap;

  const scene = new THREE.Scene();
  const pmrem = new THREE.PMREMGenerator(renderer);
  scene.environment = pmrem.fromScene(new RoomEnvironment(), 0.04).texture;

  const camera = new THREE.PerspectiveCamera(32, 1, 0.1, 100);
  camera.position.set(0, 0.35, 6.4);
  camera.lookAt(0, 0, 0);

  const monitor = new THREE.Group();
  monitor.position.set(1.55, 0.05, 0);
  scene.add(monitor);

  const brushedAlu = new THREE.MeshStandardMaterial({
    color: 0xd8d4cb,
    metalness: 0.72,
    roughness: 0.28,
  });
  const darkAnodized = new THREE.MeshStandardMaterial({
    color: 0x1b1c20,
    metalness: 0.58,
    roughness: 0.32,
  });
  const graphiteMat = new THREE.MeshStandardMaterial({
    color: 0x2b2c32,
    metalness: 0.42,
    roughness: 0.45,
  });

  const outerBezel = new THREE.Mesh(
    new RoundedBoxGeometry(4.25, 2.62, 0.24, 4, 0.06),
    darkAnodized
  );
  outerBezel.castShadow = true;
  outerBezel.receiveShadow = true;
  monitor.add(outerBezel);

  const innerTrim = new THREE.Mesh(
    new RoundedBoxGeometry(3.98, 2.38, 0.05, 3, 0.02),
    graphiteMat
  );
  innerTrim.position.z = 0.105;
  monitor.add(innerTrim);

  const screenMat = new THREE.MeshBasicMaterial({ map: makeTerminalTexture(0) });
  const screenPlane = new THREE.Mesh(new THREE.PlaneGeometry(3.86, 2.26), screenMat);
  screenPlane.position.z = 0.132;
  monitor.add(screenPlane);

  const glassCover = new THREE.Mesh(
    new THREE.PlaneGeometry(3.9, 2.3),
    new THREE.MeshPhysicalMaterial({
      color: 0xffffff,
      transparent: true,
      opacity: 0.08,
      roughness: 0.08,
      reflectivity: 0.9,
      clearcoat: 1.0,
    })
  );
  glassCover.position.z = 0.136;
  monitor.add(glassCover);

  // Machined stand neck & base foot
  const standNeck = new THREE.Mesh(
    new RoundedBoxGeometry(0.62, 0.95, 0.18, 3, 0.03),
    brushedAlu
  );
  standNeck.position.set(0, -1.55, -0.22);
  standNeck.rotation.x = 0.14;
  standNeck.castShadow = true;
  monitor.add(standNeck);

  const standFoot = new THREE.Mesh(
    new RoundedBoxGeometry(1.75, 0.09, 1.05, 3, 0.03),
    brushedAlu
  );
  standFoot.position.set(0, -1.96, -0.05);
  standFoot.castShadow = true;
  standFoot.receiveShadow = true;
  monitor.add(standFoot);

  const keyLight = new THREE.DirectionalLight(0xfff6ea, 2.1);
  keyLight.position.set(4.5, 6.5, 5.5);
  keyLight.castShadow = true;
  scene.add(keyLight);

  const rimLight = new THREE.DirectionalLight(0x7aa2f7, 0.65);
  rimLight.position.set(-5, 2, -3);
  scene.add(rimLight);

  function resize() {
    const rect = canvas.getBoundingClientRect();
    const w = Math.max(1, rect.width);
    const h = Math.max(1, rect.height);
    renderer.setSize(w, h, false);
    camera.aspect = w / h;
    camera.updateProjectionMatrix();
    monitor.position.x = w < 900 ? 0 : 1.55;
    monitor.scale.setScalar(w < 900 ? 0.72 : 1);
  }
  resize();
  window.addEventListener("resize", resize);

  let currentTool = 0;
  const toolButtons = document.querySelectorAll(".tool-key");
  function selectTool(index) {
    currentTool = index;
    toolButtons.forEach((b, idx) => b.classList.toggle("is-pressed", idx === index));
    const nextTex = makeTerminalTexture(index);
    if (nextTex) {
      screenMat.map?.dispose();
      screenMat.map = nextTex;
      screenMat.needsUpdate = true;
    }
  }

  let autoCycle = setInterval(() => {
    selectTool((currentTool + 1) % TOOL_SCENES.length);
  }, 3600);

  toolButtons.forEach((btn) => {
    btn.addEventListener("click", () => {
      clearInterval(autoCycle);
      if (!reducedMotion) {
        animate(
          btn,
          { scale: [1, 0.97, 1] },
          { type: spring, stiffness: 480, damping: 24 }
        );
      }
      selectTool(Number(btn.getAttribute("data-tool-index") || 0));
      autoCycle = setInterval(() => {
        selectTool((currentTool + 1) % TOOL_SCENES.length);
      }, 5000);
    });
  });
  selectTool(0);

  let dragging = false;
  let lastX = 0;
  let lastY = 0;
  let rotY = -0.22;
  let rotX = 0.04;
  let mouseX = 0;
  let mouseY = 0;

  canvas.addEventListener("pointerdown", (e) => {
    dragging = true;
    lastX = e.clientX;
    lastY = e.clientY;
  });
  window.addEventListener("pointerup", () => {
    dragging = false;
  });
  window.addEventListener("pointermove", (e) => {
    mouseX = (e.clientX / window.innerWidth - 0.5) * 0.14;
    mouseY = (e.clientY / window.innerHeight - 0.5) * 0.08;
    if (!dragging) return;
    rotY += (e.clientX - lastX) * 0.008;
    rotX = Math.max(-0.35, Math.min(0.4, rotX + (e.clientY - lastY) * 0.006));
    lastX = e.clientX;
    lastY = e.clientY;
  });

  const clock = new THREE.Clock();
  function renderFrame() {
    const t = clock.getElapsedTime();
    const idleSway = reducedMotion || dragging ? 0 : Math.sin(t * 0.6) * 0.04;
    monitor.rotation.y += (rotY + mouseX + idleSway - monitor.rotation.y) * 0.08;
    monitor.rotation.x += (rotX + mouseY - monitor.rotation.x) * 0.08;
    renderer.render(scene, camera);
    requestAnimationFrame(renderFrame);
  }
  renderFrame();
}

function initMotionChoreography() {
  if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;

  const heroItems = document.querySelectorAll(
    ".hero-kicker, .hero h1, .hero-copy, .cmd-strip, .hero-buttons"
  );
  if (heroItems.length) {
    animate(
      heroItems,
      { opacity: [0, 1], y: [20, 0] },
      { duration: 0.55, delay: stagger(0.07), ease: [0.22, 1, 0.36, 1] }
    );
  }

  const pageHeroItems = document.querySelectorAll(".page-hero > *");
  if (pageHeroItems.length) {
    animate(
      pageHeroItems,
      { opacity: [0, 1], y: [14, 0] },
      { duration: 0.45, delay: stagger(0.06), ease: [0.22, 1, 0.36, 1] }
    );
  }

  document.querySelectorAll(".tool-key, .doc-card").forEach((card) => {
    card.addEventListener("pointermove", (e) => {
      const rect = card.getBoundingClientRect();
      card.style.setProperty("--mx", `${e.clientX - rect.left}px`);
      card.style.setProperty("--my", `${e.clientY - rect.top}px`);
    });
  });

  inView(
    ".switch-grid, .doc-grid, .spec-section",
    (info) => {
      const target = info.target || info;
      const children = target.querySelectorAll(
        ".tool-key, .doc-card, .spec-aside, tbody tr, details"
      );
      const els = children.length ? children : [target];
      animate(
        els,
        { opacity: [0, 1], y: [14, 0] },
        { duration: 0.45, delay: stagger(0.045), ease: [0.22, 1, 0.36, 1] }
      );
    },
    { amount: 0.12 }
  );
}

function initScrollFallback() {
  if (CSS.supports("animation-timeline", "scroll()")) return;
  const bar = document.getElementById("scroll-progress");
  if (!bar) return;
  const update = () => {
    const max = Math.max(1, document.documentElement.scrollHeight - window.innerHeight);
    bar.style.transform = `scaleX(${Math.min(1, window.scrollY / max)})`;
  };
  window.addEventListener("scroll", update, { passive: true });
  update();
}

function wireDialog(dialogId, openId, closeId) {
  const dialog = document.getElementById(dialogId);
  const openBtn = document.getElementById(openId);
  const closeBtn = document.getElementById(closeId);
  if (!dialog || !openBtn || !closeBtn) return;
  openBtn.addEventListener("click", () => dialog.showModal());
  closeBtn.addEventListener("click", () => dialog.close());
  dialog.addEventListener("click", (e) => {
    if (e.target === dialog) dialog.close();
  });
}

function initCopyButtons() {
  document.querySelectorAll(".copy-btn").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const text = btn.getAttribute("data-copy") || "";
      try {
        await navigator.clipboard.writeText(text);
        const prev = btn.textContent;
        btn.textContent = "Copied";
        setTimeout(() => {
          btn.textContent = prev;
        }, 1400);
      } catch {
        btn.textContent = "Copy";
      }
    });
  });
}

function initBuilder() {
  const bModel = document.getElementById("b-model");
  const bSandbox = document.getElementById("b-sandbox");
  const bMode = document.getElementById("b-mode");
  const bTheme = document.getElementById("b-theme");
  const bOutput = document.getElementById("b-output");
  const bCopy = document.getElementById("b-copy");

  function update() {
    if (!bOutput) return;
    const parts = ["uv run small-coder"];
    if (bModel?.value) parts.push(`--model ${bModel.value}`);
    if (bSandbox?.value) parts.push(`--sandbox ${bSandbox.value}`);
    if (bMode?.value) {
      parts.push(bMode.value === "yolo" ? "--no-permission" : `--mode ${bMode.value}`);
    }
    if (bTheme?.value) parts.push(`--theme ${bTheme.value}`);
    bOutput.textContent = parts.join(" ");
  }

  [bModel, bSandbox, bMode, bTheme].forEach((el) => {
    if (el) el.addEventListener("change", update);
  });
  if (bCopy && bOutput) {
    bCopy.addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText(bOutput.textContent || "");
        bCopy.textContent = "Copied";
        setTimeout(() => {
          bCopy.textContent = "Copy Command";
        }, 1400);
      } catch {
        bCopy.textContent = "Copy Command";
      }
    });
  }
}

initHarness3D();
initMotionChoreography();
initScrollFallback();
wireDialog("shortcuts-dialog", "open-shortcuts", "close-shortcuts");
wireDialog("builder-dialog", "open-builder", "close-builder");
initCopyButtons();
initBuilder();
