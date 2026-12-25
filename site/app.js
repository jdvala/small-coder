import * as THREE from "https://esm.sh/three@0.170.0";

function makeTerminalTexture(activeToolIndex) {
  const canvas = document.createElement("canvas");
  canvas.width = 768;
  canvas.height = 460;
  const ctx = canvas.getContext("2d");
  if (!ctx) return null;

  const toolNames = ["read_file", "write_file", "edit_file", "run_command"];
  const activeName = toolNames[activeToolIndex] || "edit_file";

  ctx.fillStyle = "#141518";
  ctx.fillRect(0, 0, canvas.width, canvas.height);

  ctx.strokeStyle = "#34363d";
  ctx.lineWidth = 2;
  ctx.strokeRect(10, 10, canvas.width - 20, canvas.height - 20);

  ctx.font = "600 18px monospace";
  ctx.fillStyle = "#e5a93c";
  ctx.fillText(" ▎ ╭─╮  small-coder  v0.1.0", 26, 46);
  ctx.fillStyle = "#9a958c";
  ctx.font = "400 15px monospace";
  ctx.fillText(" ▎ │❯│  Coding Harness for 20B-35B Models", 26, 70);
  ctx.fillText(" ▎ ╰─╯  Tools: read · write · edit · shell", 26, 94);

  ctx.strokeStyle = "#2d3038";
  ctx.beginPath();
  ctx.moveTo(22, 114);
  ctx.lineTo(canvas.width - 22, 114);
  ctx.stroke();

  ctx.fillStyle = "#f2efe9";
  ctx.font = "500 17px monospace";
  ctx.fillText(" ▎ ❯ Fix pagination off-by-one and run pytest", 26, 150);

  ctx.fillStyle = "#8f8a9c";
  ctx.font = "italic 15px monospace";
  ctx.fillText("  ↻ Thinking bounded (8000 tok) -> thinking=off, temp=0", 26, 186);

  ctx.fillStyle = "#7ee787";
  ctx.font = "600 16px monospace";
  ctx.fillText(`  ● Active Switch: ${activeName}`, 26, 226);

  ctx.fillStyle = "#a6a197";
  ctx.font = "400 15px monospace";
  ctx.fillText("  └─ paginator.py · normalized indent matched (+1 -1)", 26, 252);
  ctx.fillText("  ● Ran run_command: pytest -q -> 12 passed in 0.41s", 26, 286);

  ctx.fillStyle = "#7aa2f7";
  ctx.fillText(" ▎ ✦ Fixed 1-indexed slicing in paginator.py.", 26, 332);

  ctx.strokeStyle = "#34363d";
  ctx.beginPath();
  ctx.moveTo(22, 372);
  ctx.lineTo(canvas.width - 22, 372);
  ctx.stroke();

  ctx.fillStyle = "#e5a93c";
  ctx.font = "600 17px monospace";
  ctx.fillText(" ❯ _", 26, 404);

  ctx.fillStyle = "#9a958c";
  ctx.font = "400 14px monospace";
  ctx.fillText(" Qwen4-35B-A3B-4bit · strict · ctx ▓▓▓░░░ 56% · ↑23.4k ↓1.2k", 26, 434);

  const tex = new THREE.CanvasTexture(canvas);
  tex.colorSpace = THREE.SRGBColorSpace;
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

  const scene = new THREE.Scene();
  const camera = new THREE.PerspectiveCamera(36, 1, 0.1, 100);
  camera.position.set(0, 1.35, 7.6);
  camera.lookAt(0, 0, 0);

  const machine = new THREE.Group();
  scene.add(machine);

  // Layer 1 (Top): 3D Terminal Display Chassis with live CanvasTexture screen
  const screenGroup = new THREE.Group();
  const bezel = new THREE.Mesh(
    new THREE.BoxGeometry(3.8, 2.35, 0.16),
    new THREE.MeshStandardMaterial({ color: 0x20201e, roughness: 0.45, metalness: 0.25 })
  );
  screenGroup.add(bezel);

  let currentToolIndex = 2;
  let screenTex = makeTerminalTexture(currentToolIndex);
  const screenMat = new THREE.MeshBasicMaterial({ map: screenTex });
  const screenPlane = new THREE.Mesh(new THREE.PlaneGeometry(3.55, 2.12), screenMat);
  screenPlane.position.z = 0.085;
  screenGroup.add(screenPlane);
  screenGroup.position.set(0, 0.72, -0.35);
  screenGroup.rotation.x = -0.08;
  machine.add(screenGroup);

  // Layer 2 (Middle): 4 Physical Mechanical Keycap Switches (READ, WRITE, EDIT, RUN)
  const keysGroup = new THREE.Group();
  const keyBase = new THREE.Mesh(
    new THREE.BoxGeometry(3.8, 0.26, 1.25),
    new THREE.MeshStandardMaterial({ color: 0xd5d0c5, roughness: 0.65, metalness: 0.1 })
  );
  keyBase.position.y = -0.14;
  keysGroup.add(keyBase);

  const keyColors = [0x141413, 0x141413, 0xd95d39, 0x1f6f54];
  const keyMeshes = [];
  for (let i = 0; i < 4; i += 1) {
    const cap = new THREE.Mesh(
      new THREE.BoxGeometry(0.76, 0.24, 0.82),
      new THREE.MeshStandardMaterial({
        color: keyColors[i],
        roughness: 0.35,
        metalness: 0.15,
      })
    );
    cap.position.set(-1.32 + i * 0.88, 0.1, 0);
    keysGroup.add(cap);
    keyMeshes.push({ mesh: cap, press: 0 });
  }
  keysGroup.position.set(0, -0.78, 0.75);
  machine.add(keysGroup);

  // Layer 3 (Bottom): Sandbox Containment Chassis (wireframe + anodized plate)
  const sandboxGroup = new THREE.Group();
  const plate = new THREE.Mesh(
    new THREE.BoxGeometry(4.1, 0.18, 2.7),
    new THREE.MeshStandardMaterial({ color: 0x3a3935, roughness: 0.5, metalness: 0.55 })
  );
  sandboxGroup.add(plate);
  const cage = new THREE.LineSegments(
    new THREE.EdgesGeometry(new THREE.BoxGeometry(4.2, 0.55, 2.8)),
    new THREE.LineBasicMaterial({ color: 0xd95d39, transparent: true, opacity: 0.55 })
  );
  cage.position.y = 0.2;
  sandboxGroup.add(cage);
  sandboxGroup.position.set(0, -1.38, 0.2);
  machine.add(sandboxGroup);

  // Studio Lighting
  scene.add(new THREE.AmbientLight(0xffffff, 0.85));
  const keyLight = new THREE.DirectionalLight(0xfff6e8, 1.5);
  keyLight.position.set(4, 6, 5);
  scene.add(keyLight);
  const fillLight = new THREE.DirectionalLight(0xd9e4ff, 0.55);
  fillLight.position.set(-5, 2, 3);
  scene.add(fillLight);

  function resize() {
    const rect = canvas.getBoundingClientRect();
    const w = Math.max(1, rect.width);
    const h = Math.max(1, rect.height);
    renderer.setSize(w, h, false);
    camera.aspect = w / h;
    camera.updateProjectionMatrix();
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

  // Connect 4 HTML tool keys to 3D mechanical switches + 3D screen
  const toolButtons = document.querySelectorAll(".tool-key");
  function selectTool(index) {
    currentToolIndex = index;
    toolButtons.forEach((b, idx) => b.classList.toggle("is-pressed", idx === index));
    keyMeshes.forEach((k, idx) => {
      k.press = idx === index ? 1 : 0;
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
      selectTool(Number(btn.getAttribute("data-tool-index") || 0));
    });
  });
  selectTool(2);

  let dragging = false;
  let lastX = 0;
  let lastY = 0;
  let rotY = -0.22;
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
    rotX = Math.max(-0.4, Math.min(0.55, rotX + (e.clientY - lastY) * 0.006));
    lastX = e.clientX;
    lastY = e.clientY;
  });

  const clock = new THREE.Clock();
  function animate() {
    const t = clock.getElapsedTime();
    const targetExplode = exploded ? 1 : 0;
    explodeProgress += (targetExplode - explodeProgress) * 0.08;

    screenGroup.position.y = 0.72 + explodeProgress * 0.75;
    keysGroup.position.y = -0.78;
    sandboxGroup.position.y = -1.38 - explodeProgress * 0.65;

    keyMeshes.forEach((k) => {
      const targetY = k.press ? 0.01 : 0.1;
      k.mesh.position.y += (targetY - k.mesh.position.y) * 0.2;
    });

    const idleSway = reducedMotion || dragging ? 0 : Math.sin(t * 0.7) * 0.06;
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

initHarness3D();
initScrollFallback();
wireDialog("shortcuts-dialog", "open-shortcuts", "close-shortcuts");
wireDialog("builder-dialog", "open-builder", "close-builder");
initCopyButtons();
initBuilder();
