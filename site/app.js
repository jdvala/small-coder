import * as THREE from "https://esm.sh/three@0.170.0";
import { RoundedBoxGeometry } from "https://esm.sh/three@0.170.0/examples/jsm/geometries/RoundedBoxGeometry.js";
import { RoomEnvironment } from "https://esm.sh/three@0.170.0/examples/jsm/environments/RoomEnvironment.js";
import { animate, inView, scroll, spring, stagger } from "https://esm.sh/motion@12.0.0";

function makeTerminalTexture(activeToolIndex) {
  const canvas = document.createElement("canvas");
  canvas.width = 1024;
  canvas.height = 600;
  const ctx = canvas.getContext("2d");
  if (!ctx) return null;

  const toolNames = ["read_file", "write_file", "edit_file", "run_command"];
  const activeName = toolNames[activeToolIndex] || "edit_file";

  ctx.fillStyle = "#111215";
  ctx.fillRect(0, 0, canvas.width, canvas.height);

  ctx.strokeStyle = "#2b2d34";
  ctx.lineWidth = 2;
  ctx.strokeRect(14, 14, canvas.width - 28, canvas.height - 28);

  ctx.font = "600 22px monospace";
  ctx.fillStyle = "#e5a93c";
  ctx.fillText(" ▎ ╭─╮  small-coder  v0.1.0", 34, 58);
  ctx.fillStyle = "#9a958c";
  ctx.font = "400 18px monospace";
  ctx.fillText(" ▎ │❯│  Coding Harness for 20B–35B Local Models", 34, 88);
  ctx.fillText(" ▎ ╰─╯  Tools: read · write · edit · shell", 34, 118);

  ctx.strokeStyle = "#262830";
  ctx.beginPath();
  ctx.moveTo(30, 142);
  ctx.lineTo(canvas.width - 30, 142);
  ctx.stroke();

  ctx.fillStyle = "#f2efe9";
  ctx.font = "500 20px monospace";
  ctx.fillText(" ▎ ❯ Fix pagination off-by-one in paginator.py", 34, 188);

  ctx.fillStyle = "#8f8a9c";
  ctx.font = "italic 18px monospace";
  ctx.fillText("  ↻ Thinking bounded (8000 tok) -> thinking=off, temp=0", 34, 234);

  ctx.fillStyle = "#3dd68c";
  ctx.font = "600 20px monospace";
  ctx.fillText(`  ● Active Switch: ${activeName}`, 34, 284);

  ctx.fillStyle = "#a6a197";
  ctx.font = "400 18px monospace";
  ctx.fillText("  └─ paginator.py · normalized indent matched (+1 -1)", 34, 318);
  ctx.fillText("  ● Ran run_command: pytest -q -> 12 passed in 0.41s", 34, 362);

  ctx.fillStyle = "#7aa2f7";
  ctx.fillText(" ▎ ✦ Fixed 1-indexed slicing in paginator.py.", 34, 422);

  ctx.strokeStyle = "#262830";
  ctx.beginPath();
  ctx.moveTo(30, 488);
  ctx.lineTo(canvas.width - 30, 488);
  ctx.stroke();

  ctx.fillStyle = "#e5a93c";
  ctx.font = "600 21px monospace";
  ctx.fillText(" ❯ _", 34, 528);

  ctx.fillStyle = "#9a958c";
  ctx.font = "400 16px monospace";
  ctx.fillText(" Qwen4-35B-A3B-4bit · strict · ctx ▓▓▓░░░ 56% · ↑23.4k ↓1.2k", 34, 566);

  const tex = new THREE.CanvasTexture(canvas);
  tex.colorSpace = THREE.SRGBColorSpace;
  tex.anisotropy = 8;
  return tex;
}

function makeKeycapTexture(label, sublabel, bgHex, fgHex) {
  const canvas = document.createElement("canvas");
  canvas.width = 256;
  canvas.height = 256;
  const ctx = canvas.getContext("2d");
  if (!ctx) return null;

  ctx.fillStyle = bgHex;
  ctx.fillRect(0, 0, 256, 256);

  ctx.strokeStyle = "rgba(255,255,255,0.12)";
  ctx.lineWidth = 6;
  ctx.strokeRect(18, 18, 220, 220);

  ctx.fillStyle = fgHex;
  ctx.font = "600 24px monospace";
  ctx.fillText(sublabel, 32, 66);

  ctx.font = "700 40px monospace";
  ctx.fillText(label, 32, 160);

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
  renderer.toneMappingExposure = 1.08;
  renderer.shadowMap.enabled = true;
  renderer.shadowMap.type = THREE.PCFSoftShadowMap;

  const scene = new THREE.Scene();
  const pmrem = new THREE.PMREMGenerator(renderer);
  scene.environment = pmrem.fromScene(new RoomEnvironment(), 0.04).texture;

  const camera = new THREE.PerspectiveCamera(34, 1, 0.1, 100);
  camera.position.set(0.15, 1.55, 7.6);
  camera.lookAt(0, -0.1, 0);

  const machine = new THREE.Group();
  machine.position.set(1.65, -0.05, 0);
  scene.add(machine);

  // Materials
  const brushedAlu = new THREE.MeshStandardMaterial({
    color: 0xd8d4cb,
    metalness: 0.72,
    roughness: 0.28,
  });
  const darkAnodized = new THREE.MeshStandardMaterial({
    color: 0x1d1e21,
    metalness: 0.55,
    roughness: 0.34,
  });
  const graphiteMat = new THREE.MeshStandardMaterial({
    color: 0x2c2d31,
    metalness: 0.4,
    roughness: 0.48,
  });
  const brassScrewMat = new THREE.MeshStandardMaterial({
    color: 0xd95d39,
    metalness: 0.65,
    roughness: 0.25,
  });

  // LAYER 1 (TOP): Machined Display Enclosure + Recessed Glass + Rear Neck
  const screenGroup = new THREE.Group();
  const outerBezel = new THREE.Mesh(
    new RoundedBoxGeometry(3.85, 2.38, 0.24, 4, 0.06),
    darkAnodized
  );
  outerBezel.castShadow = true;
  outerBezel.receiveShadow = true;
  screenGroup.add(outerBezel);

  const innerTrim = new THREE.Mesh(
    new RoundedBoxGeometry(3.58, 2.14, 0.05, 3, 0.02),
    graphiteMat
  );
  innerTrim.position.z = 0.105;
  screenGroup.add(innerTrim);

  const screenTex = makeTerminalTexture(2);
  const screenMat = new THREE.MeshBasicMaterial({ map: screenTex });
  const screenPlane = new THREE.Mesh(new THREE.PlaneGeometry(3.46, 2.02), screenMat);
  screenPlane.position.z = 0.132;
  screenGroup.add(screenPlane);

  const glassCover = new THREE.Mesh(
    new THREE.PlaneGeometry(3.5, 2.06),
    new THREE.MeshPhysicalMaterial({
      color: 0xffffff,
      transparent: true,
      opacity: 0.08,
      roughness: 0.08,
      metalness: 0.0,
      reflectivity: 0.9,
      clearcoat: 1.0,
    })
  );
  glassCover.position.z = 0.136;
  screenGroup.add(glassCover);

  // Rear machined stand neck
  const standNeck = new THREE.Mesh(
    new RoundedBoxGeometry(0.7, 0.95, 0.22, 3, 0.03),
    brushedAlu
  );
  standNeck.position.set(0, -1.25, -0.18);
  standNeck.rotation.x = 0.18;
  standNeck.castShadow = true;
  screenGroup.add(standNeck);

  screenGroup.position.set(0, 0.85, -0.45);
  screenGroup.rotation.x = -0.09;
  machine.add(screenGroup);

  // LAYER 2 (MIDDLE): 4-Switch Mechanical Keycap Deck
  const keysGroup = new THREE.Group();
  const deckBody = new THREE.Mesh(
    new RoundedBoxGeometry(3.85, 0.34, 1.38, 4, 0.05),
    brushedAlu
  );
  deckBody.castShadow = true;
  deckBody.receiveShadow = true;
  keysGroup.add(deckBody);

  const switchRecess = new THREE.Mesh(
    new RoundedBoxGeometry(3.56, 0.08, 1.04, 3, 0.02),
    darkAnodized
  );
  switchRecess.position.y = 0.15;
  keysGroup.add(switchRecess);

  const keySpecs = [
    { label: "READ", sub: "01", bg: "#1b1c1f", fg: "#f2efe9" },
    { label: "WRITE", sub: "02", bg: "#1b1c1f", fg: "#f2efe9" },
    { label: "EDIT", sub: "03", bg: "#d95d39", fg: "#ffffff" },
    { label: "RUN", sub: "04", bg: "#1f6f54", fg: "#ffffff" },
  ];

  const keyMeshes = [];
  const ledMeshes = [];
  keySpecs.forEach((spec, i) => {
    const x = -1.29 + i * 0.86;
    const capTex = makeKeycapTexture(spec.label, spec.sub, spec.bg, spec.fg);
    const sideMat = new THREE.MeshStandardMaterial({
      color: spec.bg,
      roughness: 0.35,
      metalness: 0.15,
    });
    const topMat = new THREE.MeshStandardMaterial({
      map: capTex,
      roughness: 0.3,
      metalness: 0.1,
    });
    // RoundedBoxGeometry uses 6 material groups; map top face (+Y is index 2)
    const cap = new THREE.Mesh(
      new RoundedBoxGeometry(0.74, 0.24, 0.78, 3, 0.045),
      [sideMat, sideMat, topMat, sideMat, sideMat, sideMat]
    );
    cap.position.set(x, 0.24, 0.04);
    cap.castShadow = true;
    keysGroup.add(cap);
    keyMeshes.push({ mesh: cap, press: 0 });

    const ledMat = new THREE.MeshStandardMaterial({
      color: 0x333333,
      emissive: 0xd95d39,
      emissiveIntensity: 0,
      roughness: 0.2,
    });
    const led = new THREE.Mesh(new THREE.CylinderGeometry(0.032, 0.032, 0.03, 16), ledMat);
    led.position.set(x, 0.18, -0.44);
    keysGroup.add(led);
    ledMeshes.push(ledMat);
  });

  keysGroup.position.set(0, -0.68, 0.62);
  keysGroup.rotation.x = 0.06;
  machine.add(keysGroup);

  // LAYER 3 (BOTTOM): Sandbox Containment Chassis with Corner Hex Screws
  const sandboxGroup = new THREE.Group();
  const basePlate = new THREE.Mesh(
    new RoundedBoxGeometry(4.15, 0.24, 2.75, 4, 0.05),
    graphiteMat
  );
  basePlate.castShadow = true;
  basePlate.receiveShadow = true;
  sandboxGroup.add(basePlate);

  const rail = new THREE.LineSegments(
    new THREE.EdgesGeometry(new RoundedBoxGeometry(4.24, 0.32, 2.84, 2, 0.05)),
    new THREE.LineBasicMaterial({ color: 0xd95d39, transparent: true, opacity: 0.6 })
  );
  rail.position.y = 0.04;
  sandboxGroup.add(rail);

  [
    [-1.88, 1.18],
    [1.88, 1.18],
    [-1.88, -1.18],
    [1.88, -1.18],
  ].forEach(([sx, sz]) => {
    const screw = new THREE.Mesh(
      new THREE.CylinderGeometry(0.06, 0.06, 0.05, 6),
      brassScrewMat
    );
    screw.position.set(sx, 0.125, sz);
    sandboxGroup.add(screw);
  });

  sandboxGroup.position.set(0, -1.36, 0.15);
  machine.add(sandboxGroup);

  // Ground shadow catcher
  const shadowPlane = new THREE.Mesh(
    new THREE.PlaneGeometry(14, 14),
    new THREE.ShadowMaterial({ opacity: 0.14 })
  );
  shadowPlane.rotation.x = -Math.PI / 2;
  shadowPlane.position.y = -1.62;
  shadowPlane.receiveShadow = true;
  scene.add(shadowPlane);

  // Studio Lights
  const keyLight = new THREE.DirectionalLight(0xfff8ee, 2.1);
  keyLight.position.set(4.5, 7, 5.5);
  keyLight.castShadow = true;
  keyLight.shadow.mapSize.set(1024, 1024);
  scene.add(keyLight);

  const rimLight = new THREE.DirectionalLight(0xd9e4ff, 0.7);
  rimLight.position.set(-5, 3, -3);
  scene.add(rimLight);

  function resize() {
    const rect = canvas.getBoundingClientRect();
    const w = Math.max(1, rect.width);
    const h = Math.max(1, rect.height);
    renderer.setSize(w, h, false);
    camera.aspect = w / h;
    camera.updateProjectionMatrix();
    machine.position.x = w < 900 ? 0.1 : 1.65;
    machine.scale.setScalar(w < 900 ? 0.78 : 1);
  }
  resize();
  window.addEventListener("resize", resize);

  let exploded = false;
  let explodeProgress = 0;
  const explodeBtn = document.getElementById("toggle-explode");
  if (explodeBtn) {
    explodeBtn.addEventListener("click", () => {
      exploded = !exploded;
      explodeBtn.textContent = exploded ? "Assemble Layers" : "Explode Layers";
    });
  }

  const toolButtons = document.querySelectorAll(".tool-key");
  function selectTool(index) {
    toolButtons.forEach((b, idx) => b.classList.toggle("is-pressed", idx === index));
    keyMeshes.forEach((k, idx) => {
      k.press = idx === index ? 1 : 0;
    });
    ledMeshes.forEach((mat, idx) => {
      mat.emissiveIntensity = idx === index ? 2.2 : 0;
    });
    const nextTex = makeTerminalTexture(index);
    if (nextTex) {
      screenMat.map?.dispose();
      screenMat.map = nextTex;
      screenMat.needsUpdate = true;
    }
  }
  toolButtons.forEach((btn) => {
    btn.addEventListener("click", () => {
      if (!reducedMotion) {
        animate(
          btn,
          { scale: [1, 0.97, 1] },
          { type: spring, stiffness: 480, damping: 24 }
        );
      }
      selectTool(Number(btn.getAttribute("data-tool-index") || 0));
    });
  });
  selectTool(2);

  let dragging = false;
  let lastX = 0;
  let lastY = 0;
  let rotY = -0.26;
  let rotX = 0.08;

  canvas.addEventListener("pointerdown", (e) => {
    dragging = true;
    lastX = e.clientX;
    lastY = e.clientY;
  });
  window.addEventListener("pointerup", () => {
    dragging = false;
  });
  window.addEventListener("pointermove", (e) => {
    if (!dragging) return;
    rotY += (e.clientX - lastX) * 0.008;
    rotX = Math.max(-0.35, Math.min(0.5, rotX + (e.clientY - lastY) * 0.006));
    lastX = e.clientX;
    lastY = e.clientY;
  });

  const clock = new THREE.Clock();
  function animate() {
    const t = clock.getElapsedTime();
    const scrollExplode = Math.min(1, window.scrollY / 420);
    const targetExplode = exploded ? 1 : scrollExplode;
    explodeProgress += (targetExplode - explodeProgress) * 0.08;

    screenGroup.position.y = 0.85 + explodeProgress * 0.72;
    keysGroup.position.y = -0.68;
    sandboxGroup.position.y = -1.36 - explodeProgress * 0.62;

    keyMeshes.forEach((k) => {
      const targetY = k.press ? 0.17 : 0.24;
      k.mesh.position.y += (targetY - k.mesh.position.y) * 0.22;
    });

    const idleSway = reducedMotion || dragging ? 0 : Math.sin(t * 0.65) * 0.05;
    machine.rotation.y += (rotY + idleSway - machine.rotation.y) * 0.08;
    machine.rotation.x += (rotX - machine.rotation.x) * 0.08;

    renderer.render(scene, camera);
    requestAnimationFrame(animate);
  }
  animate();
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

function initMotionChoreography() {
  if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;

  const heroItems = document.querySelectorAll(
    ".hero-kicker, .hero h1, .hero-copy, .cmd-strip, .hero-buttons, .stage-wrap"
  );
  if (heroItems.length) {
    animate(
      heroItems,
      { opacity: [0, 1], y: [18, 0] },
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

  const stage = document.querySelector(".stage-hud");
  if (stage) {
    scroll(animate(stage, { opacity: [1, 0.2] }), {
      target: document.querySelector(".hero") || undefined,
      offset: ["start start", "end start"],
    });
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

initHarness3D();
initMotionChoreography();
initScrollFallback();
wireDialog("shortcuts-dialog", "open-shortcuts", "close-shortcuts");
wireDialog("builder-dialog", "open-builder", "close-builder");
initCopyButtons();
initBuilder();
